"""Explicit database-native DSA scene, model run and recovery services."""

import json
import logging
import os
from base64 import b64encode
from collections.abc import Mapping
from contextlib import closing, nullcontext
from datetime import UTC, datetime
from decimal import Decimal
from fractions import Fraction
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from subprocess import SubprocessError
from uuid import uuid4

from aeyes.analysis.directed_scene import (
    DIRECTED_PROMPT_VERSION,
    _archive_image,
    _build_prompt,
    _movie_fingerprint,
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
from aeyes.video.sampling import SamplingSchedule, UniformFpsPolicy

from .database import reference_schema
from .dsa_evidence import install_dsa_evidence, latest_original, original, preserve, verify_original
from .dsa_parity import _check_source, _object, dsa_schedule
from .dsa_writer import (
    _has_ambiguous_members,
    _id,
    _register_scene,
    close_dsa_invocation,
    open_dsa_invocation,
    qualify_native_occurrences,
)
from .frame_cache import load_frame, remember_frame, save_frame
from .native_worker import native_worker, worker_status
from .operations import OperationConflictError, claim_operation, finish_operation
from .pass2_evidence import (
    _read_decode,
    _stream,
    install_pass2_editorial_schema,
    preferred_occurrence_decoder,
)
from .pass2_outputs import verify_pass2_source
from .paths import managed_asset_root
from .progress import NativeOperationCancelled, check_cancelled, phase_event, timed_phase
from .source import _same_snapshot, _write_scope, verify_registered_source

_LOG = logging.getLogger(__name__)
_PREPARATION = "dsa_native.prepare"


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


def create_native_scene(db, project_id, specification, **options):
    """Compatibility entry point that defines and prepares a scene in one call."""
    preparation_id = define_native_scene(db, project_id, specification, **options)
    return prepare_native_scene(db, project_id, preparation_id)


def define_native_scene(db, project_id, specification, *, fps=4, decoder="software",
                        image_max_side=DEFAULT_IMAGE_MAX_SIDE, jpeg_quality=DEFAULT_JPEG_QUALITY,
                        video_stream_index=None, occurrence_decoder=None, source_revision_id=None):
    """Save the definition and source revision without opening the media."""
    spec = validate_scene_specification(_object(_json(specification)))
    if len(spec["scene"]["filters"]) != 1:
        raise ValueError("Database-native DSA requires a single filter per scene")
    if type(fps) is not int:
        raise ValueError("Enter a whole-number sampling rate")
    UniformFpsPolicy(fps)
    if (type(image_max_side) is not int or image_max_side < 1
            or type(jpeg_quality) is not int or not 1 <= jpeg_quality <= 100):
        raise ValueError("Enter valid JPEG settings")
    if video_stream_index is not None and (type(video_stream_index) is not int or video_stream_index < 0):
        raise ValueError("Enter a non-negative stream index")
    if decoder not in {"software", "d3d11va"} or occurrence_decoder not in {None, "software", "d3d11va"}:
        raise ValueError("Select a supported image or occurrence decoder")
    if decoder == "d3d11va" and (occurrence_decoder == "software" or video_stream_index is not None):
        raise ValueError("D3D11VA images require hardware indexing of the primary stream")
    preparation_id = f"dsa-prepare:{uuid4()}"
    with _write_scope(db):
        source = db.execute("""
            SELECT s.source_revision_id,s.duration_num,s.duration_den FROM project p
            JOIN source_media_revision s ON s.project_id=p.project_id
                AND s.source_revision_id=coalesce(?,p.active_source_revision_id)
            WHERE p.project_id=? AND p.status='active' AND s.verification_status='verified'
        """, (source_revision_id, project_id)).fetchone()
        if source is None:
            raise ValueError("Database-native DSA requires a registered source")
        if (source["duration_num"] is not None and
                Decimal(spec["scene"]["end_seconds"]) * source["duration_den"] > source["duration_num"]):
            raise ValueError("Scene end boundary exceeds the registered movie duration")
        install_dsa_evidence(db)
        db.execute("""
            INSERT INTO project_operation(operation_id,project_id,operation_type,state_json)
            VALUES (?,?,?,'{}')
        """, (preparation_id, project_id, _PREPARATION))
        preserve(db, preparation_id, "scene", "preparation-definition", _json({
            "source_revision_id": source["source_revision_id"], "specification": spec, "fps": fps,
            "decoder": decoder, "occurrence_decoder": occurrence_decoder,
            "image_max_side": image_max_side, "jpeg_quality": jpeg_quality,
            "video_stream_index": video_stream_index,
        }))
    return preparation_id


def revise_native_scene(db, project_id, preparation_id, start_seconds, end_seconds, *,
                        scene_fields=None, filter_fields=None, sampling_fields=None):
    """Save edits as a new preparation linked to the original scene."""
    edits = (
        (scene_fields or {}, {"title", "description"}),
        (filter_fields or {}, {"category", "instructions", "exclusions"}),
        (sampling_fields or {}, {"fps", "decoder", "occurrence_decoder"}),
    )
    if any(not isinstance(fields, Mapping) or fields.keys() - allowed for fields, allowed in edits):
        raise ValueError("Unsupported scene revision fields")
    with _write_scope(db):
        if not db.execute("""
            SELECT 1 FROM project_operation
            WHERE project_id=? AND operation_id=? AND operation_type=?
        """, (project_id, preparation_id, _PREPARATION)).fetchone():
            raise ValueError("Select a saved scene from this project")
        definition = _object(original(db, preparation_id, "scene", "preparation-definition"))
        spec = definition.pop("specification")
        spec["scene"].update(id=str(uuid4()), start_seconds=start_seconds, end_seconds=end_seconds)
        spec["scene"].update(edits[0][0])
        spec["scene"]["filters"][0].update(edits[1][0])
        definition.update(edits[2][0])
        revised_id = define_native_scene(db, project_id, spec, **definition)
        preserve(db, revised_id, "scene", "revised-from", _json({"preparation_id": preparation_id}))
    return revised_id


def _scene_preparation(db, project_id, scene_id):
    row = db.execute("""
        SELECT operation_id FROM project_operation
        WHERE project_id=? AND operation_type=? AND status='completed'
        AND json_extract(state_json,'$.scene_id')=?
    """, (project_id, _PREPARATION, scene_id)).fetchone()
    return row[0] if row else None


def rename_scene(db, project_id, display_name, *, preparation_id=None, scene_id=None):
    """Change the presentation name assigned to a saved DSA scene."""
    name = display_name.strip() if isinstance(display_name, str) else ""
    if not name or not name.isprintable():
        raise ValueError("Enter a non-empty scene name on one line")
    if (preparation_id is None) == (scene_id is None):
        raise ValueError("Select one saved scene from this project")
    with _write_scope(db):
        if scene_id is not None:
            preparation_id = _scene_preparation(db, project_id, scene_id)
        if preparation_id is not None:
            if not db.execute("""
                SELECT 1 FROM project_operation
                WHERE project_id=? AND operation_id=? AND operation_type=?
            """, (project_id, preparation_id, _PREPARATION)).fetchone():
                raise ValueError("Select a saved scene from this project")
            db.execute("""
                CREATE TABLE IF NOT EXISTS dsa_scene_display_name(
                    preparation_id TEXT PRIMARY KEY REFERENCES project_operation(operation_id) ON DELETE CASCADE,
                    display_name TEXT NOT NULL
                )
            """)
            db.execute("""
                INSERT INTO dsa_scene_display_name VALUES (?,?)
                ON CONFLICT(preparation_id) DO UPDATE SET display_name=excluded.display_name
            """, (preparation_id, name))
        else:
            if not db.execute("""
                SELECT 1 FROM review_scope s JOIN dsa_target_revision USING(target_revision_id)
                JOIN dsa_target USING(target_id)
                WHERE project_id=? AND s.review_scope_id=? AND scope_type='dsa_target'
                UNION ALL
                SELECT 1 FROM model_run WHERE project_id=? AND workflow_type='dsa'
                AND coalesce(json_extract(configuration_json,'$.review_scope_id'),dsa_request_id)=?
            """, (project_id, scene_id, project_id, scene_id)).fetchone():
                raise ValueError("Select a saved scene from this project")
            db.execute("""
                CREATE TABLE IF NOT EXISTS dsa_registered_scene_display_name(
                    project_id TEXT NOT NULL REFERENCES project(project_id),
                    scene_id TEXT NOT NULL,
                    display_name TEXT NOT NULL,
                    PRIMARY KEY(project_id,scene_id)
                )
            """)
            db.execute("""
                INSERT INTO dsa_registered_scene_display_name VALUES (?,?,?)
                ON CONFLICT(project_id,scene_id) DO UPDATE SET display_name=excluded.display_name
            """, (project_id, scene_id, name))
    return name


def scene_display_names(db, project_id):
    tables = {row[0] for row in db.execute("""
        SELECT name FROM sqlite_schema WHERE name IN ('dsa_scene_display_name','dsa_registered_scene_display_name')
    """)}
    names = {}
    if "dsa_scene_display_name" in tables:
        names.update(db.execute("""
            SELECT preparation_id,display_name FROM dsa_scene_display_name
            JOIN project_operation ON operation_id=preparation_id WHERE project_id=?
        """, (project_id,)))
    if "dsa_registered_scene_display_name" in tables:
        names.update(db.execute("""
            SELECT scene_id,display_name FROM dsa_registered_scene_display_name WHERE project_id=?
        """, (project_id,)))
    return names


def scene_display_name(db, project_id, scope, title):
    names = scene_display_names(db, project_id)
    if not names:
        return title
    return names.get(_scene_preparation(db, project_id, scope)) or names.get(scope, title)


def pending_native_scenes(db, project_id):
    rows = db.execute("""
        SELECT operation_id,status,state_json FROM project_operation
        WHERE project_id=? AND operation_type=? AND status<>'completed'
        ORDER BY created_at,operation_id
    """, (project_id, _PREPARATION))
    names = scene_display_names(db, project_id)
    scenes = []
    for identity, stored_status, state_json in rows:
        definition = _object(original(db, identity, "scene", "preparation-definition"))
        status, progress = worker_status(db, identity, stored_status)
        state = json.loads(state_json)
        if status == "interrupted":
            status = state.get("outcome", status)
        scenes.append(dict(definition, preparation_id=identity, status=status, progress=progress,
                           error=state.get("error"), display_name=names.get(identity)))
    return scenes


@native_worker("preparation_id")
def prepare_native_scene(db, project_id, preparation_id):
    """Retry preparation of a saved scene, preserving committed index work."""
    with _write_scope(db):
        row = db.execute("""
            SELECT status,state_json FROM project_operation
            WHERE project_id=? AND operation_type=? AND operation_id=?
        """, (project_id, _PREPARATION, preparation_id)).fetchone()
        if row is None:
            raise ValueError("Select a saved scene definition")
        if row["status"] == "completed":
            return json.loads(row["state_json"])["scene_id"]
        definition = _object(original(db, preparation_id, "scene", "preparation-definition"))
        if row["status"] == "running":
            db.execute("""
                UPDATE project_operation SET status='interrupted',lease_owner=NULL,
                    lease_expires_at=NULL,heartbeat_at=NULL WHERE operation_id=?
            """, (preparation_id,))
        lease = claim_operation(db, preparation_id, str(uuid4()), lease_seconds=86400,
                                resume_validated=True)

    def end(status, state):
        db.execute("UPDATE project_operation SET state_json=? WHERE operation_id=?",
                   (_json(state).decode(), preparation_id))
        finish_operation(db, preparation_id, lease.worker_id, status, attempt_number=lease.attempt_number)

    try:
        media = _source_location(db, definition["source_revision_id"])
        if os.name == "nt":
            from .windows_staging import open_payload

            guard = open_payload(media, create=False)
        else:
            guard = nullcontext()
        with guard, timed_phase("Prepare directed scene"):
            return _seal_scene(db, media, definition, preparation_id, end)
    except (NativeOperationCancelled, OperationConflictError, ValueError, OSError,
            MediaSamplingError, SubprocessError) as exc:
        with _write_scope(db):
            outcome = "cancelled" if isinstance(exc, NativeOperationCancelled) else "failed"
            end("interrupted", {"outcome": outcome, "error": str(exc)})
        raise


def _reuse_scene_acquisition(db, media, definition, preparation_id, stream, decode, fingerprint):
    """Reuse a sealed ancestor's exact schedule and original JPEG digests."""
    revision = definition["source_revision_id"]
    scene = definition["specification"]["scene"]
    seen = {preparation_id}
    while parent := original(db, preparation_id, "scene", "revised-from"):
        preparation_id = _object(parent)["preparation_id"]
        if preparation_id in seen:
            raise ValueError("Cycle in scene revision history")
        seen.add(preparation_id)
        row = db.execute("""
            SELECT json_extract(state_json,'$.scene_id') FROM project_operation
            WHERE operation_id=? AND project_id=? AND operation_type=? AND status='completed'
        """, (preparation_id, stream["project_id"], _PREPARATION)).fetchone()
        if row is None:
            continue
        _, archive, _ = _load_scene(db, stream["project_id"], row[0])
        sampling = archive["sampling"]
        pin = archive["database_sampling"]
        if (
            archive["decode_id"] != decode
            or archive["stream_id"] != stream["stream_id"]
            or archive["database_source_sha256"] != fingerprint.full_sha256
            or pin["explicit_stream_selection"] != (definition["video_stream_index"] is not None)
            or sampling["sampling_rate"] != f"{definition['fps']}fps"
            or any(sampling[key] != definition[key] for key in ("decoder", "image_max_side", "jpeg_quality"))
            or any(Decimal(sampling["time_range"][key]) != Decimal(scene[key])
                   for key in ("start_seconds", "end_seconds"))
        ):
            continue

        root = managed_asset_root(db)
        schedule = dsa_schedule(archive)
        missing, targets = [], []
        for target, frame in zip(schedule.targets, archive["frames"], strict=True):
            check_cancelled()
            if load_frame(root, revision, frame["image_sha256"]) is None:
                missing.append(frame)
                targets.append(target)
        if missing:
            replay = SamplingSchedule(schedule.time_range, tuple(targets), schedule.strategy)
            options = {"stream_index": definition["video_stream_index"]}
            if sampling["decoder"] == "software" and archive.get("occurrence_decoder") == "d3d11va":
                options["qualified_pts"] = _read_decode(db, decode)[1]["pts"]
            plan = {"frame_ids": [frame["frame_id"] for frame in missing],
                    "submitted_image_sha256": [frame["image_sha256"] for frame in missing]}
            base = Fraction(*pin["time_base"])
            with closing(iter_scheduled_frames(media, replay, sampling["decoder"], **options)) as samples:
                for raw in _encode_batch(samples, {frame["frame_id"]: frame for frame in missing},
                                         plan, archive, base):
                    check_cancelled()
                    save_frame(root, revision, raw)
        archive["reused_acquisition_from"] = row[0]
        archive["scene"] = scene
        archive["movie"].update(source_path=str(media), modified_time_ns=media.stat().st_mtime_ns,
                                fingerprint=_movie_fingerprint(media))
        return archive
    return None


def _seal_scene(db, media, definition, preparation_id, end):
    spec, fps, decoder = (definition[key] for key in ("specification", "fps", "decoder"))
    video_stream_index = definition["video_stream_index"]
    streams = dict(db.execute("""
        SELECT stream_index,stream_id FROM video_stream WHERE source_revision_id=?
    """, (definition["source_revision_id"],)))
    if not streams or (video_stream_index is not None and video_stream_index not in streams):
        raise ValueError("The selected stream is absent from the registered project")
    registered = _stream(db, next(iter(streams.values())))
    media, before, fingerprint = verify_registered_source(db, registered, media, establish=True)
    index, _, _ = scheduled_source_timing(media, video_stream_index)
    if index not in streams:
        raise ValueError("The selected stream is absent from the registered project")
    stream_id = streams[index]
    stream = _stream(db, stream_id)
    install_pass2_editorial_schema(db)
    check_cancelled()
    info = probe_media(media)
    primary = info.primary_video is not None and info.primary_video.index == index
    qualification = {"primary_video": primary, "explicit_stream_selection": video_stream_index is not None}
    index_decoder = preferred_occurrence_decoder(
        db, stream, decoder, definition["occurrence_decoder"], primary=primary and video_stream_index is None,
    )
    if index_decoder == "d3d11va":
        if not primary or video_stream_index is not None:
            raise ValueError("Hardware occurrence indexing requires the default primary video stream")
        qualification["ffmpeg_build"] = ffmpeg_build()
    decode = qualify_native_occurrences(db, stream, media, before, index_decoder, qualification)
    qualified_pts = _read_decode(db, decode)[1]["pts"] if decoder == "software" and index_decoder == "d3d11va" else None
    check_cancelled()
    root = managed_asset_root(db)

    def cache_image(data):
        save_frame(root, definition["source_revision_id"], data)

    with timed_phase("Prepare scene images", decoder=decoder):
        archive = _reuse_scene_acquisition(db, media, definition, preparation_id, stream, decode, fingerprint)
        if archive is None:
            archive = acquire_directed_scene(
                media, spec, fps=fps, decoder=decoder, image_max_side=definition["image_max_side"],
                jpeg_quality=definition["jpeg_quality"], qualify_database=True, video_stream_index=video_stream_index,
                verified_source=(before, fingerprint), qualified_pts=qualified_pts, check_stop=check_cancelled,
                cache_image=cache_image,
            )
    qualification = archive["database_sampling"]
    if fingerprint.acceptance_id:
        archive["source_acceptance_id"] = fingerprint.acceptance_id
    archive["occurrence_decoder"] = index_decoder
    if not _same_snapshot(before, media.stat()):
        raise ValueError("Source changed during DSA acquisition")
    if index_decoder == "d3d11va" and decoder != index_decoder:
        archive["occurrence_ffmpeg_build"] = _read_decode(db, decode)[1]["census"]["ffmpeg_build"]
    _LOG.info("Prepared %d scene images using %s with occurrence index %s",
              len(archive["frames"]), decoder, decode)
    check_cancelled()
    stream, _, _ = _check_source(
        db, stream_id, decode, media, archive, verified=(before, fingerprint), registered_source=True,
    )
    if decoder == "d3d11va" and ffmpeg_build() != qualification["ffmpeg_build"]:
        raise ValueError("FFmpeg build changed during DSA acquisition")
    # This structured evidence is stored directly in SQLite. There is no filesystem locator
    # for a manifest and no managed JPEG to preserve or clean up.
    archive.update(native_version=1, stream_id=stream_id, decode_id=decode,
                   managed_frames=root is not None, source_verification=fingerprint.verification)
    archive["archive_id"] = f"dsa-native-scene:{preparation_id.split(':', 1)[1]}"
    with _write_scope(db):
        if not _same_snapshot(before, media.stat()):
            raise ValueError("Source changed during DSA scene creation")
        install_dsa_evidence(db)
        scope, _, frame_set, _ = _register_scene(db, _json(archive), archive, stream, decode, _json(spec))
        if _has_ambiguous_members(db, frame_set):
            raise ValueError("DSA scene contains ambiguous frame occurrences")
        end("completed", {"scene_id": scope})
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


def _reopen_cancelled_run(db, run_id, previous):
    """Resume a pre-pause native run within the existing v1 schema contract."""
    if not previous or _object(previous).get("status") != "cancelled":
        raise ValueError("Cancelled analysis has no resumable session checkpoint")
    definitions = reference_schema()[0]
    guards = {
        name: definitions[("trigger", name)]
        for name in ("dsa_request_status_guard", "model_run_transition_guard",
                     "model_run_terminal_update_guard")
    }
    for name, statement in guards.items():
        current = db.execute("SELECT sql FROM sqlite_schema WHERE type='trigger' AND name=?", (name,)).fetchone()
        if current is None or current[0] != statement:
            raise ValueError("Cannot resume with unrecognized analysis lifecycle guards")

    # An exclusive writer transaction hides the temporary DDL and rolls it
    # back on failure. Restore the exact v1 guards before any batch work.
    for name in guards:
        db.execute(f"DROP TRIGGER {name}")
    db.execute("""
        UPDATE model_run SET status='running',completed_at=NULL
        WHERE model_run_id=? AND status='cancelled'
    """, (run_id,))
    for statement in guards.values():
        db.execute(statement)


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
        if status == "cancelled":
            _reopen_cancelled_run(db, run_id, previous)
        else:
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
    check_cancelled()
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
    source, before = verify_pass2_source(db, archive["stream_id"], path, native=True, establish=True)
    pin = archive["database_sampling"]
    decoder = archive["sampling"]["decoder"]
    stream_index = pin["stream_index"] if pin["explicit_stream_selection"] else None
    if _has_ambiguous_members(db, scene["frame_set_id"]):
        raise ValueError("DSA scene frame occurrences are ambiguous")
    schedule = dsa_schedule(archive)
    size = config["batch_size"]
    root = managed_asset_root(db)
    revision = scene["source_revision_id"]
    frame_inputs = {frame["frame_id"]: frame for frame in archive["frames"]}
    extraction = None

    def extraction_setup():
        index, base, origin = scheduled_source_timing(source, stream_index)
        if (index != pin["stream_index"] or [base.numerator, base.denominator] != pin["time_base"]
                or origin != Decimal(pin["movie_timeline_origin_seconds"])):
            raise ValueError("DSA source timing differs from the sealed scene")
        if decoder == "d3d11va" and ffmpeg_build() != pin["ffmpeg_build"]:
            raise ValueError("DSA analysis requires the original qualified FFmpeg build")
        options = {"stream_index": stream_index}
        if decoder == "software" and archive.get("occurrence_decoder") == "d3d11va":
            options["qualified_pts"] = _read_decode(db, archive["decode_id"])[1]["pts"]
        return base, options

    # Work one batch at a time to bound image memory. A complete cache hit
    # needs no decoder. A miss opens one decoder for just the missing targets.
    for i in pending:
        check_cancelled()
        plan = config["batches"][i]
        images = [load_frame(root, revision, digest) for digest in plan["submitted_image_sha256"]]
        missing = [slot for slot, image in enumerate(images) if image is None]
        if missing:
            if extraction is None:
                extraction = extraction_setup()
            base, options = extraction
            replay = SamplingSchedule(schedule.time_range,
                                      tuple(schedule.targets[i * size + slot] for slot in missing),
                                      schedule.strategy)
            replay_plan = {key: [plan[key][slot] for slot in missing]
                           for key in ("frame_ids", "submitted_image_sha256")}
            with (timed_phase("Extract DSA batch frames", decoder=decoder, batch=i + 1),
                  closing(iter_scheduled_frames(source, replay, decoder, **options)) as samples):
                rebuilt = list(_encode_batch(samples, frame_inputs, replay_plan, archive, base))
            if not _same_snapshot(before, source.stat()):
                raise ValueError("DSA source changed during regeneration")
            if decoder == "d3d11va" and ffmpeg_build() != pin["ffmpeg_build"]:
                raise ValueError("FFmpeg build changed during DSA regeneration")
            for slot, raw in zip(missing, rebuilt, strict=True):
                images[slot] = raw
                remember_frame(root, revision, raw)
        if not _same_snapshot(before, source.stat()):
            raise ValueError("DSA source changed during analysis")
        yield i, [b64encode(raw).decode("ascii") for raw in images]


def _encode_batch(samples, frame_inputs, plan, archive, base):
    for label, digest in zip(plan["frame_ids"], plan["submitted_image_sha256"], strict=True):
        check_cancelled()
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
        yield raw


@native_worker("run_id")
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
    if run["status"] not in {"pending", "running", "interrupted", "cancelled"}:
        raise ValueError(f"DSA run cannot start from status {run['status']}")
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
    except NativeOperationCancelled:
        return _finish_session(db, run_id, session, cancelled=True)
    except _SupersededRun:
        raise
    except (ValueError, OSError, MediaSamplingError) as exc:
        _finish_session(db, run_id, session, error=str(exc))
        raise
    return _finish_session(db, run_id, session)


def _finish_session(db, run_id, session, *, error=None, cancelled=False):
    with _write_scope(db):
        _check_session(db, run_id, session)
        missing = db.execute("""
            SELECT count(*) FROM run_frame_coverage WHERE model_run_id=? AND status<>'completed'
        """, (run_id,)).fetchone()[0]
        status = "interrupted" if missing or error else "completed"
        outcome = "cancelled" if cancelled and missing else status
        ended = _now()
        preserve(db, run_id, "run", f"session-{session}-end", _json({
            "session_number": session, "ended_at": ended, "status": outcome,
            "unresolved_frame_count": missing, **({"error": error} if error else {}),
        }))
        db.execute("UPDATE model_run SET status=?,completed_at=? WHERE model_run_id=?",
                   (status, ended if status == "completed" else None, run_id))
    return outcome
