"""Window execution and original request checkpoints for native Pass 1 v3."""

import json
from base64 import b64decode
from collections import Counter
from decimal import Decimal
from fractions import Fraction
from hashlib import sha256
from subprocess import SubprocessError
from uuid import uuid4

from aeyes.analysis.artifacts import MovieIdentity, ProcessingMetadata
from aeyes.analysis.ollama import LocalOllamaError
from aeyes.analysis.ollama_pass1_v3 import LocalOllamaPass1V3Analyzer
from aeyes.analysis.pass1_prompts_v3 import PASS1_V3_SYSTEM_PROMPT
from aeyes.analysis.pass1_v3_window_processor import Pass1V3WindowProcessor, _submission_frames
from aeyes.analysis.taxonomy import FindingCategory
from aeyes.video.sampler import MediaSamplingError, iter_scheduled_frames

from .dsa_evidence import original, preserve, verify_original
from .dsa_native import _model_digest, _now, _source_location
from .dsa_parity import _object
from .frame_cache import store_acquired_frame
from .hashing import canonical_json_bytes
from .native_worker import native_worker
from .operations import (
    OperationConflictError,
    claim_operation,
    finish_operation,
    heartbeat_operation,
)
from .pass1_native import load_native_pass1_scan
from .pass1_v3 import CompletedWindow, _project_window, _qualified_ticks
from .pass2_evidence import _stream, install_pass2_editorial_schema, require_census_selection
from .progress import NativeOperationCancelled, check_cancelled, phase_event, timed_phase
from .source import _same_snapshot, _write_scope

_LEASE_SECONDS = 86400


def _checkpoint(db, lease):
    heartbeat_operation(db, lease.operation_id, lease.worker_id, attempt_number=lease.attempt_number,
                        lease_seconds=_LEASE_SECONDS)


def _record(db, lease, kind, name, payload):
    with _write_scope(db):
        _checkpoint(db, lease)
        preserve(db, lease.operation_id, kind, name, payload)


def _attempt_name(index, number):
    return f"pass1/window-{index}/attempt-{number}"


class _NativeAnalyzer(LocalOllamaPass1V3Analyzer):
    def __init__(self, db, lease, *, model, config, capacity, image_buffers):
        super().__init__(
            base_url=config["ollama_url"], model=model, max_images=capacity,
            image_max_side=config["image_encoding"]["max_side"],
            jpeg_quality=config["image_encoding"]["jpeg_quality"],
        )
        self.db = db
        self.lease = lease
        self.model_pin = None
        self.image_buffers = image_buffers

    def _submit_assessment(self, payload, manifest, window_index):
        check_cancelled()
        scan = self.lease.operation_id
        attempt_prefix = f"pass1/window-{window_index}/attempt-"
        if self.model_pin is None:
            self.model_pin = _model_digest(self)
        model_key = "pass1/model-" + sha256(self.model.encode()).hexdigest()
        messages = payload["messages"]
        images = messages[1]["images"]
        raw_images = [b64decode(image) for image in images]
        digests = [sha256(image).hexdigest() for image in raw_images]
        self.image_buffers.clear()
        self.image_buffers.update(zip(digests, raw_images, strict=True))
        with _write_scope(self.db):
            _checkpoint(self.db, self.lease)
            digest = canonical_json_bytes({"model": self.model, "digest": self.model_pin})
            if original(self.db, scan, "run", model_key) is None:
                preserve(self.db, scan, "run", model_key, digest)
            else:
                verify_original(self.db, scan, "run", model_key, digest)
            number = self.db.execute("""
                SELECT count(*)+1 FROM dsa_original_evidence
                WHERE owner_id=? AND kind='attempt' AND name GLOB ?
            """, (scan, attempt_prefix + "*/request")).fetchone()[0]
            name = _attempt_name(window_index, number)
            request = {
                **payload,
                "messages": [messages[0], {key: value for key, value in messages[1].items() if key != "images"}],
            }
            preserve(self.db, scan, "attempt", name + "/request", canonical_json_bytes({
                "session": self.lease.attempt_number, "model_digest": self.model_pin,
                "request": request, "input_manifest": manifest.to_dict(),
                "submitted_frames": _submission_frames(manifest),
                "image_sha256": digests,
            }))

        def capture(raw):
            # The response, including a late response to a superseded request,
            # stays associated with its original immutable request.
            with _write_scope(self.db):
                preserve(self.db, scan, "attempt", name + "/http-body", raw)

        try:
            with timed_phase("Pass 1 inference", window=window_index + 1):
                return self._request_json("POST", "/api/chat", payload, capture_body=capture)
        except LocalOllamaError as exc:
            _record(self.db, self.lease, "attempt", name + "/error",
                    canonical_json_bytes({"error": str(exc)}))
            raise


def _project_completed(db, lease, artifact, schedule, stream, base, configuration, decode, ticks,
                       image_buffers):
    index = artifact.window_index
    attempt = _object(original(db, lease.operation_id, "attempt",
                                _attempt_name(index, artifact.attempt_number) + "/passed"))
    frames = artifact.submitted_frames
    if (attempt["submitted_frames"] != list(frames)
            or any(frame["role"] != "target" for frame in frames)):
        raise ValueError("Native Pass 1 requires the original all-target submission")
    window = CompletedWindow(
        artifact, attempt, json.loads(artifact.raw_response)["frame_assessments"],
        {frame["frame_id"]: schedule.timestamp_at(frame["source_frame_index"]) for frame in frames},
    )
    for assessment, digest in zip(window.response, attempt["submission"]["image_sha256"], strict=True):
        if assessment["category_assessments"]:
            store_acquired_frame(db, stream["source_revision_id"], image_buffers[digest])
    with _write_scope(db):
        _checkpoint(db, lease)
        _project_window(db, lease.operation_id, stream, base, {"configuration": configuration},
                        window, decode, ticks)
        preserve(db, lease.operation_id, "attempt", f"pass1/window-{index}/completed",
                 canonical_json_bytes(artifact.to_dict()))


@native_worker("scan_id")
def execute_native_pass1_scan(db, project_id, scan_id):
    """Resume by project and scan identity, skipping committed window projections."""
    if db.in_transaction:
        raise ValueError("Native Pass 1 execution requires an idle connection")
    status, config, plan, budget = load_native_pass1_scan(db, project_id, scan_id)
    if status == "completed":
        return {"status": status}
    if status not in {"queued", "running", "interrupted"}:
        raise ValueError(f"Pass 1 scan cannot start from status {status}")
    if (config["system_prompt"] != PASS1_V3_SYSTEM_PROMPT
            or config["taxonomy"] != [item.value for item in FindingCategory]):
        raise ValueError("Installed Pass 1 v3 contract differs from the sealed scan")
    stream = _stream(db, config["stream_id"])
    if (stream["source_revision_id"], stream["project_id"], stream["full_sha256"]) != (
        config["source_revision_id"], project_id, config["source_full_sha256"],
    ):
        raise ValueError("Pass 1 source does not match the sealed scan")
    planned_windows = list(enumerate(window for window in plan.windows if window.selection_indices))
    pending = [(index, window) for index, window in planned_windows
               if original(db, scan_id, "attempt", f"pass1/window-{index}/completed") is None]
    phase_event("Pass 1 pending work", remaining_windows=len(pending))
    prior = original(db, scan_id, "run", "pass1/occurrences")
    decode = _object(prior)["decode_id"] if prior is not None else None
    with _write_scope(db):
        status, _, _, _ = load_native_pass1_scan(db, project_id, scan_id)
        if status == "completed":
            return {"status": status}
        if status == "running":
            db.execute("""
                UPDATE project_operation SET status='interrupted',lease_owner=NULL,
                    lease_expires_at=NULL,heartbeat_at=NULL WHERE operation_id=?
            """, (scan_id,))
        lease = claim_operation(db, scan_id, str(uuid4()), lease_seconds=_LEASE_SECONDS,
                                resume_validated=True)
    try:
        if pending:
            source = _source_location(db, config["source_revision_id"])
            before = source.stat()
            source_pin = {
                "full_sha256": config["source_full_sha256"], "stream_index": config["stream_index"],
                "time_base": config["time_base"], "origin": config["origin_seconds"],
                "primary_video": True, "explicit_stream_selection": False,
            }
            if config["decoder"] == "d3d11va":
                source_pin["ffmpeg_build"] = config["ffmpeg_build"]
            projection = {
                "decoder": config["decoder"], "project_source_pin": source_pin,
                "native_image_encoding": config["image_encoding"],
            }
            if "occurrence_decoder" in config:
                projection.update(occurrence_decoder=config["occurrence_decoder"],
                                  occurrence_ffmpeg_build=config["occurrence_ffmpeg_build"])
            install_pass2_editorial_schema(db)
            decode, pts = _qualified_ticks(
                db, stream, {"configuration": projection}, before, source, pinned_id=decode,
            )
            ticks = Counter(pts)
            base = Fraction(*source_pin["time_base"])
            origin = Decimal(config["origin_seconds"])
            ambiguous = {row[0] for row in db.execute(
                "SELECT pts FROM pass2_ambiguous_pts WHERE stream_id=?", (stream["stream_id"],),
            )}

            def load_frames(path, schedule, decoder):
                with timed_phase("Extract Pass 1 window frames", decoder=decoder):
                    options = {"qualified_pts": pts} if config.get("occurrence_decoder") == "d3d11va" else {}
                    frames = tuple(iter_scheduled_frames(path, schedule, decoder, **options))
                    if (len({frame.pts for frame in frames}) != len(frames)
                            or any(ticks[frame.pts] != 1 or frame.pts in ambiguous
                                   or frame.time_base != base for frame in frames)):
                        raise ValueError("Pass 1 window has unsupported frame identity")
                    if config.get("occurrence_decoder") == "d3d11va":
                        for target, frame in zip(schedule.targets, frames, strict=True):
                            require_census_selection(pts, base, origin, target, frame.pts)
                    if not _same_snapshot(before, source.stat()):
                        raise ValueError("Source changed during Pass 1 frame extraction")
                    return frames
        with _write_scope(db):
            _checkpoint(db, lease)
            preserve(db, scan_id, "run", f"pass1/session-{lease.attempt_number}-start", canonical_json_bytes({
                "started_at": _now(), "decode_id": decode,
            }))
            if original(db, scan_id, "run", "pass1/occurrences") is None:
                preserve(db, scan_id, "run", "pass1/occurrences", canonical_json_bytes({"decode_id": decode}))
            else:
                verify_original(db, scan_id, "run", "pass1/occurrences", canonical_json_bytes({"decode_id": decode}))
    except NativeOperationCancelled as exc:
        return _finish_scan(db, lease, "cancelled", str(exc))
    except (OperationConflictError, ValueError, OSError, MediaSamplingError, SubprocessError) as exc:
        _finish_scan(db, lease, "interrupted", str(exc))
        raise

    image_buffers = {}
    if pending:
        processor = Pass1V3WindowProcessor(
            media_path=source, run_id=scan_id, movie=MovieIdentity(
                str(source), before.st_size, before.st_mtime_ns, config["source_full_sha256"],
                duration_seconds=config["movie_duration_seconds"],
            ),
            processing=ProcessingMetadata(**config["processing"]), output_directory=None,
            decoder=config["decoder"], budget=budget, frame_loader=load_frames,
            analyzer=_NativeAnalyzer(db, lease, model=config["model"], config=config,
                                     capacity=budget.initial_assessment_capacity, image_buffers=image_buffers),
            fallback_analyzer=(
                _NativeAnalyzer(db, lease, model=config["fallback_model"], config=config,
                                capacity=budget.initial_assessment_capacity, image_buffers=image_buffers)
                if config["fallback_model"] else None
            ),
        )

    status, error = "completed", None
    consecutive = total = 0
    remaining = len(pending)
    for index, planned in pending:
        if original(db, scan_id, "attempt", f"pass1/window-{index}/completed") is not None:
            continue

        event = f"pass1/window-{index}/session-{lease.attempt_number}"
        _record(db, lease, "attempt", event + "/started", canonical_json_bytes({"started_at": _now()}))

        def record_attempt(record):
            name = _attempt_name(record["window"]["index"], record["attempt"])
            submission = _object(original(db, scan_id, "attempt", name + "/request"))
            if (submission["submitted_frames"] != record["submitted_frames"]
                    or submission["input_manifest"] != record["input_manifest"]
                    or submission["image_sha256"] != record["submission"]["image_sha256"]):
                raise ValueError("Pass 1 response fields differ from the submitted acquisition")
            phase = record["validation"]["status"]
            _record(db, lease, "attempt", f"{name}/{phase}", canonical_json_bytes(record))

        try:
            check_cancelled()
            first = db.execute("""
                SELECT count(*)+1 FROM dsa_original_evidence WHERE owner_id=? AND kind='attempt'
                AND name GLOB ?
            """, (scan_id, f"pass1/window-{index}/attempt-*/request")).fetchone()[0]
            result = processor.process(plan, planned, window_index=index, first_attempt=first,
                                       record_attempt=record_attempt)
            if not _same_snapshot(before, source.stat()):
                raise ValueError("Source changed during Pass 1 window processing")
            if result.artifact is not None:
                _project_completed(db, lease, result.artifact, plan.schedule,
                                   stream, base, projection, decode, ticks, image_buffers)
                remaining -= 1
                phase_event("Pass 1 pending work", remaining_windows=remaining)
                consecutive = 0
            else:
                status, error = "interrupted", result.reason
                _record(db, lease, "attempt", event + "/needs-attention", canonical_json_bytes({
                    "reason": error,
                }))
                total += 1
                consecutive += 1
                if consecutive >= 3 or total >= 10:
                    break
        except NativeOperationCancelled as exc:
            status, error = "cancelled", str(exc)
            break
        except (ValueError, OSError, LocalOllamaError, MediaSamplingError) as exc:
            status, error = "interrupted", str(exc)
            _record(db, lease, "attempt", event + "/failed", canonical_json_bytes({
                "error": error, "error_type": type(exc).__name__,
            }))
            break

    return _finish_scan(db, lease, status, error)


def _finish_scan(db, lease, status, error):
    scan_id = lease.operation_id
    with _write_scope(db):
        _checkpoint(db, lease)
        state = {"status": status, "error": error}
        preserve(db, scan_id, "run", f"pass1/session-{lease.attempt_number}-end", canonical_json_bytes(state))
        db.execute("UPDATE project_operation SET state_json=? WHERE operation_id=?",
                   (json.dumps(state), scan_id))
        finish_operation(db, scan_id, lease.worker_id, status, attempt_number=lease.attempt_number)
    return state
