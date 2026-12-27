"""Shared Pass 2 execution from a sealed database-native editorial revision."""

import json
from bisect import bisect_left
from dataclasses import replace
from decimal import Decimal
from fractions import Fraction
from hashlib import sha256
from pathlib import Path
from subprocess import SubprocessError
from uuid import uuid4

import av

from aeyes.analysis.directed_review import HumanFrameDecision
from aeyes.analysis.ollama import LocalOllamaAnalyzer, LocalOllamaError
from aeyes.analysis.pass2_frame_provider import BoundaryFrameError, BoundaryFrameProvider
from aeyes.analysis.pass2_handoff import Pass2Input, _validate_revision_payload
from aeyes.analysis.pass2_models import PASS2_ALGORITHM_VERSION, MovieSourceIdentity
from aeyes.analysis.pass2_orchestrator import (
    PASS2_RUN_SCHEMA_VERSION,
    Pass2RunConfig,
    _configuration_payload,
    _input_identity,
    resolve_pass2_block,
)
from aeyes.analysis.pass2_planner import plan_pass2_boundaries
from aeyes.analysis.pass2_scdet import ScdetBoundaryConfig
from aeyes.analysis.pass2_vision import BoundaryVisionConfig
from aeyes.video.d3d11va_occurrences import ffmpeg_build
from aeyes.video.sampler import (
    MediaSamplingError,
    movie_relative_timestamp,
    scheduled_source_timing,
)

from .database import read_snapshot, reference_schema
from .dsa_editorial import reopen_dsa_editorial
from .dsa_evidence import latest_original, original, preserve, verify_original
from .dsa_native import _model_digest, _now, _source_location
from .dsa_native_review import open_native_review
from .dsa_parity import _object
from .frame_recovery import ReviewSourceVerifier, regenerate_frame_image
from .hashing import canonical_json_bytes
from .native_worker import native_worker, worker_status
from .operations import claim_operation, finish_operation, heartbeat_operation
from .pass1_pass2_input import pass1_review_session, pass1_vision_scene
from .pass2_editorial import _frame_index
from .pass2_evidence import _compatible_hardware_census, _read_decode, _stream
from .pass2_outputs import verify_pass2_source
from .pass2_workflow import (
    _editorial,
    _result_id,
    rebuild_qualified_result,
    validate_hardware_boundary_evidence,
    verify_boundary_references,
)
from .progress import NativeOperationCancelled, check_cancelled, phase_event, timed_phase
from .source import _same_snapshot, _write_scope

_OPERATION = "dsa_native.pass2"
_LEASE_DURATION = 86400


def _load_input(db, database, project_id, revision_id, *, review_source=None):
    handoff, revision, _, pins = _editorial(db, revision_id)
    pass1 = "pass1_scan_id" in pins
    if pins["project_id"] != project_id or not (pass1 or "review_version" in handoff):
        raise ValueError("Select a native Block Builder revision from this project")
    path = _source_location(db, pins["source_revision_id"])
    if review_source:
        source, verified = review_source.verify(db, pins["stream_id"], path)
    else:
        source, verified = verify_pass2_source(db, pins["stream_id"], path, native=True, establish=True)
    if pass1:
        config = handoff["pass1_config"]
        session = pass1_review_session(handoff, revision, source)
        sampling = {
            "stream_index": config["stream_index"], "primary_video": True,
            "explicit_stream_selection": False, "ffmpeg_build": config.get("ffmpeg_build"),
        }
        archive = {
            "database_sampling": sampling, "sampling": {"decoder": config["decoder"]},
            "decode_id": pins["decode_id"], "scene": None,
            "occurrence_decoder": config.get("occurrence_decoder", config["decoder"]),
            "occurrence_ffmpeg_build": config.get("occurrence_ffmpeg_build", config.get("ffmpeg_build")),
            "movie": {"fingerprint": config["source_full_sha256"] or config["source_revision_id"],
                      "duration_seconds": config["movie_duration_seconds"]},
        }
        index, base, origin = scheduled_source_timing(source)
        if (index != config["stream_index"] or [base.numerator, base.denominator] != config["time_base"]
                or origin != Decimal(pins["movie_timeline_origin"])):
            raise ValueError("Pass 1 source stream timing differs from the sealed scan")
        thresholds = {}
    else:
        session = open_native_review(db, database, project_id, handoff["model_run_id"])
        archive = _object(latest_original(db, handoff["review_scope_id"], "archive"))
        sampling = archive["database_sampling"]
        thresholds = reopen_dsa_editorial(db, revision_id)["block_thresholds"]
    if not sampling["primary_video"]:
        raise ValueError("Native Pass 2 requires a primary-stream acquisition")
    if _uses_hardware_index(archive):
        stream, observation = _read_decode(db, pins["decode_id"])
        index, base, origin = scheduled_source_timing(source)
        if (
            stream != pins["stream_id"]
            or observation["source_full_sha256"] != handoff["source_sha256"]
            or archive["decode_id"] != pins["decode_id"]
            or sampling["explicit_stream_selection"]
            or index != sampling["stream_index"]
            or [base.numerator, base.denominator] != observation["time_base"]
            or origin != Decimal(pins["movie_timeline_origin"])
            or not _compatible_hardware_census(_stream(db, stream), observation, _index_build(archive))
        ):
            raise ValueError("Native Pass 2 requires qualified D3D11VA occurrence evidence")
    if archive["sampling"]["decoder"] not in {"software", "d3d11va"}:
        raise ValueError("Unsupported native acquisition decoder")
    decisions = {
        frame["legacy_key"]: HumanFrameDecision(frame["legacy_key"], label, "")
        for frame in handoff["frames"]
        if (label := {"FLAG": "flagged", "CLEAR": "cleared"}.get(frame.get("review_decision")))
    }
    number = revision["revision"]
    draft = _validate_revision_payload(revision, revision=number, session=session, decisions=decisions)
    movie = MovieSourceIdentity(
        str(source), verified.st_size, verified.st_mtime_ns, archive["movie"]["fingerprint"],
        Decimal(archive["movie"]["duration_seconds"]),
    )
    digest = sha256(canonical_json_bytes(revision)).hexdigest()
    inputs = Pass2Input(None, None, number, digest, session, draft, movie)
    qualification = {"schema_version": 1, "pins": pins, "revision_sha256": digest}
    return inputs, archive, handoff, qualification, verified, thresholds, revision


def _settings(configuration):
    return Pass2RunConfig(
        decoder="software", cut_preview_padding_seconds=Decimal(configuration["cut_preview"]["padding_seconds"]),
        scdet=ScdetBoundaryConfig(
            threshold=Decimal(configuration["scdet_threshold"]),
            max_frame_gap=configuration["scdet_max_frame_gap"],
            timeout_seconds=configuration["scdet_timeout_seconds"],
        ),
        vision=BoundaryVisionConfig(
            base_url=configuration["vision_base_url"], model=configuration["vision_model"],
            timeout_seconds=configuration["vision_timeout_seconds"],
            image_max_side=configuration["vision_image_max_side"],
            jpeg_quality=configuration["vision_jpeg_quality"],
        ),
    )


def create_native_pass2(db, database, project_id, revision_id, settings, *, vision_target=None,
                        review_source=None):
    """Pin a finalized revision, configuration and stable block plan before execution."""
    if settings.decoder != "software":
        raise ValueError("Native Pass 2 currently uses software decoding")
    LocalOllamaAnalyzer(base_url=settings.vision.base_url, model=settings.vision.model)
    inputs, archive, handoff, qualification, _, thresholds, revision = _load_input(
        db, database, project_id, revision_id, review_source=review_source,
    )
    boundary_plan = plan_pass2_boundaries(inputs)
    run_id = f"dsa-pass2:{uuid4()}"
    configuration = _configuration_payload(settings)
    plan = {
        "authority": "database", "algorithm_version": PASS2_ALGORITHM_VERSION,
        "schema_version": PASS2_RUN_SCHEMA_VERSION, "run_id": run_id,
        "input": _input_identity(inputs), "configuration": configuration,
        "database_editorial": qualification, "block_ids": [block.block_id for block in boundary_plan.blocks],
        "block_thresholds": thresholds, "exact_shot_eligibility": True,
    }
    if "pass1_scan_id" in qualification["pins"]:
        plan["vision_scene"] = pass1_vision_scene(handoff, revision, vision_target)
    elif vision_target is not None:
        raise ValueError("Directed Scene Pass 2 uses its original target")
    if _uses_hardware_index(archive):
        plan["boundary_processing"] = _boundary_processing(archive)
    with _write_scope(db):
        if not db.execute("""
            SELECT 1 FROM block_builder_revision JOIN handoff USING(handoff_id)
            WHERE block_builder_revision_id=? AND project_id=?
        """, (revision_id, project_id)).fetchone():
            raise ValueError("The Block Builder revision was deleted")
        db.execute("""
            INSERT INTO project_operation(operation_id,project_id,operation_type,state_json)
            VALUES (?,?,?,?)
        """, (run_id, project_id, _OPERATION, json.dumps({"revision_id": revision_id})))
        preserve(db, run_id, "run", "pass2-plan", canonical_json_bytes(plan))
    return run_id


def _operation(db, project_id, run_id):
    row = db.execute("""
        SELECT status,attempt_number,state_json,completed_at FROM project_operation
        WHERE project_id=? AND operation_id=? AND operation_type=?
    """, (project_id, run_id, _OPERATION)).fetchone()
    if row is None:
        raise ValueError("Native Pass 2 run was not found in this project")
    return row


def _reopen_legacy_cancellation(db, project_id, run_id, run):
    """Reopen a native cancellation recorded as terminal by an earlier release."""
    attempt = run["attempt_number"]
    start = original(db, run_id, "run", f"pass2-session-{attempt}")
    state = json.loads(run["state_json"])
    if (start is None or _object(start).get("session_number") != attempt
            or state.get("result_id") or run["completed_at"] is None):
        raise ValueError("Cancelled Pass 2 run has no resumable session checkpoint")
    definitions = reference_schema()[0]
    guards = {name: definitions[("trigger", name)] for name in (
        "project_operation_transition_guard", "project_operation_terminal_update_guard",
    )}
    for name, definition in guards.items():
        row = db.execute("SELECT sql FROM sqlite_schema WHERE type='trigger' AND name=?", (name,)).fetchone()
        if row is None or row[0] != definition:
            raise ValueError("Cannot resume with unrecognized operation lifecycle guards")
    end_key = f"pass2-session-{attempt}-end"
    if original(db, run_id, "run", end_key) is None:
        preserve(db, run_id, "run", end_key, canonical_json_bytes({
            "session_number": attempt, "status": "cancelled", "ended_at": run["completed_at"],
        }))
    for name in guards:
        db.execute(f"DROP TRIGGER {name}")
    db.execute("""
        UPDATE project_operation SET status='interrupted',completed_at=NULL
        WHERE project_id=? AND operation_id=? AND operation_type=? AND status='cancelled'
    """, (project_id, run_id, _OPERATION))
    for definition in guards.values():
        db.execute(definition)


def _claim(db, project_id, run_id):
    with _write_scope(db):
        run = _operation(db, project_id, run_id)
        if run["status"] == "completed":
            return None
        if run["status"] == "cancelled":
            _reopen_legacy_cancellation(db, project_id, run_id, run)
        # The worker lock is held before a previous owner's checkpoint is reclaimed.
        if run["status"] == "running":
            db.execute("""
                UPDATE project_operation SET status='interrupted',lease_owner=NULL,
                    lease_expires_at=NULL,heartbeat_at=NULL WHERE operation_id=?
            """, (run_id,))
        lease = claim_operation(db, run_id, str(uuid4()), lease_seconds=_LEASE_DURATION,
                                resume_validated=True)
        db.execute("""
            UPDATE project_operation SET state_json=json_remove(state_json,'$.outcome','$.error')
            WHERE operation_id=?
        """, (run_id,))
        preserve(db, run_id, "run", f"pass2-session-{lease.attempt_number}", canonical_json_bytes({
            "started_at": _now(), "session_number": lease.attempt_number,
        }))
        return lease


def _checkpoint(db, lease):
    heartbeat_operation(db, lease.operation_id, lease.worker_id, attempt_number=lease.attempt_number,
                        lease_seconds=_LEASE_DURATION)


class _PinnedVisionAnalyzer(LocalOllamaAnalyzer):
    """Pin the local model only if the shared boundary engine uses vision."""

    def __init__(self, db, lease, settings):
        super().__init__(
            base_url=settings.base_url, model=settings.model, timeout_seconds=settings.timeout_seconds,
            max_images=3, image_max_side=settings.image_max_side, jpeg_quality=settings.jpeg_quality,
        )
        self.db = db
        self.lease = lease
        self.pin_error = None

    def _request_json(self, method, path, payload=None, *, capture_body=None):
        check_cancelled()
        if method == "POST":
            try:
                digest = _model_digest(self)
            except ValueError as exc:
                raise LocalOllamaError(str(exc)) from exc
            try:
                with _write_scope(self.db):
                    _checkpoint(self.db, self.lease)
                    raw = canonical_json_bytes({"digest": digest})
                    key = self.lease.operation_id
                    if original(self.db, key, "run", "pass2-model-pin") is None:
                        preserve(self.db, key, "run", "pass2-model-pin", raw)
                    else:
                        verify_original(self.db, key, "run", "pass2-model-pin", raw)
            except ValueError as exc:
                self.pin_error = str(exc)
                raise LocalOllamaError(str(exc)) from exc
        try:
            if method == "POST":
                check_cancelled()
                with timed_phase("Pass 2 inference"):
                    return super()._request_json(method, path, payload, capture_body=capture_body)
            return super()._request_json(method, path, payload, capture_body=capture_body)
        finally:
            check_cancelled()


def _uses_hardware_index(archive):
    return archive.get("occurrence_decoder", archive["sampling"]["decoder"]) == "d3d11va"


def _index_build(archive):
    return archive.get("occurrence_ffmpeg_build", archive["database_sampling"].get("ffmpeg_build"))


def _boundary_processing(archive):
    build = ffmpeg_build()
    if build != _index_build(archive):
        raise ValueError("Native D3D11VA Pass 2 requires the qualified acquisition FFmpeg build")
    return {
        "acquisition_decoder": archive["sampling"]["decoder"],
        "occurrence_decode_id": archive["decode_id"],
        "software_scdet_ffmpeg_build": build,
        "software_candidate_pyav_version": av.__version__,
        "software_candidate_libraries": {key: list(value) for key, value in av.library_versions.items()},
    }


class _TimedBoundaryProvider(BoundaryFrameProvider):
    def extract(self, task, requested_timestamps):
        with timed_phase("Extract Pass 2 boundary frames", decoder="software"):
            return super().extract(task, requested_timestamps)


class _CensusBoundaryProvider(_TimedBoundaryProvider):
    """Allow software pixels only for the expected occurrence from the hardware census."""

    def __init__(self, movie, ticks, base, origin, ambiguous):
        super().__init__(movie, decoder="software")
        self.ticks = ticks
        self.base = base
        self.origin = origin
        self.ambiguous = ambiguous
        self.identity_error = None

    def extract(self, task, requested_timestamps):
        batch = super().extract(task, requested_timestamps)
        for frame in batch.frames:
            index = bisect_left(self.ticks, frame.requested_timestamp, key=self._timestamp)
            if (
                index == len(self.ticks) or frame.pts != self.ticks[index]
                or frame.time_base != self.base or frame.timestamp != self._timestamp(frame.pts)
                or frame.pts in self.ambiguous
                or _frame_index(self.ticks, frame.pts) != index
            ):
                self.identity_error = "Software boundary frame differs from the qualified D3D11VA occurrence"
                raise BoundaryFrameError(self.identity_error)
        return batch

    def _timestamp(self, pts):
        return movie_relative_timestamp(pts, self.base, self.origin)


def _exact_shot_filter(frames, ticks, base, ambiguous):
    """Reject detector hits that cannot be used as exact executable boundaries."""
    by_key = {frame.frame_key: frame.pts for frame in frames}

    def allowed(task, shot):
        if task.keep_reference_frame_key is None or shot.time_base != base or shot.pts in ambiguous:
            return False
        keep = by_key[task.keep_reference_frame_key]
        cut = by_key[task.cut_reference_frame_key]
        index = bisect_left(ticks, shot.pts)
        if index == len(ticks) or ticks[index] != shot.pts:
            return False
        return keep < shot.pts <= cut if task.side.value == "start" else cut < shot.pts <= keep

    return allowed


def _reference_image_loader(db, handoff, source, verifier):
    acquisitions = {frame["legacy_key"]: frame["acquisition_id"] for frame in handoff["frames"]}
    cache = {}
    errors = []
    provenance = {}

    def load(key):
        if key not in cache:
            try:
                with timed_phase("Extract Pass 2 reference image"):
                    image = regenerate_frame_image(db, acquisitions[key], source, review_source=verifier)
                if not image.matches_original:
                    raise ValueError("Pass 2 reference image differs from its pinned acquisition")
            except (ValueError, OSError, MediaSamplingError) as exc:
                errors.append(exc)
                raise
            provenance[key] = {
                "acquisition_id": image.acquisition_id, "frame_id": image.frame_id,
                "original_sha256": image.original_sha256, "regenerated_sha256": image.sha256,
            }
            cache[key] = image.payload
        return cache[key]

    return load, errors, provenance


def _block_checkpoint(db, lease, key, phase, payload):
    with _write_scope(db):
        if phase in {"started", "completed"}:
            check_cancelled()
        _checkpoint(db, lease)
        name = f"pass2/{key}" if phase == "completed" else f"pass2/{key}/{lease.attempt_number}/{phase}"
        preserve(db, lease.operation_id, "attempt", name, canonical_json_bytes(payload))


def _completed_workflow(db, run_id, plan):
    payloads = []
    records = {}
    for block_id in plan["block_ids"]:
        raw = original(db, run_id, "attempt", f"pass2/{block_id}")
        if raw is None:
            return None
        payload = _object(raw)
        payloads.append(payload)
        records[block_id] = {
            "status": "completed", "final_cut_interval": payload["final_cut_interval"],
            "sha256": sha256(raw).hexdigest(),
        }
    manifest = {
        **{key: value for key, value in plan.items() if key != "block_ids"},
        "status": "completed", "blocks": records,
    }
    return {"manifest": manifest, "blocks": payloads}


@read_snapshot
def native_pass2_runs(db, project_id, revision_id=None):
    """List stable Pass 2 operations, checkpoint counts and result identities."""
    rows = db.execute("""
        SELECT operation_id,status,state_json FROM project_operation
        WHERE project_id=? AND operation_type=? ORDER BY created_at,operation_id
    """, (project_id, _OPERATION))
    runs = []
    for row in rows:
        identity = row["operation_id"]
        state = json.loads(row["state_json"])
        if revision_id is not None and state["revision_id"] != revision_id:
            continue
        plan = _object(original(db, identity, "run", "pass2-plan"))
        completed = sum(original(db, identity, "attempt", f"pass2/{key}") is not None
                        for key in plan["block_ids"])
        status, progress = worker_status(db, identity, row["status"])
        if status == "interrupted" and state.get("outcome") == "cancelled":
            status = "cancelled"
        runs.append(dict(state, run_id=identity, status=status, progress=progress,
                         completed_blocks=completed, total_blocks=len(plan["block_ids"])))
    return runs


@native_worker("run_id")
def execute_native_pass2(db, database, project_id, run_id, *, review_source=None):
    """Checkpoint each CUT block, then seal one exact result from the committed blocks."""
    if db.in_transaction:
        raise ValueError("Native Pass 2 execution requires an idle connection")
    run = _operation(db, project_id, run_id)
    revision_id = json.loads(run["state_json"])["revision_id"]
    if run["status"] == "completed":
        return json.loads(run["state_json"])
    if run["status"] not in {"queued", "running", "interrupted", "cancelled"}:
        raise ValueError(f"Pass 2 run cannot start from status {run['status']}")
    plan = _object(original(db, run_id, "run", "pass2-plan"))
    pending_blocks = [key for key in plan["block_ids"]
                      if original(db, run_id, "attempt", f"pass2/{key}") is None]
    phase_event("Pass 2 pending work", remaining_windows=len(pending_blocks))
    lease = _claim(db, project_id, run_id)
    if lease is None:
        return json.loads(_operation(db, project_id, run_id)["state_json"])
    if not pending_blocks:
        return _finish_pass2(db, lease, revision_id, plan)

    try:
        check_cancelled()
        verifier = review_source if review_source is not None else ReviewSourceVerifier()
        inputs, archive, handoff, qualification, before, thresholds, revision = _load_input(
            db, database, project_id, revision_id, review_source=verifier,
        )
        boundary_plan = plan_pass2_boundaries(inputs)
        if (plan["algorithm_version"] != PASS2_ALGORITHM_VERSION
                or plan["input"] != _input_identity(inputs)
                or plan["database_editorial"] != qualification
                or plan["block_thresholds"] != thresholds
                or plan["block_ids"] != [block.block_id for block in boundary_plan.blocks]):
            raise ValueError("Pass 2 input changed from the durable plan")
        settings = _settings(plan["configuration"])
        hardware = _uses_hardware_index(archive)
        pass1 = "pass1_scan_id" in qualification["pins"]
        if pass1:
            scene = plan["vision_scene"]
            target = scene["filters"][0] if scene else None
            if pass1_vision_scene(handoff, revision, target) != scene:
                raise ValueError("Pass 1 vision target differs from the durable plan")
        else:
            scene = archive["scene"]
        exact_shot_eligibility = plan.get("exact_shot_eligibility", False)
        shot_allowed = None
        if hardware or exact_shot_eligibility:
            with timed_phase("Load Pass 2 occurrence index"):
                stream, observation = _read_decode(db, archive["decode_id"])
            ambiguous = {row[0] for row in db.execute(
                "SELECT pts FROM pass2_ambiguous_pts WHERE stream_id=?", (stream,),
            )}
            base = Fraction(*observation["time_base"])
            if exact_shot_eligibility:
                shot_allowed = _exact_shot_filter(inputs.session.frames, observation["pts"], base, ambiguous)
        if hardware:
            if plan.get("boundary_processing") != _boundary_processing(archive):
                raise ValueError("Pass 2 decoder provenance changed from the durable plan")
            provider = _CensusBoundaryProvider(
                inputs.movie, observation["pts"], base,
                Decimal(handoff["movie_timeline_origin_seconds"]), ambiguous,
            )
        else:
            provider = _TimedBoundaryProvider(inputs.movie, decoder="software")
    except NativeOperationCancelled:
        return _finish_pass2(db, lease, revision_id, plan, cancelled=True)
    except (ValueError, OSError, MediaSamplingError, SubprocessError) as exc:
        _finish_pass2(db, lease, revision_id, plan, error=str(exc))
        raise

    vision = _PinnedVisionAnalyzer(db, lease, settings.vision)
    error = None
    remaining = len(pending_blocks)
    for block in boundary_plan.blocks:
        if block.block_id not in pending_blocks or original(
            db, run_id, "attempt", f"pass2/{block.block_id}",
        ) is not None:
            continue
        payload = None
        try:
            _block_checkpoint(db, lease, block.block_id, "started", {"started_at": _now()})
            block_settings = settings
            if block.block_id in plan["block_thresholds"]:
                threshold = Decimal(plan["block_thresholds"][block.block_id])
                block_settings = replace(settings, scdet=replace(settings.scdet, threshold=threshold))
            load_reference, image_errors, references = _reference_image_loader(
                db, handoff, inputs.movie.source_path, verifier,
            )
            payload = resolve_pass2_block(
                inputs, block, provider, block_settings, vision, retain_model_evidence=True,
                scene_definition=scene,
                reference_image_loader=load_reference,
                stream_index=archive["database_sampling"]["stream_index"],
                shot_allowed=shot_allowed,
            )
            check_cancelled()
            if image_errors:
                raise image_errors[0]
            if hardware or pass1:
                payload["regenerated_references"] = references
                verify_boundary_references(db, handoff, qualification["pins"], [payload])
            if hardware:
                if provider.identity_error:
                    raise BoundaryFrameError(provider.identity_error)
                if ffmpeg_build() != plan["boundary_processing"]["software_scdet_ffmpeg_build"]:
                    raise ValueError("FFmpeg build changed during Pass 2 boundary resolution")
                validate_hardware_boundary_evidence(
                    payload, provider.ticks, provider.base, provider.origin,
                    archive["database_sampling"]["stream_index"], provider.ambiguous,
                )
            if vision.pin_error:
                raise ValueError(vision.pin_error)
            if not _same_snapshot(before, Path(inputs.movie.source_path).stat()):
                raise ValueError("Source changed during Pass 2 boundary resolution")
            payload.update(database_editorial=qualification, qualification_run_id=run_id)
            _block_checkpoint(db, lease, block.block_id, "completed", payload)
        except NativeOperationCancelled:
            return _finish_pass2(db, lease, revision_id, plan, cancelled=True)
        except (OSError, ValueError, BoundaryFrameError, MediaSamplingError) as exc:
            error = f"{type(exc).__name__}: {exc}"
            _block_checkpoint(db, lease, block.block_id, "failed", {
                "error": error, "evidence": payload,
            })
            break
        remaining -= 1
        phase_event("Pass 2 pending work", remaining_windows=remaining)

    return _finish_pass2(db, lease, revision_id, plan, error=error)


def _finish_pass2(db, lease, revision_id, plan, *, error=None, cancelled=False):
    run_id = lease.operation_id
    with _write_scope(db):
        _checkpoint(db, lease)
        state = {"revision_id": revision_id}
        status = "interrupted"
        if not cancelled:
            try:
                check_cancelled()
                workflow = _completed_workflow(db, run_id, plan)
                result = rebuild_qualified_result(db, revision_id, workflow) if workflow is not None else None
                if result is not None:
                    record = (_result_id(result), revision_id, result["decode_id"],
                              canonical_json_bytes(result).decode())
                check_cancelled()
            except NativeOperationCancelled:
                cancelled = True
            except ValueError as exc:
                error = str(exc)
            else:
                if result is not None:
                    db.execute("INSERT INTO pass2_editorial_result VALUES (?,?,?,?)", record)
                    state["result_id"] = record[0]
                    status = "completed"
        if cancelled:
            state["outcome"] = "cancelled"
            error = "Pass 2 cancelled. Completed blocks were kept."
            preserve(db, run_id, "run", f"pass2-session-{lease.attempt_number}-end", canonical_json_bytes({
                "session_number": lease.attempt_number, "status": "cancelled", "ended_at": _now(),
            }))
        if error is not None:
            state["error"] = error
        db.execute("UPDATE project_operation SET state_json=? WHERE operation_id=?",
                   (json.dumps(state), run_id))
        finish_operation(db, run_id, lease.worker_id, status, attempt_number=lease.attempt_number)
    return state
