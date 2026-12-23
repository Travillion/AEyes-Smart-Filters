"""Explicit database-native DSA scene, model run and recovery services."""

import json
import os
from base64 import b64encode
from contextlib import closing, nullcontext
from datetime import UTC, datetime
from decimal import Decimal
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from uuid import uuid4

from aeyes.analysis.directed_scene import (
    DIRECTED_PROMPT_VERSION,
    _archive_image,
    _build_prompt,
    acquire_directed_scene,
    directed_request,
    submit_directed_batch,
    validate_scene_specification,
)
from aeyes.analysis.ollama import (
    DEFAULT_IMAGE_MAX_SIDE,
    DEFAULT_JPEG_QUALITY,
    DEFAULT_OLLAMA_URL,
    LocalOllamaAnalyzer,
)
from aeyes.video.d3d11va_occurrences import ffmpeg_build
from aeyes.video.probe import probe_media
from aeyes.video.sampler import MediaSamplingError, iter_scheduled_frames, scheduled_source_timing
from aeyes.video.sampling import SamplingSchedule

from .dsa_evidence import install_dsa_evidence, latest_original, preserve, verify_original
from .dsa_parity import _check_source, _object, dsa_schedule
from .dsa_writer import (
    _has_ambiguous_members,
    _id,
    _register_scene,
    close_dsa_invocation,
    open_dsa_invocation,
    qualify_native_occurrences,
)
from .pass2_evidence import (
    _read_decode,
    _stream,
    install_pass2_editorial_schema,
    verify_occurrence_source,
)
from .pass2_outputs import verify_pass2_source
from .progress import phase_event, timed_phase
from .source import _same_snapshot, _write_scope


def _json(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False).encode("utf-8")


def _now():
    return datetime.now(UTC).isoformat()


def _source_location(db, revision_id):
    row = db.execute("""
        SELECT path FROM source_media_location WHERE source_revision_id=? AND is_current=1
    """, (revision_id,)).fetchone()
    if not row:
        raise ValueError("Register a verified location for the pinned DSA source revision")
    return Path(row[0]).resolve(strict=True)


def create_native_scene(db, project_id, specification, *, fps=4, decoder="software",
                        image_max_side=DEFAULT_IMAGE_MAX_SIDE, jpeg_quality=DEFAULT_JPEG_QUALITY,
                        video_stream_index=None, occurrence_decoder=None):
    """Define one independent scene and seal its exact frame and acquisition inputs."""
    spec = validate_scene_specification(_object(_json(specification)))
    if len(spec["scene"]["filters"]) != 1:
        raise ValueError("Database-native DSA requires a single filter per scene")
    source = db.execute("""
        SELECT s.source_revision_id,s.full_sha256 FROM project p
        JOIN source_media_revision s ON s.source_revision_id=p.active_source_revision_id
        WHERE p.project_id=? AND p.status='active' AND s.verification_status='verified'
    """, (project_id,)).fetchone()
    if source is None or not source["full_sha256"]:
        raise ValueError("Database-native DSA requires a project with a fully hashed source")
    media = _source_location(db, source["source_revision_id"])
    # Keep the verified movie open without write/delete sharing while scenes are sealed on Windows.
    if os.name == "nt":
        from .windows_staging import open_payload

        guard = open_payload(media, create=False)
    else:
        guard = nullcontext()
    with guard:
        return _seal_scene(
            db, source, media, spec, fps, decoder, occurrence_decoder, image_max_side,
            jpeg_quality, video_stream_index,
        )


def _seal_scene(db, source, media, spec, fps, decoder, occurrence_decoder,
                image_max_side, jpeg_quality, video_stream_index):
    index, _, _ = scheduled_source_timing(media, video_stream_index)
    row = db.execute("""
        SELECT stream_id FROM video_stream WHERE source_revision_id=? AND stream_index=?
    """, (source["source_revision_id"], index)).fetchone()
    if row is None:
        raise ValueError("The selected stream is absent from the verified project")
    stream_id = row[0]
    stream = _stream(db, stream_id)
    media, before, fingerprint = verify_occurrence_source(stream, media, require_full=True)
    index_decoder = occurrence_decoder if occurrence_decoder is not None else decoder
    if decoder == "d3d11va" and index_decoder != decoder:
        raise ValueError("D3D11VA images require a D3D11VA occurrence index")
    if index_decoder not in {"software", "d3d11va"}:
        raise ValueError("Select software or D3D11VA occurrence indexing")
    decode = None
    qualified_pts = None
    install_pass2_editorial_schema(db)
    if index_decoder == "d3d11va" and decoder == "software":
        info = probe_media(media)
        if (info.primary_video is None or info.duration is None or video_stream_index is not None
                or info.primary_video.index != index):
            raise ValueError("Hardware occurrence indexing requires the default primary video stream")
        if Decimal(spec["scene"]["end_seconds"]) > info.duration:
            raise ValueError("Scene end boundary exceeds the movie duration.")
        if type(fps) is not int or fps < 1:
            raise ValueError("fps must be a positive integer.")
        index_build = ffmpeg_build()
        decode = qualify_native_occurrences(db, stream, media, before, index_decoder, {
            "primary_video": True, "explicit_stream_selection": False, "ffmpeg_build": index_build,
        })
        qualified_pts = _read_decode(db, decode)[1]["pts"]
    with timed_phase("Extract scene frames", decoder=decoder):
        archive = acquire_directed_scene(
            media, spec, fps=fps, decoder=decoder, image_max_side=image_max_side,
            jpeg_quality=jpeg_quality, qualify_database=True, video_stream_index=video_stream_index,
            verified_source=(before, fingerprint), qualified_pts=qualified_pts,
        )
    qualification = archive["database_sampling"]
    archive["occurrence_decoder"] = index_decoder
    if not _same_snapshot(before, media.stat()):
        raise ValueError("Source changed during DSA acquisition")
    if decode is None:
        decode = qualify_native_occurrences(db, stream, media, before, index_decoder, qualification)
    else:
        archive["occurrence_ffmpeg_build"] = index_build
    stream, _, _ = _check_source(
        db, stream_id, decode, media, archive, verified=(before, fingerprint),
    )
    if decoder == "d3d11va" and ffmpeg_build() != qualification["ffmpeg_build"]:
        raise ValueError("FFmpeg build changed during DSA acquisition")
    # This structured evidence is stored directly in SQLite. There is no filesystem locator
    # for a manifest and no managed JPEG to preserve or clean up.
    archive.update(native_version=1, stream_id=stream_id, decode_id=decode)
    archive["archive_id"] = f"dsa-native-scene:{uuid4()}"
    with _write_scope(db):
        if not _same_snapshot(before, media.stat()):
            raise ValueError("Source changed during DSA scene creation")
        install_dsa_evidence(db)
        scope, _, frame_set, _ = _register_scene(db, _json(archive), archive, stream, decode, _json(spec))
        if _has_ambiguous_members(db, frame_set):
            raise ValueError("DSA scene contains ambiguous frame occurrences")
    return scope


def _load_scene(db, project_id, scene_id):
    present = db.execute("""
        SELECT s.target_revision_id,f.frame_set_id,f.source_revision_id
        FROM review_scope s JOIN frame_set f ON f.frame_set_id=?
        JOIN dsa_target_revision t USING(target_revision_id)
        JOIN dsa_target d USING(target_id)
        WHERE s.review_scope_id=? AND f.project_id=? AND d.project_id=f.project_id
    """, (_id("input", scene_id), scene_id, project_id)).fetchone()
    if present is None:
        raise ValueError("No DSA scene with that ID in this project")
    archive = _object(latest_original(db, scene_id, "archive"))
    if archive.get("native_version") != 1:
        raise ValueError("Select a database-native DSA scene")
    by_label = {}
    for ordinal, frame in enumerate(archive["frames"]):
        label = frame["frame_id"]
        row = db.execute("""
            SELECT m.frame_id,a.acquisition_id,c.pts,t.sha256
            FROM frame_set_member m JOIN canonical_frame c USING(frame_id)
            JOIN frame_acquisition a ON a.frame_id=m.frame_id AND a.acquisition_id=?
            JOIN artifact t USING(artifact_id)
            WHERE m.frame_set_id=? AND m.ordinal=? AND c.stream_id=?
        """, (_id("acquisition", scene_id, label), present["frame_set_id"], ordinal,
              archive["stream_id"])).fetchone()
        if row is None or tuple(row)[2:] != (frame["pts"], frame["image_sha256"]):
            raise ValueError("DSA scene differs from its sealed acquisition")
        by_label[label] = tuple(row)[:2]
    return present, archive, by_label


def create_native_run(db, project_id, scene_id, *, model, batch_size, ollama_url=DEFAULT_OLLAMA_URL):
    """Create a pending run and its ordered, immutable prompts and model inputs."""
    analyzer = LocalOllamaAnalyzer(base_url=ollama_url, model=model, max_images=batch_size)
    run_id = f"dsa-native-run:{uuid4()}"
    with _write_scope(db):
        scene, archive, _ = _load_scene(db, project_id, scene_id)
        archive_raw = latest_original(db, scene_id, "archive")
        plan = []
        for offset in range(0, len(archive["frames"]), batch_size):
            batch = archive["frames"][offset:offset + batch_size]
            request = directed_request(analyzer.model, *_build_prompt(archive["scene"], batch), [])
            request["messages"][1].pop("images")
            plan.append({
                "frame_ids": [frame["frame_id"] for frame in batch],
                "submitted_image_sha256": [frame["image_sha256"] for frame in batch],
                "request": request,
            })
        config = {
            "native_version": 1, "review_scope_id": scene_id, "stream_id": archive["stream_id"],
            "decode_id": archive["decode_id"], "archive_sha256": sha256(archive_raw).hexdigest(),
            "prompt_version": DIRECTED_PROMPT_VERSION, "batch_size": batch_size,
            "ollama_url": analyzer.base_url, "automatic_retries": 1, "fallback_model": None,
            "batches": plan,
        }
        source, target, frame_set = (scene[key] for key in
                                     ("source_revision_id", "target_revision_id", "frame_set_id"))
        db.execute("""
            INSERT INTO dsa_request(dsa_request_id,project_id,source_revision_id,
                                    target_revision_id,input_frame_set_id) VALUES (?,?,?,?,?)
        """, (run_id, project_id, source, target, frame_set))
        db.execute("""
            INSERT INTO model_run(model_run_id,project_id,source_revision_id,workflow_type,
                                  input_frame_set_id,dsa_request_id,target_revision_id,model_name,
                                  configuration_json) VALUES (?,?,?,'dsa',?,?,?,?,?)
        """, (run_id, project_id, source, frame_set, run_id, target, analyzer.model,
              _json(config).decode()))
    return run_id


def _load_run(db, project_id, run_id):
    row = db.execute("""
        SELECT * FROM model_run WHERE project_id=? AND model_run_id=? AND workflow_type='dsa'
    """, (project_id, run_id)).fetchone()
    if row is None:
        raise ValueError("No DSA run with that ID in this project")
    config = json.loads(row["configuration_json"])
    if config.get("native_version") != 1:
        raise ValueError("Select a database-native DSA run")
    return row, config


def _model_digest(analyzer):
    tags = analyzer._request_json("GET", "/api/tags").get("models")
    name = analyzer.model
    if ":" not in name.rsplit("/", 1)[-1]:
        name += ":latest"
    for entry in tags if isinstance(tags, list) else ():
        if isinstance(entry, dict) and name in (entry.get("name"), entry.get("model")):
            digest = entry.get("digest")
            if isinstance(digest, str) and digest.strip():
                return digest
    raise ValueError(f"Local Ollama does not report an installed digest for {name}")


class _SupersededRun(ValueError):
    """A newer explicit resume owns the run's checkpoint transactions."""


def _check_session(db, run_id, session):
    latest = latest_original(db, run_id, "run")
    if not latest or _object(latest).get("session_number") != session:
        raise _SupersededRun("This DSA execution was superseded by a resume")


def _start_session(db, run_id, digest, timeout, limits, frames):
    with _write_scope(db):
        status = db.execute("SELECT status FROM model_run WHERE model_run_id=?", (run_id,)).fetchone()[0]
        if status == "completed":
            return None
        previous = latest_original(db, run_id, "run")
        if previous:
            verify_original(db, run_id, "run", "model-pin", _json({"digest": digest}))
        else:
            preserve(db, run_id, "run", "model-pin", _json({"digest": digest}))
        session = (_object(previous).get("session_number", 0) if previous else 0) + 1
        db.execute("UPDATE model_run SET status='running' WHERE model_run_id=?", (run_id,))
        if not previous:
            db.executemany(
                "INSERT INTO run_frame_coverage VALUES (?,?,?,NULL,'pending')",
                ((_id("coverage", run_id, frame), run_id, frame) for frame, _ in frames.values()),
            )
        for invocation, request in db.execute("""
            SELECT invocation_id,request_json FROM model_invocation
            WHERE model_run_id=? AND status='submitted'
        """, (run_id,)).fetchall():
            record = {
                **json.loads(request), "validation_status": "interrupted", "response_received": False,
                "error": "Interrupted before a response checkpoint; delivery is unknown.",
            }
            preserve(db, run_id, "attempt", invocation, _json(record))
            close_dsa_invocation(db, invocation, run_id, record, "execution_failed", None)
        preserve(db, run_id, "run", f"session-{session}-start", _json({
            "session_number": session, "started_at": _now(), "timeout_seconds": timeout,
            "max_consecutive_unresolved": limits[0], "max_total_unresolved": limits[1],
        }))
    return session


def _attempt(db, run_id, session, index, plan, images, frames, analyzer):
    with _write_scope(db):
        _check_session(db, run_id, session)
        ordinal, attempt = db.execute("""
            SELECT count(*)+1,
                   count(CASE WHEN json_extract(request_json,'$.batch_index')=? THEN 1 END)+1
            FROM model_invocation WHERE model_run_id=?
        """, (index, run_id)).fetchone()
        invocation = _id("invocation", run_id, index, attempt)
        record = {**plan, "batch_index": index, "session_number": session, "attempt_number": attempt}
        open_dsa_invocation(db, invocation, run_id, ordinal, record, plan["frame_ids"], frames)
    request = _object(_json(plan["request"]))
    request["messages"][1]["images"] = images
    record.update(response_received=False, expected_assessment_count=len(images),
                  actual_assessment_count=None)
    bodies = []
    assessments = submit_directed_batch(analyzer, request, record, capture_body=bodies.append)
    status = ("completed" if assessments else
              "invalid" if record["response_received"] else "execution_failed")
    superseded = False
    with _write_scope(db):
        try:
            _check_session(db, run_id, session)
        except _SupersededRun:
            superseded = True
            name = invocation + "/late"
        else:
            name = invocation
            close_dsa_invocation(db, invocation, run_id, record, status, assessments)
        if bodies:
            preserve(db, run_id, "attempt", name + "/http-body", bodies[0])
        preserve(db, run_id, "attempt", name, _json(record))
    if superseded:
        raise _SupersededRun("This DSA execution was superseded by a resume")
    return status == "completed"


def _regenerate_batches(db, scene, archive, config, pending):
    path = _source_location(db, scene["source_revision_id"])
    source, before = verify_pass2_source(db, archive["stream_id"], path)
    pin = archive["database_sampling"]
    decoder = archive["sampling"]["decoder"]
    stream_index = pin["stream_index"] if pin["explicit_stream_selection"] else None
    index, base, origin = scheduled_source_timing(source, stream_index)
    if (index != pin["stream_index"] or [base.numerator, base.denominator] != pin["time_base"]
            or origin != Decimal(pin["movie_timeline_origin_seconds"])):
        raise ValueError("DSA source timing differs from the sealed scene")
    if decoder == "d3d11va" and ffmpeg_build() != pin["ffmpeg_build"]:
        raise ValueError("DSA analysis requires the original qualified FFmpeg build")
    if _has_ambiguous_members(db, scene["frame_set_id"]):
        raise ValueError("DSA scene frame occurrences are ambiguous")
    schedule = dsa_schedule(archive)
    size = config["batch_size"]
    targets = tuple(target for i in pending for target in schedule.targets[i * size:(i + 1) * size])
    replay = SamplingSchedule(schedule.time_range, targets, schedule.strategy)
    frame_inputs = {frame["frame_id"]: frame for frame in archive["frames"]}
    options = {"stream_index": stream_index}
    if decoder == "software" and archive.get("occurrence_decoder") == "d3d11va":
        options["qualified_pts"] = _read_decode(db, archive["decode_id"])[1]["pts"]
    with closing(iter_scheduled_frames(source, replay, decoder, **options)) as samples:
        for i in pending:
            plan = config["batches"][i]
            with timed_phase("Extract DSA batch frames", decoder=decoder, batch=i + 1):
                images = _encode_batch(samples, frame_inputs, plan, archive, base)
            if not _same_snapshot(before, source.stat()):
                raise ValueError("DSA source changed during regeneration")
            if decoder == "d3d11va" and ffmpeg_build() != pin["ffmpeg_build"]:
                raise ValueError("FFmpeg build changed during DSA regeneration")
            yield i, images


def _encode_batch(samples, frame_inputs, plan, archive, base):
    images = []
    for label, digest in zip(plan["frame_ids"], plan["submitted_image_sha256"], strict=True):
        expected = frame_inputs[label]
        sample = next(samples, None)
        if (sample is None or sample.pts != expected["pts"] or sample.time_base != base
                or sample.requested_timestamp != Decimal(expected["requested_timestamp"])
                or sample.timestamp != Decimal(expected["actual_timestamp"])):
            raise ValueError("DSA regeneration did not select the pinned frame")
        image = _archive_image(sample.image, archive["sampling"]["image_max_side"])
        encoded = BytesIO()
        image.save(encoded, format="JPEG", quality=archive["sampling"]["jpeg_quality"],
                   optimize=False)
        raw = encoded.getvalue()
        if sha256(raw).hexdigest() != digest:
            raise ValueError("Regenerated JPEG differs from the pinned model input")
        images.append(b64encode(raw).decode("ascii"))
    return images


def execute_native_run(db, project_id, run_id, *, timeout_seconds=900,
                       max_consecutive_unresolved=3, max_total_unresolved=10):
    """Execute or explicitly resume the pinned run. Completed batches are never resubmitted."""
    if db.in_transaction:
        raise ValueError("DSA execution requires an idle database connection")
    limits = max_consecutive_unresolved, max_total_unresolved
    if any(type(limit) is not int or limit < 1 for limit in limits):
        raise ValueError("Circuit breaker limits must be positive integers")
    run, config = _load_run(db, project_id, run_id)
    if run["status"] == "completed":
        return "completed"
    scope = config["review_scope_id"]
    scene, archive, frames = _load_scene(db, project_id, scope)
    if (run["input_frame_set_id"] != scene["frame_set_id"]
            or archive["stream_id"] != config["stream_id"]
            or sha256(latest_original(db, scope, "archive")).hexdigest() != config["archive_sha256"]):
        raise ValueError("DSA run differs from its sealed scene")
    analyzer = LocalOllamaAnalyzer(base_url=config["ollama_url"], model=run["model_name"],
                                  max_images=config["batch_size"], timeout_seconds=timeout_seconds)
    session = _start_session(db, run_id, _model_digest(analyzer), timeout_seconds, limits, frames)
    if session is None:
        return "completed"

    done = {row[0] for row in db.execute("""
        SELECT json_extract(request_json,'$.batch_index') FROM model_invocation
        WHERE model_run_id=? AND status='completed'
    """, (run_id,))}
    pending = [i for i in range(len(config["batches"])) if i not in done]
    phase_event("DSA pending work", remaining_windows=len(pending))
    consecutive = total = 0
    remaining = len(pending)
    try:
        if pending:
            with closing(_regenerate_batches(db, scene, archive, config, pending)) as batches:
                for index, images in batches:
                    plan = config["batches"][index]
                    with timed_phase("DSA inference", batch=index + 1):
                        resolved = any(_attempt(db, run_id, session, index, plan, images, frames, analyzer)
                                       for _ in range(config["automatic_retries"] + 1))
                    if resolved:
                        remaining -= 1
                        phase_event("DSA pending work", remaining_windows=remaining)
                        consecutive = 0
                        continue
                    consecutive += 1
                    total += 1
                    if consecutive >= limits[0] or total >= limits[1]:
                        break
    except _SupersededRun:
        raise
    except (ValueError, OSError, MediaSamplingError) as exc:
        _finish_session(db, run_id, session, error=str(exc))
        raise
    return _finish_session(db, run_id, session)


def _finish_session(db, run_id, session, *, error=None):
    with _write_scope(db):
        _check_session(db, run_id, session)
        missing = db.execute("""
            SELECT count(*) FROM run_frame_coverage WHERE model_run_id=? AND status<>'completed'
        """, (run_id,)).fetchone()[0]
        status = "interrupted" if missing or error else "completed"
        ended = _now()
        preserve(db, run_id, "run", f"session-{session}-end", _json({
            "session_number": session, "ended_at": ended, "status": status,
            "unresolved_frame_count": missing, **({"error": error} if error else {}),
        }))
        db.execute("UPDATE model_run SET status=?,completed_at=? WHERE model_run_id=?",
                   (status, ended if status == "completed" else None, run_id))
    return status
