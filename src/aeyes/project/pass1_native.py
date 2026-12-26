"""Immutable movie-level plans for opt-in database-native Pass 1 v3."""

import json
from decimal import Decimal
from uuid import uuid4

from aeyes.analysis.ollama import (
    DEFAULT_IMAGE_MAX_SIDE,
    DEFAULT_JPEG_QUALITY,
    DEFAULT_OLLAMA_URL,
    LocalOllamaAnalyzer,
)
from aeyes.analysis.pass1_prompts_v3 import PASS1_V3_SYSTEM_PROMPT
from aeyes.analysis.selection_planner import SelectionRate, SelectionSchedule
from aeyes.analysis.taxonomy import FindingCategory
from aeyes.analysis.window_budget import (
    Pass1ImageBudget,
    derive_non_overlapping_pass1_window_plan,
    restore_non_overlapping_pass1_window_plan,
    serialize_non_overlapping_pass1_window_plan,
)
from aeyes.video.d3d11va_occurrences import ffmpeg_build
from aeyes.video.probe import probe_media
from aeyes.video.sampler import scheduled_source_timing
from aeyes.video.timestamps import TimeRange, parse_timestamp

from .database import read_snapshot
from .dsa_evidence import install_dsa_evidence, original, preserve
from .dsa_native import _now, _source_location
from .dsa_parity import _object
from .hashing import canonical_json_bytes
from .native_worker import worker_status
from .pass2_evidence import _stream, preferred_occurrence_decoder
from .source import _same_snapshot, _write_scope, verify_registered_source

_OPERATION = "pass1_native.scan"
_PLAN = "pass1-v3-plan"
_DEFAULT_RATE = SelectionRate(1, 1)
_DEFAULT_BUDGET = Pass1ImageBudget()


def create_native_pass1_scan(
    db, project_id, *, model, start="0", end=None, rate=_DEFAULT_RATE,
    budget=_DEFAULT_BUDGET, decoder="software", fallback_model=None,
    ollama_url=DEFAULT_OLLAMA_URL, occurrence_decoder=None,
):
    """Seal the source, explicit cadence, window budget and v3 assessment contract."""
    primary = LocalOllamaAnalyzer(base_url=ollama_url, model=model)
    fallback = (LocalOllamaAnalyzer(base_url=ollama_url, model=fallback_model).model
                if fallback_model is not None else None)
    if decoder not in {"software", "d3d11va"}:
        raise ValueError("Select software or D3D11VA for Pass 1")
    index_decoder = decoder if occurrence_decoder is None else occurrence_decoder
    if index_decoder not in {"software", "d3d11va"} or (
        decoder == "d3d11va" and index_decoder != decoder
    ):
        raise ValueError("Select a compatible occurrence indexing decoder")
    row = db.execute("""
        SELECT p.active_source_revision_id,r.full_sha256
        FROM project p JOIN source_media_revision r
        ON r.source_revision_id=p.active_source_revision_id AND r.project_id=p.project_id
        WHERE p.project_id=? AND p.status='active' AND r.verification_status='verified'
    """, (project_id,)).fetchone()
    if row is None:
        raise ValueError("Native Pass 1 requires an active registered source")
    source_id = row["active_source_revision_id"]
    source = _source_location(db, source_id)
    registered = db.execute("""
        SELECT stream_id FROM video_stream WHERE source_revision_id=? ORDER BY stream_index LIMIT 1
    """, (source_id,)).fetchone()
    if registered is None:
        raise ValueError("The registered source has no video stream")
    source, before, verification = verify_registered_source(
        db, _stream(db, registered[0]), source, establish=True,
    )
    info = probe_media(source)
    video = info.primary_video
    if video is None or info.duration is None or info.duration <= 0:
        raise ValueError("Native Pass 1 requires a primary video stream with known duration")
    index, base, origin = scheduled_source_timing(source)
    if index != video.index:
        raise ValueError("The Pass 1 sampler disagrees with the movie's primary stream")
    stream = db.execute("""
        SELECT stream_id,time_base_num,time_base_den FROM video_stream
        WHERE source_revision_id=? AND stream_index=?
    """, (source_id, index)).fetchone()
    if stream is None or tuple(stream)[1:] != (base.numerator, base.denominator):
        raise ValueError("Pass 1 source timing differs from the registered project stream")
    index_decoder = preferred_occurrence_decoder(
        db, _stream(db, stream["stream_id"]), decoder, occurrence_decoder,
    )

    if not isinstance(start, (str, Decimal)) or not (end is None or isinstance(end, (str, Decimal))):
        raise ValueError("Pass 1 timestamps must be exact decimal strings")
    lower = parse_timestamp(start)
    upper = info.duration if end in (None, "") else parse_timestamp(end)
    if not Decimal(0) <= lower < upper <= info.duration:
        raise ValueError("Select an increasing Pass 1 range inside the movie")
    schedule = SelectionSchedule(TimeRange(lower, upper), rate)
    if not schedule.selection_count:
        raise ValueError("The requested range contains no timestamps on the movie selection grid")
    windows = derive_non_overlapping_pass1_window_plan(schedule, budget=budget)
    scan_id = f"pass1-native:{uuid4()}"
    configuration = {
        "authority": "database", "schema_version": 1, "scan_id": scan_id,
        "project_id": project_id, "source_revision_id": source_id,
        "source_full_sha256": row["full_sha256"], "stream_id": stream["stream_id"],
        "stream_index": index, "time_base": [base.numerator, base.denominator],
        "origin_seconds": str(origin), "decoder": decoder,
        "movie_duration_seconds": str(info.duration), "source_verification": verification.verification,
        "image_encoding": {"max_side": DEFAULT_IMAGE_MAX_SIDE, "jpeg_quality": DEFAULT_JPEG_QUALITY},
        "model": primary.model, "fallback_model": fallback, "ollama_url": primary.base_url,
        "processing": {
            "stage": "pass1", "created_at": _now(), "model_id": primary.model,
            "prompt_version": "pass1-assessment-v3", "response_schema_version": "pass1-assessment-v3",
            "sampling": {"selection_rate": str(rate), "decoder": decoder},
            "preprocessing_version": "ffmpeg-normalization-v1", "algorithm_version": "pass1-v3",
        },
        "taxonomy": [category.value for category in FindingCategory],
        "system_prompt": PASS1_V3_SYSTEM_PROMPT,
        "window_plan": serialize_non_overlapping_pass1_window_plan(windows, budget=budget),
    }
    if verification.acceptance_id:
        configuration["source_acceptance_id"] = verification.acceptance_id
    if decoder == "d3d11va":
        configuration["ffmpeg_build"] = ffmpeg_build()
    if index_decoder != decoder:
        configuration["occurrence_decoder"] = index_decoder
        configuration["occurrence_ffmpeg_build"] = ffmpeg_build()
    with _write_scope(db):
        current = db.execute("""
            SELECT active_source_revision_id,status FROM project WHERE project_id=?
        """, (project_id,)).fetchone()
        if current is None or tuple(current) != (source_id, "active") or not _same_snapshot(before, source.stat()):
            raise ValueError("The active source changed while creating the Pass 1 plan")
        install_dsa_evidence(db)
        db.execute("""
            INSERT INTO project_operation(operation_id,project_id,operation_type,state_json)
            VALUES (?,?,?,'{}')
        """, (scan_id, project_id, _OPERATION))
        preserve(db, scan_id, "run", _PLAN, canonical_json_bytes(configuration))
    return scan_id


@read_snapshot
def load_native_pass1_scan(db, project_id, scan_id):
    """Read the original plan by stable identity, even while the movie is unavailable."""
    operation = db.execute("""
        SELECT status FROM project_operation
        WHERE operation_id=? AND project_id=? AND operation_type=?
    """, (scan_id, project_id, _OPERATION)).fetchone()
    if operation is None:
        raise ValueError("Native Pass 1 scan was not found in this project")
    config = _object(original(db, scan_id, "run", _PLAN))
    if (config["scan_id"], config["project_id"], config["schema_version"]) != (scan_id, project_id, 1):
        raise ValueError("Pass 1 scan differs from its sealed movie plan")
    plan, budget = restore_non_overlapping_pass1_window_plan(config["window_plan"])
    return operation["status"], config, plan, budget


@read_snapshot
def native_pass1_scans(db, project_id):
    scans = []
    for scan_id, state in db.execute("""
        SELECT operation_id,state_json FROM project_operation WHERE project_id=? AND operation_type=?
        ORDER BY created_at,operation_id
    """, (project_id, _OPERATION)):
        status, config, plan, budget = load_native_pass1_scan(db, project_id, scan_id)
        status, progress = worker_status(db, scan_id, status)
        scans.append({
            "scan_id": scan_id, "status": status, "progress": progress, "model": config["model"],
            "error": json.loads(state).get("error"),
            "fallback_model": config["fallback_model"], "decoder": config["decoder"],
            "occurrence_decoder": config.get("occurrence_decoder", config["decoder"]),
            "source_revision_id": config["source_revision_id"],
            "start_seconds": str(plan.schedule.time_range.start),
            "end_seconds": str(plan.schedule.time_range.end),
            "selection_rate": str(plan.schedule.rate), "image_budget": budget.to_dict(),
            "planned_windows": sum(bool(window.selection_indices) for window in plan.windows),
            "planned_frames": plan.schedule.selection_count,
        })
    return scans
