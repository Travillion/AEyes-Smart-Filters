"""Opt-in DSA projection. Commit only checkpoints already written by legacy DSA."""

from __future__ import annotations

import io
import json
import logging
from contextlib import closing
from decimal import Decimal
from fractions import Fraction
from hashlib import sha256
from pathlib import Path

from aeyes.analysis.directed_review import load_directed_review_session_from_archive
from aeyes.analysis.directed_scene import (
    DIRECTED_PROMPT_VERSION,
    _archive_image,
    _build_prompt,
    _parse_assessment,
)
from aeyes.video.d3d11va_occurrences import ffmpeg_build, observe_d3d11va_occurrences
from aeyes.video.sampler import iter_scheduled_frame_metadata, iter_scheduled_frames

from .creation import create_project_database
from .database import connect_database
from .dsa_evidence import install_dsa_evidence, latest_original, preserve
from .dsa_parity import (
    _check_source,
    _evidence_file,
    _object,
    compare_dsa_run,
    dsa_scene_scope_id,
    dsa_schedule,
)
from .frame_cache import frame_locator
from .hashing import semantic_sha256
from .native_worker import native_operation_lock
from .pass2_evidence import (
    _compatible_hardware_census,
    _find_occurrence_index,
    _software_index,
    _store_decode,
    _stream,
    install_pass2_editorial_schema,
    verify_occurrence_source,
)
from .progress import phase_event, timed_phase
from .semantics import frame_set_hash
from .source import _same_snapshot, _write_scope, source_snapshot_state

_LOG = logging.getLogger(__name__)


def _id(kind, *values):
    return f"dsa-{kind}-v1:{semantic_sha256(f'dsa-{kind}:v1', values)}"


def _qualified_images(movie, archive_root, archive, base):
    sampling = archive["sampling"]
    schedule = dsa_schedule(archive)
    originals = archive["frames"]
    qualification = archive.get("database_sampling")
    decoder = sampling["decoder"]
    options = {}
    if decoder == "software" and qualification:
        options["stream_index"] = qualification["stream_index"]
    if decoder == "d3d11va":
        metadata = iter_scheduled_frame_metadata(movie, schedule, decoder)
        for frame, item in zip(originals, metadata, strict=True):
            if (
                item.pts != frame["pts"] or item.time_base != base
                or item.requested_timestamp != Decimal(frame["requested_timestamp"])
                or item.timestamp != Decimal(frame["actual_timestamp"])
            ):
                raise ValueError("D3D11VA metadata and image acquisition disagree")
    with closing(iter_scheduled_frames(movie, schedule, decoder, **options)) as samples:
        for frame, sample in zip(originals, samples, strict=True):
            image = _archive_image(sample.image, sampling["image_max_side"])
            encoded = io.BytesIO()
            image.save(encoded, format="JPEG", quality=sampling["jpeg_quality"], optimize=False)
            raw = _evidence_file(archive_root, frame["image_path"])
            if (
                type(frame["pts"]) is not int
                or sample.pts != frame["pts"]
                or sample.time_base != base
                or Fraction(frame["time_base_numerator"], frame["time_base_denominator"]) != base
                or sample.requested_timestamp != Fraction(frame["requested_timestamp"])
                or sample.timestamp != Fraction(frame["actual_timestamp"])
                or image.size != (frame["width"], frame["height"])
                or raw != encoded.getvalue()
                or sha256(raw).hexdigest() != frame["image_sha256"]
            ):
                raise ValueError(f"DSA acquisition could not be reproduced: {frame['frame_id']}")


def _register_scene(db, archive_raw, archive, stream, decode, scene_raw, *, archive_root=None):
    owner, source, stream_id = (stream[key] for key in (
        "project_id", "source_revision_id", "stream_id"
    ))
    target, = archive["scene"]["filters"]
    revision = _id("target-revision", owner, target)
    target_id = _id("target", revision)
    scope = dsa_scene_scope_id(source, stream_id, revision, archive_raw)
    frame_set = _id("input", scope)
    already_registered = db.execute(
        "SELECT 1 FROM review_scope WHERE review_scope_id=?", (scope,)
    ).fetchone()
    if not already_registered:
        if archive_root is not None and (
            (archive_root / "review/decisions.json").exists()
            or list((archive_root / "runs").glob("*/review/decisions.json"))
        ):
            raise ValueError("DSA writer requires a scene without prior review")
        if db.execute(
            "SELECT 1 FROM dsa_target_revision WHERE target_revision_id=?", (revision,)
        ).fetchone() is None:
            db.execute("INSERT INTO dsa_target VALUES (?,?,?)", (
                target_id, owner, target["category"]
            ))
            db.execute(
                """
                INSERT INTO dsa_target_revision(target_revision_id,target_id,revision_number,prompt,
                                                exclusions_json)
                VALUES (?,?,1,?,?)
                """,
                (revision, target_id, target["instructions"],
                 json.dumps(target.get("exclusions", []))),
            )
        db.execute(
            """
            INSERT INTO review_scope(review_scope_id,scope_type,target_revision_id,definition_hash)
            VALUES (?,'dsa_target',?,?)
            """,
            (scope, revision, scope.removeprefix("dsa-scene-v1:")),
        )
        db.execute(
            """
            INSERT INTO frame_set(frame_set_id,project_id,source_revision_id,purpose)
            VALUES (?,?,?,'dsa_input')
            """,
            (frame_set, owner, source),
        )
    preserve(db, scope, "archive", "archive-manifest.json", archive_raw)
    if _object(scene_raw)["scene"] != archive["scene"]:
        raise ValueError("DSA scene specification differs from the archive")
    preserve(db, scope, "scene", "scene-specification.json", scene_raw)
    members, frames = [], {}
    for ordinal, (frame, requested) in enumerate(
        zip(archive["frames"], dsa_schedule(archive).targets, strict=True)
    ):
        pts, label = frame["pts"], frame["frame_id"]
        existing = db.execute(
            "SELECT frame_id FROM canonical_frame WHERE stream_id=? AND pts=?", (stream_id, pts)
        ).fetchone()
        frame_id = existing[0] if existing else _id("frame", stream_id, pts)
        acquisition = _id("acquisition", scope, label)
        if label in frames:
            raise ValueError("DSA archive repeats a submission label")
        frames[label] = frame_id, acquisition
        members.append({"ordinal": ordinal, "stream_id": stream_id, "pts": pts})
        if already_registered:
            continue
        if archive_root is not None:
            image = _evidence_file(archive_root, frame["image_path"])
            if sha256(image).hexdigest() != frame["image_sha256"]:
                raise ValueError("DSA archive JPEG changed during registration")
            byte_length = len(image)
        else:
            byte_length = frame["image_byte_length"]
        if not existing:
            db.execute("INSERT INTO canonical_frame VALUES (?,?,?,?,?)", (
                frame_id, owner, source, stream_id, pts
            ))
        managed = archive.get("managed_frames", False)
        locator = (frame_locator(source, frame["image_sha256"]) if managed
                   else f"dsa/{acquisition.split(':')[1]}.jpg")
        artifact_id = _id("dsa-image", source, frame["image_sha256"]) if managed else acquisition
        db.execute(
            """
            INSERT INTO artifact(artifact_id,project_id,source_revision_id,role,relative_path,
                                 media_type,byte_length,sha256,availability_status)
            SELECT ?,?,?,'dsa_frame',?,'image/jpeg',?,?,?
            WHERE NOT EXISTS (SELECT 1 FROM artifact WHERE artifact_id=?)
            """,
            (artifact_id, owner, source, locator, byte_length, frame["image_sha256"],
             "available" if managed else "missing", artifact_id),
        )
        db.execute(
            """
            INSERT INTO frame_acquisition(acquisition_id,frame_id,source_revision_id,
                requested_time_num,requested_time_den,actual_pts,decoder,normalization_json,
                status,artifact_id)
            VALUES (?,?,?,?,?,?,?,?,'acquired',?)
            """,
            (acquisition, frame_id, source, requested.numerator, requested.denominator, pts,
             archive["sampling"]["decoder"],
             json.dumps({"decode_id": decode,
                         **({"legacy_image_path": frame["image_path"]} if archive_root else {}),
                         "sampling": archive["sampling"],
                         "database_sampling": archive.get("database_sampling")}), artifact_id),
        )
        db.execute("INSERT INTO frame_set_member VALUES (?,?,?)", (frame_set, ordinal, frame_id))
    if not already_registered:
        db.execute(
            "UPDATE frame_set SET status='sealed',member_count=?,semantic_hash=? WHERE frame_set_id=?",
            (len(members), frame_set_hash(owner, source, "dsa_input", members), frame_set),
        )
    return scope, revision, frame_set, frames


def _attempt_records(run, archive, root):
    attempts = []
    size = run["analysis"]["batch_size"]
    sessions = {entry["session_number"] for entry in run["sessions"]}
    for index, (batch, offset) in enumerate(zip(
        run["batch_results"], range(0, len(archive["frames"]), size), strict=True
    )):
        originals = archive["frames"][offset:offset + size]
        labels = [frame["frame_id"] for frame in originals]
        prompts = _build_prompt(archive["scene"], originals)
        if batch["batch_index"] != index or batch["frame_ids"] != labels:
            raise ValueError("DSA attempt batch differs from the archive")
        successes = []
        previous = (0, 0)
        for summary in batch["attempts"]:
            number, session = summary["attempt_number"], summary["session_number"]
            relative = f"responses/batch-{index + 1:04d}-attempt-{number:04d}.json"
            raw = _evidence_file(root, relative)
            record = _object(raw)
            if (
                number <= previous[0] or session < previous[1] or session not in sessions
                or summary["artifact"] != relative or record["batch_index"] != index
                or record["attempt_number"] != number or record["session_number"] != session
                or record["frame_ids"] != labels
                or record["submitted_image_sha256"] != [f["image_sha256"] for f in originals]
                or (record["system_prompt"], record["user_prompt"]) != prompts
                or record["expected_assessment_count"] != len(labels)
                or record["response_received"] is not summary["response_received"]
            ):
                raise ValueError(f"DSA exact attempt evidence differs: {relative}")
            previous = number, session
            assessments = None
            if summary["status"] == "completed":
                content = record["raw_response_content"]
                _object(content.encode())
                assessments = _parse_assessment(content, labels)
                if record["validation_status"] != "passed" or not record["response_received"]:
                    raise ValueError("DSA successful attempt validation differs")
                for expected, observed in zip(
                    assessments, run["frames"][offset:offset + size], strict=True
                ):
                    if (
                        observed["model_classification"] !=
                        ("flagged" if expected["visible"] else "cleared")
                        or observed["reason"] != expected["reason"]
                    ):
                        raise ValueError("DSA current model result differs from its response")
                status = "completed"
                successes.append(number)
            else:
                status = {"validation": "invalid", "request": "execution_failed"}[
                    summary["failure_kind"]
                ]
                if (
                    summary["status"] != "failed" or record["validation_status"] != "failed"
                    or record["failure_kind"] != summary["failure_kind"]
                    or record["error"] != summary["error"]
                    or record["response_received"] != (status == "invalid")
                ):
                    raise ValueError("DSA failed attempt validation differs")
            attempts.append(((session, index, number), relative, raw, record, status, assessments))
        if batch["status"] == "completed":
            if (successes != [batch["successful_attempt_number"]]
                    or successes != [previous[0]] or batch["artifact"] != relative):
                raise ValueError("DSA completed batch lacks one terminal success")
        elif successes:
            raise ValueError("DSA unresolved batch contains a committed success")
    return sorted(attempts)


def _append_invocation(db, run_id, ordinal, attempt, frames):
    (_, batch, number), relative, raw, record, status, assessments = attempt
    invocation = _id("invocation", run_id, batch, number)
    digest = preserve(db, run_id, "attempt", relative, raw)
    existing = db.execute(
        "SELECT attempt_number FROM model_invocation WHERE invocation_id=?", (invocation,)
    ).fetchone()
    if existing:
        if existing[0] != ordinal:
            raise ValueError("DSA previously recorded attempt order has changed")
        return invocation
    request = {
        **{key: record[key] for key in ("batch_index", "session_number", "attempt_number")},
        "legacy_artifact_sha256": digest,
    }
    open_dsa_invocation(db, invocation, run_id, ordinal, request, record["frame_ids"], frames)
    close_dsa_invocation(db, invocation, run_id, record, status, assessments)
    return invocation


def open_dsa_invocation(db, invocation, run_id, ordinal, request, labels, frames):
    db.execute(
        """
        INSERT INTO model_invocation(invocation_id,model_run_id,attempt_number,status,request_json)
        VALUES (?,?,?,'submitted',?)
        """,
        (invocation, run_id, ordinal, json.dumps(request)),
    )
    for index, label in enumerate(labels):
        frame_id, acquisition = frames[label]
        db.execute("INSERT INTO invocation_frame VALUES (?,?,?,?,'pending')", (
            _id("slot", invocation, index), invocation, frame_id, acquisition,
        ))


def close_dsa_invocation(db, invocation, run_id, record, status, assessments):
    slots, projection = [], []
    frames = db.execute("""
        SELECT f.invocation_frame_id,f.frame_id FROM invocation_frame f
        JOIN model_run r ON r.model_run_id=?
        JOIN frame_set_member m ON m.frame_set_id=r.input_frame_set_id AND m.frame_id=f.frame_id
        WHERE f.invocation_id=? ORDER BY m.ordinal
    """, (run_id, invocation)).fetchall()
    for index, (slot, frame_id) in enumerate(frames):
        db.execute("UPDATE invocation_frame SET processing_status=? WHERE invocation_frame_id=?",
                   ("assessed" if assessments else "failed", slot))
        if assessments:
            original = assessments[index]
            db.execute(
                """
                INSERT INTO model_assessment(assessment_id,invocation_frame_id,assessment_type,
                                             visible,description,raw_json)
                VALUES (?,?,'dsa',?,?,?)
                """,
                (slot, slot, original["visible"], original["reason"], json.dumps(original)),
            )
            projection.append({**original, "frame_id": frame_id})
            slots.append((slot, run_id, frame_id))
    response = (
        json.dumps({"frame_assessments": projection}) if assessments
        else record.get("raw_response_content")
    )
    db.execute(
        "UPDATE model_invocation SET status=?,response_text=?,error_text=? WHERE invocation_id=?",
        (status, response, record.get("error"), invocation),
    )
    db.executemany(
        """
        UPDATE run_frame_coverage SET invocation_frame_id=?, status='completed'
        WHERE model_run_id=? AND frame_id=? AND status='pending'
        """, slots,
    )
    return invocation


def observe_hardware_decode(db, stream_id, movie, full_sha256, qualification, *, verified=None):
    """Reuse a verified source's census for the qualified Intel route and build."""
    if not qualification or not qualification.get("primary_video") or (
        qualification.get("explicit_stream_selection")
    ):
        raise ValueError("D3D11VA qualification requires the primary video stream")
    build = ffmpeg_build()
    if build != qualification.get("ffmpeg_build"):
        raise ValueError("D3D11VA indexing requires the pinned FFmpeg build")
    with native_operation_lock(db, f"occurrences:d3d11va:{stream_id}:{build}"):
        return _load_or_build_hardware_index(db, stream_id, movie, full_sha256, build, verified)


def _load_or_build_hardware_index(db, stream_id, movie, full_sha256, build, verified):
    stream = _stream(db, stream_id)
    if verified is None:
        movie, before, _ = verify_occurrence_source(stream, movie, require_full=True)
    else:
        before = verified
    if stream["verification_status"] != "verified" or stream["full_sha256"] != full_sha256:
        raise ValueError("D3D11VA source differs from the registered revision")
    with timed_phase("Load and validate occurrence index", decoder="d3d11va"):
        prior = _find_occurrence_index(db, stream, "d3d11va", build=build)
    if prior:
        _LOG.info("Reusing D3D11VA occurrence index %s", prior[0])
        phase_event("Reuse D3D11VA occurrence index", state="completed", decode_id=prior[0])
        if not _same_snapshot(before, movie.stat()):
            raise ValueError("Source changed while loading the hardware occurrence index")
        return prior[0]
    _LOG.info("Generating D3D11VA occurrence index for stream %s", stream_id)
    pts, census = observe_d3d11va_occurrences(movie)
    expected_sample = stream["sampled_fingerprint"]
    if verified is not None:
        location = db.execute("""
            SELECT location_id FROM source_media_location
            WHERE source_revision_id=? AND path=? AND is_current=1
        """, (stream["source_revision_id"], str(movie))).fetchone()
        if location:
            changed, acceptance = source_snapshot_state(db, location[0], before)
            if changed:
                raise ValueError("Source snapshot changed during hardware census qualification")
            if acceptance:
                expected_sample = acceptance["sampled_sha256"]
    evidence = {
        "decoder": "ffmpeg-d3d11va",
        "census": census,
        "pts": pts,
        "time_base": census["time_base"],
        "source_full_sha256": full_sha256,
        "source_sampled_sha256": stream["sampled_fingerprint"],
        "stream_start": census["start_pts"],
        "stream_duration": None,
        "last_frame_duration": None,
    }
    if (not _compatible_hardware_census(stream, evidence, build, status=census["status"])
            or census["status"] not in {"compatible", "unsupported"}
            or evidence["time_base"] != [stream["time_base_num"], stream["time_base_den"]]
            or census["source_sampled_sha256"] != expected_sample
            or ffmpeg_build() != build or not _same_snapshot(before, movie.stat())):
        raise ValueError("Hardware census does not match the source or decoder")
    with timed_phase("Save occurrence index", decoder="d3d11va"):
        decode_id = _store_decode(db, stream_id, evidence)
    if census["status"] == "unsupported":
        raise ValueError("D3D11VA occurrence index failed qualification. "
                         "See the hardware diagnostic or explicitly request software indexing.")
    return decode_id


def qualify_native_occurrences(db, stream, movie, before, decoder, qualification, *, pinned_id=None):
    """Match the requested indexing route. A pinned index never triggers a replacement decode."""
    if decoder not in {"software", "d3d11va"}:
        raise ValueError("Select software or D3D11VA occurrence indexing")
    if pinned_id:
        build = None
        if decoder == "d3d11va":
            build = ffmpeg_build()
            if build != qualification["ffmpeg_build"]:
                raise ValueError("Pinned occurrence index requires the original FFmpeg build")
        with timed_phase("Load and validate pinned occurrence index", decoder=decoder):
            _find_occurrence_index(db, stream, decoder, build=build, pinned_id=pinned_id)
        return pinned_id
    if decoder == "software":
        return _software_index(db, stream, movie, before)
    return observe_hardware_decode(db, stream["stream_id"], movie, stream["full_sha256"],
                                   qualification, verified=before)


class DsaWriter:
    """Mirror one opted-in legacy run. Each checkpoint is independent and retryable."""

    def __init__(self, database, archive_path, run_root):
        self.database = Path(database).expanduser()
        self.archive_path = archive_path
        self.run_root = run_root
        self.qualified = None
        self.last_error = None

    def checkpoint(self):
        try:
            self._checkpoint()
        except Exception as exc:  # noqa: BLE001 - a secondary writer must never invalidate legacy DSA results.
            detail = f"{type(exc).__name__}: {exc}"
            if detail != self.last_error:
                _LOG.warning("DSA database projection incomplete or divergent (%s): %s",
                             self.database, detail)
            self.last_error = detail

    def _qualify(self, db, archive, archive_raw, movie):
        qualification = archive.get("database_sampling")
        [stream_id], = db.execute("""
            SELECT s.stream_id FROM video_stream s
            JOIN project p ON p.active_source_revision_id=s.source_revision_id
            WHERE s.stream_index=?
        """, (qualification["stream_index"] if qualification else 0,)).fetchall()
        stream = _stream(db, stream_id)
        movie, before, fingerprint = verify_occurrence_source(stream, movie, require_full=True)
        install_pass2_editorial_schema(db)
        decoder = archive["sampling"]["decoder"]
        if decoder == "software":
            decode = _software_index(db, stream, movie, before)
        else:
            decode = observe_hardware_decode(
                db, stream_id, movie, archive["database_source_sha256"], qualification, verified=before,
            )
        stream, base, _ = _check_source(
            db, stream_id, decode, movie, archive, verified=(before, fingerprint),
        )
        if stream["full_sha256"] != archive["database_source_sha256"]:
            raise ValueError("DSA full source fingerprint differs from acquisition")
        target, = archive["scene"]["filters"]
        revision = _id("target-revision", stream["project_id"], target)
        scope = dsa_scene_scope_id(stream["source_revision_id"], stream_id, revision, archive_raw)
        with _write_scope(db):
            install_dsa_evidence(db)
            prior_archive = latest_original(db, scope, "archive")
        if prior_archive != archive_raw:
            _qualified_images(movie, self.archive_path.parent, archive, base)
            if decoder == "d3d11va" and ffmpeg_build() != qualification["ffmpeg_build"]:
                raise ValueError("FFmpeg build changed during D3D11VA acquisition qualification")
        if not _same_snapshot(before, movie.stat()):
            raise ValueError("DSA source changed during acquisition qualification")
        self.qualified = stream, decode, before, archive_raw

    def _checkpoint(self):
        if self.database.suffix.lower() != ".aeyes":
            raise ValueError("DSA project database must have an .aeyes suffix")
        root = self.archive_path.parent
        archive_raw = _evidence_file(root, "archive-manifest.json")
        run_raw = _evidence_file(self.run_root, "run-manifest.json")
        archive, run = _object(archive_raw), _object(run_raw)
        if (
            self.archive_path.name != "archive-manifest.json"
            or not archive.get("database_source_sha256")
            or archive["sampling"]["decoder"] not in {"software", "d3d11va"}
            or len(archive["scene"]["filters"]) != 1
            or run["database_writer_version"] != 1
            or run["analysis"]["prompt_version"] != DIRECTED_PROMPT_VERSION
            or run["archive_id"] != archive["archive_id"]
            or run["scene"] != archive["scene"] or run["movie"] != archive["movie"]
        ):
            raise ValueError("DSA writer requires a current single-filter archive "
                             "prepared with --qualify-database")
        load_directed_review_session_from_archive(root, self.run_root)
        movie = Path(archive["movie"]["source_path"])
        if not self.database.exists():
            create_project_database(
                self.database, movie, expected_full_sha256=archive["database_source_sha256"],
            )
        with closing(connect_database(self.database, timeout=2)) as db:
            if self.qualified is None:
                self._qualify(db, archive, archive_raw, movie)
            stream, decode, stat, pinned_archive = self.qualified
            if archive_raw != pinned_archive or not _same_snapshot(stat, movie.stat()):
                raise ValueError("DSA archive or source changed during analysis")
            with _write_scope(db):
                run_id = self._persist(db, archive, archive_raw, run, run_raw, stream, decode)
                if (run_raw != _evidence_file(self.run_root, "run-manifest.json")
                        or archive_raw != _evidence_file(root, "archive-manifest.json")):
                    raise ValueError("DSA legacy files changed during database checkpoint")
            if run["status"] == "completed":
                compare_dsa_run(db, root, self.run_root, model_run_id=run_id,
                                stream_id=stream["stream_id"], decode_id=decode)
                print(f"DSA database parity matched: {self.database} (run {run_id})")
            elif run["status"] != "running":
                _LOG.warning("DSA database projection incomplete: %s (legacy status %s)",
                             self.database, run["status"])

    def _persist(self, db, archive, archive_raw, run, run_raw, stream, decode):
        install_dsa_evidence(db)
        scope, target, frame_set, frames = _register_scene(
            db, archive_raw, archive, stream, decode,
            _evidence_file(self.archive_path.parent, "scene-specification.json"),
            archive_root=self.archive_path.parent,
        )
        if _has_ambiguous_members(db, frame_set):
            raise ValueError("DSA archive frame identity is ambiguous")
        run_id = _id("run", scope, run["run_id"])
        config = json.dumps({
            "legacy_run_id": run["run_id"], "archive_sha256": sha256(archive_raw).hexdigest(),
            "prompt_version": DIRECTED_PROMPT_VERSION, "writer_version": 1,
            "stream_id": stream["stream_id"], "decode_id": decode, "review_scope_id": scope,
            "batch_size": run["analysis"]["batch_size"],
            "ollama_url": run["analysis"]["ollama_url"],
        }, sort_keys=True)
        existing = db.execute(
            "SELECT status,configuration_json,model_name FROM model_run WHERE model_run_id=?",
            (run_id,),
        ).fetchone()
        model = run["analysis"]["model_id"]
        owner, source = stream["project_id"], stream["source_revision_id"]
        if not existing:
            db.execute(
                """
                INSERT INTO dsa_request(dsa_request_id,project_id,source_revision_id,
                                        target_revision_id,input_frame_set_id) VALUES (?,?,?,?,?)
                """, (run_id, owner, source, target, frame_set),
            )
            db.execute(
                """
                INSERT INTO model_run(model_run_id,project_id,source_revision_id,workflow_type,
                    input_frame_set_id,dsa_request_id,target_revision_id,model_name,configuration_json)
                VALUES (?,?,?,'dsa',?,?,?,?,?)
                """, (run_id, owner, source, frame_set, run_id, target, model, config),
            )
        elif tuple(existing)[1:] != (config, model):
            raise ValueError("DSA model run configuration changed")
        if existing and existing[0] == "completed":
            if run_raw != latest_original(db, run_id, "run"):
                raise ValueError("DSA completed legacy manifest changed")
            return run_id
        db.execute("UPDATE model_run SET status='running' WHERE model_run_id=?", (run_id,))
        if not existing:
            db.executemany(
                "INSERT INTO run_frame_coverage VALUES (?,?,?,NULL,'pending')",
                ((_id("coverage", run_id, frame), run_id, frame) for frame, _ in frames.values()),
            )
        attempts = _attempt_records(run, archive, self.run_root)
        committed = {attempt[1] for attempt in attempts}
        for path in sorted((self.run_root / "responses").glob("batch-*.json")):
            relative = path.relative_to(self.run_root).as_posix()
            if relative not in committed:
                preserve(db, run_id, "uncommitted", relative, _evidence_file(self.run_root, relative))
        invocations = {
            _append_invocation(db, run_id, index, attempt, frames)
            for index, attempt in enumerate(attempts, 1)
        }
        if invocations != {row[0] for row in db.execute(
            "SELECT invocation_id FROM model_invocation WHERE model_run_id=?", (run_id,)
        )}:
            raise ValueError("DSA legacy manifest lost an already recorded attempt")
        preserve(db, run_id, "run", sha256(run_raw).hexdigest(), run_raw)
        if run["status"] == "completed":
            db.execute("UPDATE model_run SET status='completed',completed_at=? WHERE model_run_id=?",
                       (run["last_session_ended_at"], run_id))
        elif run["status"] != "running":
            db.execute("UPDATE model_run SET status='interrupted' WHERE model_run_id=?", (run_id,))
        return run_id


def _has_ambiguous_members(db, frame_set):
    return db.execute("""
        SELECT 1 FROM pass2_ambiguous_pts p JOIN canonical_frame f USING(stream_id,pts)
        JOIN frame_set_member m USING(frame_id) WHERE m.frame_set_id=?
    """, (frame_set,)).fetchone() is not None


def write_dsa_review(database, session, before, after, changed_keys):
    """Project one explicit legacy review action, with its predecessor checked atomically."""
    from aeyes.analysis.directed_review import parse_archive_human_decisions

    from .dsa_parity import _review_heads

    root = session.archive_directory
    if root is None:
        raise ValueError("DSA database review requires a canonical archive")
    raw = _evidence_file(root, "archive-manifest.json")
    path = Path(database).expanduser().resolve(strict=True)
    with closing(connect_database(path, timeout=2)) as db, _write_scope(db):
        rows = db.execute(
            """
            SELECT e.owner_id,s.target_revision_id,
                   json_extract(r.configuration_json,'$.stream_id') AS stream_id
            FROM dsa_original_evidence e JOIN review_scope s ON s.review_scope_id=e.owner_id
            JOIN model_run r ON json_extract(r.configuration_json,'$.review_scope_id')=e.owner_id
            JOIN project p ON p.active_source_revision_id=r.source_revision_id
            WHERE e.kind='archive' AND e.sha256=? AND e.payload=?
                  AND json_extract(r.configuration_json,'$.writer_version')=1
            GROUP BY e.owner_id,s.target_revision_id,stream_id
            """, (sha256(raw).hexdigest(), raw),
        ).fetchall()
        if len(rows) != 1:
            raise ValueError("DSA archive has no exact registered review scope")
        [(scope, target, stream)] = rows
        if before != latest_original(db, scope, "review"):
            raise ValueError("DSA legacy review changed outside the recorded review chain")
        originals = parse_archive_human_decisions(session, _object(before)) if before else {}
        current = parse_archive_human_decisions(session, _object(after))
        actual_changes = {key for key in originals.keys() | current.keys()
                          if originals.get(key) != current.get(key)}
        if not actual_changes <= changed_keys:
            raise ValueError("DSA review snapshot contains an unattributed change")
        by_pts = {pts: frame_id for pts, frame_id in db.execute(
            """
            SELECT f.pts,f.frame_id FROM canonical_frame f JOIN frame_set_member m USING(frame_id)
            WHERE m.frame_set_id=? AND f.stream_id=?
            """, (_id("input", scope), stream),
        )}
        frames = {frame.frame_key: by_pts[frame.pts] for frame in session.frames}
        if _has_ambiguous_members(db, _id("input", scope)):
            raise ValueError("DSA review frame identity is ambiguous")
        if len(set(frames.values())) != len(session.frames):
            raise ValueError("DSA review frame identity is ambiguous")
        heads = _review_heads(db, scope, target, set(frames.values()))
        for key, frame_id in frames.items():
            head = heads.get(frame_id)
            previous = originals.get(key)
            expected = {"flagged": "FLAG", "cleared": "CLEAR"}.get(
                previous.classification if previous else None
            )
            active = head["decision"] if head and head["decision"] != "WITHDRAW" else None
            if active != expected:
                raise ValueError("DSA database review predecessor differs from legacy review")
        if _evidence_file(root, "review/decisions.json") != after:
            raise ValueError("DSA legacy review changed while recording the action")
        digest = preserve(db, scope, "review", sha256(after).hexdigest(), after)
        for key in sorted(actual_changes):
            frame_id = frames[key]
            head = heads.get(frame_id)
            label = current.get(key)
            decision = {"flagged": "FLAG", "cleared": "CLEAR"}[label.classification] if label else (
                "WITHDRAW"
            )
            append_dsa_review_event(
                db, _id("review", scope, key, digest), scope, frame_id, decision, head,
                notes={"legacy_frame_key": key, "review_sha256": digest},
                created_at=label.updated_at if label else _object(after)["updated_at"],
            )


def append_dsa_review_event(db, event_id, scope, frame_id, decision, head, *, notes, created_at):
    """Append a scene-local decision from a head read in the current write transaction."""
    db.execute(
        """
        INSERT INTO human_assessment(human_assessment_id,frame_id,review_scope_id,decision,
                                     notes,supersedes_assessment_id,created_at)
        VALUES (?,?,?,?,?,?,?)
        """,
        (event_id, frame_id, scope, decision, json.dumps(notes),
         head["human_assessment_id"] if head else None, created_at),
    )
