from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from collections.abc import Callable, Mapping
from contextlib import closing
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from aeyes.analysis.ollama import LocalOllamaAnalyzer
from aeyes.analysis.pass2_boundary_resolution import (
    BoundaryResolution,
    BoundaryResolutionStatus,
    resolve_boundary,
)
from aeyes.analysis.pass2_cut_preview import write_cut_preview
from aeyes.analysis.pass2_frame_provider import BoundaryFrameError, BoundaryFrameProvider
from aeyes.analysis.pass2_handoff import Pass2Input, load_pass2_input
from aeyes.analysis.pass2_kodi_edl import write_kodi_edl
from aeyes.analysis.pass2_models import (
    PASS2_ALGORITHM_VERSION,
    PASS2_SCHEMA_VERSION,
    BoundaryTask,
    Pass2BlockPlan,
    Pass2Error,
)
from aeyes.analysis.pass2_planner import plan_pass2_boundaries
from aeyes.analysis.pass2_scdet import ScdetBoundaryConfig
from aeyes.analysis.pass2_vision import (
    BoundaryVisionConfig,
    CandidateEvaluation,
    IterativeBoundaryVisionRefiner,
)

PASS2_RUN_SCHEMA_VERSION = "pass2-run-1.0.0"


@dataclass(frozen=True)
class Pass2RunConfig:
    """Runtime settings and durable identity for one Pass 2 run."""

    run_id: str | None = None
    decoder: str = "d3d11va"
    scdet: ScdetBoundaryConfig = field(default_factory=ScdetBoundaryConfig)
    vision: BoundaryVisionConfig = field(default_factory=BoundaryVisionConfig)
    resume: bool = False
    cut_preview_padding_seconds: Decimal = Decimal(5)

    def __post_init__(self) -> None:
        if self.run_id is not None and not re.fullmatch(
            r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", self.run_id
        ):
            raise ValueError(
                "Pass 2 run_id may contain only letters, numbers, dot, underscore, and hyphen."
            )
        if self.decoder not in {"d3d11va", "software"}:
            raise ValueError("Pass 2 decoder must be 'd3d11va' or 'software'.")
        try:
            padding = Decimal(str(self.cut_preview_padding_seconds))
        except (InvalidOperation, TypeError, ValueError):
            raise ValueError("Cut preview padding must be a non-negative decimal value.") from None
        if not padding.is_finite() or padding < 0:
            raise ValueError("Cut preview padding must be a non-negative decimal value.")
        object.__setattr__(self, "cut_preview_padding_seconds", padding)
        if self.resume and not self.run_id:
            raise ValueError("A stable run_id is required when resuming Pass 2.")


@dataclass(frozen=True)
class Pass2RunResult:
    run_id: str
    output_directory: Path
    status: str
    completed_blocks: int
    failed_blocks: int
    total_blocks: int


ProgressCallback = Callable[[int, int, str, str], None]


def _decimal(value: Decimal | None) -> str | None:
    return None if value is None else format(value, "f")


def _atomic_json(path: Path, payload: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{path.stem}.", suffix=".tmp", dir=path.parent
    )
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as stream:
            json.dump(payload, stream, indent=2, ensure_ascii=False, allow_nan=False)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary_name, path)
    finally:
        if os.path.exists(temporary_name):
            os.unlink(temporary_name)


def _read_json(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise Pass2Error(f"Unable to read Pass 2 artifact {path}: {exc}") from exc
    if not isinstance(value, Mapping):
        raise Pass2Error(f"Pass 2 artifact must contain a JSON object: {path}")
    return dict(value)


def _frame_position_payload(position: Any) -> dict[str, Any]:
    return {
        "requested_timestamp": _decimal(position.requested_timestamp),
        "timestamp": _decimal(position.timestamp),
        "pts": position.pts,
        "time_base_numerator": position.time_base_numerator,
        "time_base_denominator": position.time_base_denominator,
    }


def _candidate_payload(item: CandidateEvaluation) -> dict[str, Any]:
    return {
        "requested_timestamp": _decimal(item.requested_timestamp),
        "timestamp": _decimal(item.timestamp),
        "pts": item.pts,
        "time_base_numerator": item.time_base_numerator,
        "time_base_denominator": item.time_base_denominator,
        "classification": item.classification.value,
    }


def _scdet_payload(evidence: Any) -> dict[str, Any] | None:
    if evidence is None:
        return None
    run = evidence.run
    return {
        "threshold": _decimal(evidence.threshold),
        "max_frame_gap": evidence.max_frame_gap,
        "requested_start": _decimal(run.requested_start),
        "requested_duration": _decimal(run.requested_duration),
        "stream": {
            "index": run.timing.stream_index,
            "time_base_numerator": run.timing.time_base.numerator,
            "time_base_denominator": run.timing.time_base.denominator,
            "frame_rate_numerator": (
                run.timing.frame_rate.numerator if run.timing.frame_rate is not None else None
            ),
            "frame_rate_denominator": (
                run.timing.frame_rate.denominator if run.timing.frame_rate is not None else None
            ),
            "timeline_origin": _decimal(run.timing.timeline_origin),
        },
        "command": list(run.command),
        "raw_detections": [
            {
                "frame_number_local": item.frame_number,
                "timestamp": _decimal(item.timestamp),
                "pts": item.pts,
                "time_base_numerator": item.time_base.numerator,
                "time_base_denominator": item.time_base.denominator,
                "score": item.score,
                "scdet_time": _decimal(item.scdet_time),
            }
            for item in run.detections
        ],
        "clusters": [
            {
                "representative_timestamp": _decimal(cluster.representative.timestamp),
                "representative_pts": cluster.representative.pts,
                "representative_frame_number_local": cluster.representative.frame_number,
                "detections": [
                    {
                        "frame_number_local": item.frame_number,
                        "timestamp": _decimal(item.timestamp),
                        "pts": item.pts,
                        "score": item.score,
                        "scdet_time": _decimal(item.scdet_time),
                    }
                    for item in cluster.detections
                ],
            }
            for cluster in run.clusters
        ],
        "selected_cluster_index": (
            next(
                (
                    index
                    for index, cluster in enumerate(run.clusters)
                    if cluster == evidence.selected_cluster
                ),
                None,
            )
            if evidence.selected_cluster is not None
            else None
        ),
        "ffmpeg_stderr_tail": run.ffmpeg_stderr[-12000:],
    }


class _LazyVisionRefiner:
    """Construct the model-backed refiner only if scdet leaves this boundary unresolved."""

    def __init__(
        self,
        task: BoundaryTask,
        session: Any,
        provider: BoundaryFrameProvider,
        config: BoundaryVisionConfig,
        analyzer: LocalOllamaAnalyzer | None,
        *,
        retain_model_evidence: bool = False,
        scene_definition=None,
        reference_image_loader=None,
    ) -> None:
        self.task = task
        self.session = session
        self.provider = provider
        self.config = config
        self.analyzer = analyzer
        self.retain_model_evidence = retain_model_evidence
        self.scene_definition = scene_definition
        self.reference_image_loader = reference_image_loader
        self.refiner: IterativeBoundaryVisionRefiner | None = None

    @property
    def model_requests_attempted(self) -> int:
        return self.refiner.model_requests_attempted if self.refiner is not None else 0

    def __call__(self, task: BoundaryTask) -> Decimal | None:
        if self.refiner is None:
            self.refiner = IterativeBoundaryVisionRefiner(
                self.task,
                self.session,
                self.provider,
                config=self.config,
                analyzer=self.analyzer,
                retain_model_evidence=self.retain_model_evidence,
                **({"scene_definition": self.scene_definition, "reference_image_loader": self.reference_image_loader}
                   if self.scene_definition is not None else {}),
            )
        return self.refiner(task)


def _resolution_payload(
    task: BoundaryTask,
    resolution: BoundaryResolution,
    lazy_refiner: _LazyVisionRefiner,
) -> dict[str, Any]:
    refiner = lazy_refiner.refiner
    bracket = refiner.resolved_bracket if refiner is not None else None
    payload = {
        "task_id": task.task_id,
        "side": task.side.value,
        "status": resolution.status.value,
        "method": (
            "shot_aligned"
            if resolution.status is BoundaryResolutionStatus.SHOT_ALIGNED
            else "content_refined"
            if resolution.status is BoundaryResolutionStatus.CONTENT_REFINED
            else resolution.fallback_method
        ),
        "boundary_timestamp": _decimal(resolution.boundary_timestamp),
        "search_envelope": {
            "start": _decimal(task.envelope.start),
            "end": _decimal(task.envelope.end),
            "include_start": task.envelope.include_start,
            "include_end": task.envelope.include_end,
        },
        "keep_reference": {
            "frame_key": task.keep_reference_frame_key,
            "timestamp": _decimal(task.keep_reference_timestamp),
        },
        "cut_reference": {
            "frame_key": task.cut_reference_frame_key,
            "timestamp": _decimal(task.cut_reference_timestamp),
        },
        "scdet_attempted": resolution.scdet_attempted,
        "scdet_error": resolution.scdet_error,
        "scdet_evidence": _scdet_payload(resolution.scdet_evidence),
        "vision_attempted": resolution.vision_attempted,
        "vision_error": resolution.vision_error,
        "vision": {
            "model": refiner.config.model if refiner is not None else None,
            "model_requests_attempted": (
                refiner.model_requests_attempted if refiner is not None else 0
            ),
            "termination_reason": (refiner.termination_reason if refiner is not None else None),
            "candidate_evaluations": (
                [_candidate_payload(item) for item in refiner.evaluations]
                if refiner is not None
                else []
            ),
            "resolved_bracket": (
                {
                    "side": bracket.side.value,
                    "keep": _frame_position_payload(bracket.keep),
                    "cut": _frame_position_payload(bracket.cut),
                }
                if bracket is not None
                else None
            ),
        },
    }

    if lazy_refiner.retain_model_evidence:
        payload["vision"]["attempts"] = refiner.model_evidence if refiner else []
    return payload


def _block_payload(
    pass2_input: Any,
    plan: Pass2BlockPlan,
    start: BoundaryResolution,
    end: BoundaryResolution,
    start_vision: _LazyVisionRefiner,
    end_vision: _LazyVisionRefiner,
) -> dict[str, Any]:
    if start.boundary_timestamp is None or end.boundary_timestamp is None:
        raise Pass2Error(f"Block {plan.block_id} has an unresolved boundary timestamp.")
    if start.boundary_timestamp >= end.boundary_timestamp:
        raise Pass2Error(
            f"Block {plan.block_id} resolved to an empty or inverted half-open cut interval."
        )
    return {
        "schema_version": PASS2_SCHEMA_VERSION,
        "block_id": plan.block_id,
        "input": {
            "archive_id": pass2_input.draft.archive_id,
            "source_run_id": pass2_input.draft.source_run_id,
            "scene_id": pass2_input.draft.scene_id,
            "revision": pass2_input.revision,
            "revision_sha256": pass2_input.revision_sha256,
            "decision_fingerprint": pass2_input.draft.decision_fingerprint,
            "movie": {
                "source_path": pass2_input.movie.source_path,
                "file_size_bytes": pass2_input.movie.file_size_bytes,
                "modified_time_ns": pass2_input.movie.modified_time_ns,
                "fingerprint": pass2_input.movie.fingerprint,
            },
        },
        "source_cut": {
            "frame_keys": list(plan.frame_keys),
            "start": _decimal(plan.source_start),
            "end": _decimal(plan.source_end),
        },
        "final_cut_interval": {
            "start_seconds": _decimal(start.boundary_timestamp),
            "end_seconds_exclusive": _decimal(end.boundary_timestamp),
        },
        "boundaries": {
            "start": _resolution_payload(plan.start_task, start, start_vision),
            "end": _resolution_payload(plan.end_task, end, end_vision),
        },
    }


def _input_identity(pass2_input: Any) -> dict[str, Any]:
    return {
        "archive_id": pass2_input.draft.archive_id,
        "source_run_id": pass2_input.draft.source_run_id,
        "scene_id": pass2_input.draft.scene_id,
        "revision": pass2_input.revision,
        "revision_sha256": pass2_input.revision_sha256,
        "decision_fingerprint": pass2_input.draft.decision_fingerprint,
        "movie_fingerprint": pass2_input.movie.fingerprint,
    }


def _configuration_payload(config: Pass2RunConfig) -> dict[str, Any]:
    return {
        "decoder": config.decoder,
        "scdet_threshold": _decimal(config.scdet.threshold),
        "scdet_max_frame_gap": config.scdet.max_frame_gap,
        "scdet_timeout_seconds": config.scdet.timeout_seconds,
        "vision_base_url": config.vision.base_url,
        "vision_model": config.vision.model,
        "vision_timeout_seconds": config.vision.timeout_seconds,
        "vision_image_max_side": config.vision.image_max_side,
        "vision_jpeg_quality": config.vision.jpeg_quality,
        "cut_preview": {
            "container": "mp4",
            "mode": "edited_keep_segments_h264_aac_stereo",
            "padding_seconds": _decimal(config.cut_preview_padding_seconds),
            "video_color_normalization": "aeyes_frame_extraction",
            "audio": "primary_track_aac_stereo",
        },
    }


def _safe_block_filename(block_id: str) -> str:
    safe = re.sub(r"[^A-Za-z0-9._-]+", "-", block_id).strip("-.")
    if not safe:
        raise Pass2Error("Block ID cannot be converted to a safe artifact filename.")
    return f"{safe}.json"


def _validate_block_artifact(
    payload: Mapping[str, Any],
    pass2_input: Any,
    plan: Pass2BlockPlan,
) -> None:
    expected_input = {
        "archive_id": pass2_input.draft.archive_id,
        "source_run_id": pass2_input.draft.source_run_id,
        "scene_id": pass2_input.draft.scene_id,
        "revision": pass2_input.revision,
        "revision_sha256": pass2_input.revision_sha256,
        "decision_fingerprint": pass2_input.draft.decision_fingerprint,
        "movie": {
            "source_path": pass2_input.movie.source_path,
            "file_size_bytes": pass2_input.movie.file_size_bytes,
            "modified_time_ns": pass2_input.movie.modified_time_ns,
            "fingerprint": pass2_input.movie.fingerprint,
        },
    }
    if (
        payload.get("schema_version") != PASS2_SCHEMA_VERSION
        or payload.get("block_id") != plan.block_id
        or payload.get("input") != expected_input
    ):
        raise Pass2Error(f"Pass 2 block artifact identity is incompatible: {plan.block_id}")
    source_cut = payload.get("source_cut")
    if not isinstance(source_cut, Mapping) or source_cut.get("frame_keys") != list(plan.frame_keys):
        raise Pass2Error(f"Pass 2 block artifact CUT frames do not match: {plan.block_id}")
    interval = payload.get("final_cut_interval")
    if not isinstance(interval, Mapping):
        raise Pass2Error(f"Pass 2 block artifact is missing its final interval: {plan.block_id}")
    try:
        start = Decimal(str(interval.get("start_seconds")))
        end = Decimal(str(interval.get("end_seconds_exclusive")))
    except (ArithmeticError, TypeError, ValueError):
        raise Pass2Error(
            f"Pass 2 block artifact has an invalid interval: {plan.block_id}"
        ) from None
    if not start.is_finite() or not end.is_finite() or start >= end:
        raise Pass2Error(f"Pass 2 block artifact interval is invalid: {plan.block_id}")
    boundaries = payload.get("boundaries")
    if not isinstance(boundaries, Mapping):
        raise Pass2Error(f"Pass 2 block artifact is missing boundary evidence: {plan.block_id}")
    for side, timestamp in (("start", start), ("end", end)):
        boundary = boundaries.get(side)
        if not isinstance(boundary, Mapping):
            raise Pass2Error(f"Pass 2 block artifact is missing its {side} boundary.")
        try:
            recorded = Decimal(str(boundary.get("boundary_timestamp")))
        except (ArithmeticError, TypeError, ValueError):
            raise Pass2Error(f"Pass 2 block artifact has an invalid {side} boundary.") from None
        if not recorded.is_finite() or recorded != timestamp:
            raise Pass2Error(f"Pass 2 block artifact {side} timestamp is inconsistent.")
        if boundary.get("method") not in {
            "shot_aligned",
            "content_refined",
            "defaulted_to_keep",
            "defaulted_to_range_limit",
        }:
            raise Pass2Error(f"Pass 2 block artifact has an invalid {side} method.")


def resolve_pass2_block(
    inputs: Pass2Input,
    block: Pass2BlockPlan,
    provider: BoundaryFrameProvider,
    settings: Pass2RunConfig,
    analyzer: LocalOllamaAnalyzer | None,
    *,
    retain_model_evidence=False,
    scene_definition=None,
    reference_image_loader=None,
    stream_index=None,
    shot_allowed=None,
):
    """Run the shared detector and vision boundary engine for one CUT block."""
    from aeyes.project.progress import check_cancelled

    def resolve(task):
        check_cancelled()
        vision = _LazyVisionRefiner(
            task, inputs.session, provider, settings.vision, analyzer,
            retain_model_evidence=retain_model_evidence,
            scene_definition=scene_definition, reference_image_loader=reference_image_loader,
        )
        boundary = resolve_boundary(
            task, inputs.movie.source_path, vision_refiner=vision, scdet_config=settings.scdet,
            **({"stream_index": stream_index, "allow_singleton_fallback": True}
               if stream_index is not None else {}),
            **({"shot_allowed": lambda shot: shot_allowed(task, shot)} if shot_allowed else {}),
        )
        return boundary, vision

    start, start_vision = resolve(block.start_task)
    end, end_vision = resolve(block.end_task)
    return _block_payload(inputs, block, start, end, start_vision, end_vision)


def run_pass2(
    archive_directory: str | Path,
    revision: int,
    config: Pass2RunConfig | None = None,
    *,
    progress_callback: ProgressCallback | None = None,
    analyzer: LocalOllamaAnalyzer | None = None,
    source_manifest_path: str | Path | None = None,
    project_database: str | Path | None = None,
    editorial_revision_id: str | None = None,
) -> Pass2RunResult:
    """Run durable Pass 2 boundary resolution for every immutable Block Builder CUT block.

    Each start/end task runs scdet first. The local vision refiner is constructed
    and invoked only when no eligible hard cut is selected (or scdet fails).
    Completed block artifacts are immutable and written before the run manifest
    marks a block complete.
    """
    settings = config or Pass2RunConfig()
    run_id = settings.run_id or datetime.now(UTC).strftime("pass2-%Y%m%dT%H%M%S.%fZ")
    if (project_database is None) != (editorial_revision_id is None):
        raise Pass2Error("Pass 2 qualification requires both database and editorial revision ID.")
    qualification = None
    qualified_source = None
    if project_database is None:
        pass2_input = load_pass2_input(
            archive_directory, revision, manifest_path=source_manifest_path,
        )
    else:
        if settings.decoder != "software":
            raise Pass2Error("Pass 2 database qualification currently requires software decoding.")
        from aeyes.project.pass2_workflow import load_qualified_pass2_input, open_pass2_readonly
        from aeyes.project.source import _same_snapshot

        with closing(open_pass2_readonly(project_database)) as db:
            pass2_input, qualification, qualified_source = load_qualified_pass2_input(
                db, editorial_revision_id, archive_directory, revision,
                manifest_path=source_manifest_path,
            )
    plan = plan_pass2_boundaries(pass2_input)
    output_directory = (pass2_input.archive_directory / "review" / "pass2" / run_id).resolve()
    output_directory.mkdir(parents=True, exist_ok=True)
    manifest_path = output_directory / "pass2-manifest.json"
    input_identity = _input_identity(pass2_input)
    configuration = _configuration_payload(settings)

    if settings.resume:
        manifest = _read_json(manifest_path)
        if (
            manifest.get("schema_version") != PASS2_RUN_SCHEMA_VERSION
            or manifest.get("run_id") != run_id
            or manifest.get("input") != input_identity
            or manifest.get("configuration") != configuration
            or manifest.get("database_editorial") != qualification
        ):
            raise Pass2Error("Cannot resume: Pass 2 input identity or configuration changed.")
        block_records = manifest.get("blocks")
        expected_ids = {block.block_id for block in plan.blocks}
        if (
            not isinstance(block_records, dict)
            or set(block_records) != expected_ids
            or any(not isinstance(record, dict) for record in block_records.values())
        ):
            raise Pass2Error("Cannot resume: Pass 2 manifest block records do not match the plan.")
    else:
        if manifest_path.exists():
            raise Pass2Error(
                f"Pass 2 run already exists: {output_directory}. Use resume=True to continue."
            )
        block_records = {
            block.block_id: {
                "status": "pending",
                "artifact": f"blocks/{_safe_block_filename(block.block_id)}",
            }
            for block in plan.blocks
        }
        manifest = {
            "schema_version": PASS2_RUN_SCHEMA_VERSION,
            "algorithm_version": PASS2_ALGORITHM_VERSION,
            "run_id": run_id,
            "created_at": datetime.now(UTC).isoformat(),
            "status": "running",
            "input": input_identity,
            "configuration": configuration,
            "expected_blocks": len(plan.blocks),
            "expected_boundary_tasks": plan.boundary_task_count,
            "blocks": block_records,
        }
        if qualification is not None:
            manifest["database_editorial"] = qualification
        _atomic_json(manifest_path, manifest)

    provider = BoundaryFrameProvider(pass2_input.movie, decoder=settings.decoder)
    completed = sum(record.get("status") == "completed" for record in block_records.values())
    failed = 0

    for block in plan.blocks:
        record = block_records.get(block.block_id)
        if not isinstance(record, dict):
            raise Pass2Error(f"Pass 2 manifest is missing block {block.block_id}.")
        artifact_name = record.get("artifact", f"blocks/{_safe_block_filename(block.block_id)}")
        if not isinstance(artifact_name, str):
            raise Pass2Error(f"Pass 2 manifest has an invalid artifact path for {block.block_id}.")
        artifact_path = (output_directory / artifact_name).resolve()
        try:
            artifact_path.relative_to(output_directory)
        except ValueError:
            raise Pass2Error("Pass 2 manifest artifact path escapes the run directory.") from None
        if record.get("status") == "completed":
            if not artifact_path.is_file():
                raise Pass2Error(f"Completed Pass 2 block artifact is missing: {artifact_path}")
            completed_artifact = _read_json(artifact_path)
            _validate_block_artifact(completed_artifact, pass2_input, block)
            if qualification is not None and (
                completed_artifact.get("database_editorial") != qualification
                or completed_artifact.get("qualification_run_id") != run_id
                or record.get("sha256") != hashlib.sha256(artifact_path.read_bytes()).hexdigest()
            ):
                raise Pass2Error("Completed qualification block evidence changed.")
            continue
        if artifact_path.is_file():
            recovered = _read_json(artifact_path)
            _validate_block_artifact(recovered, pass2_input, block)
            if qualification is not None and (
                recovered.get("database_editorial") != qualification
                or recovered.get("qualification_run_id") != run_id
            ):
                raise Pass2Error("Orphan block evidence belongs to a different qualification run.")
            record.update(
                {
                    "status": "completed",
                    "completed_at": datetime.now(UTC).isoformat(),
                    "artifact": artifact_path.relative_to(output_directory).as_posix(),
                    "final_cut_interval": recovered.get("final_cut_interval"),
                    "recovered_orphan_artifact": True,
                }
            )
            if qualification is not None:
                record["sha256"] = hashlib.sha256(artifact_path.read_bytes()).hexdigest()
            completed += 1
            manifest["blocks"] = block_records
            _atomic_json(manifest_path, manifest)
            if progress_callback is not None:
                progress_callback(completed, len(plan.blocks), block.block_id, "recovered")
            continue

        try:
            payload = resolve_pass2_block(
                pass2_input, block, provider, settings, analyzer,
                retain_model_evidence=qualification is not None,
            )
            if qualification is not None:
                if not _same_snapshot(qualified_source, Path(pass2_input.movie.source_path).stat()):
                    raise Pass2Error("Source changed during Pass 2 boundary resolution.")
                payload["database_editorial"] = qualification
                payload["qualification_run_id"] = run_id
            if artifact_path.exists():
                existing = _read_json(artifact_path)
                if existing != payload:
                    raise Pass2Error(
                        f"Refusing to overwrite immutable Pass 2 block artifact: {artifact_path}"
                    )
            else:
                _atomic_json(artifact_path, payload)
            record.update(
                {
                    "status": "completed",
                    "completed_at": datetime.now(UTC).isoformat(),
                    "artifact": artifact_path.relative_to(output_directory).as_posix(),
                    "final_cut_interval": payload["final_cut_interval"],
                }
            )
            if qualification is not None:
                record["sha256"] = hashlib.sha256(artifact_path.read_bytes()).hexdigest()
            completed += 1
            if progress_callback is not None:
                progress_callback(completed, len(plan.blocks), block.block_id, "completed")
        except (Pass2Error, BoundaryFrameError, OSError) as exc:
            record.update(
                {
                    "status": "failed",
                    "failed_at": datetime.now(UTC).isoformat(),
                    "error": f"{type(exc).__name__}: {exc}",
                }
            )
            failed += 1
            if progress_callback is not None:
                progress_callback(completed + failed, len(plan.blocks), block.block_id, "failed")
        manifest["blocks"] = block_records
        manifest["status"] = "running"
        _atomic_json(manifest_path, manifest)

    # Build one edited preview from the finalized half-open CUT intervals.
    try:
        if failed:
            raise Pass2Error("Cut preview requires every CUT block to have finalized boundaries.")
        intervals = []
        for block in plan.blocks:
            record = block_records[block.block_id]
            artifact_path = (output_directory / record["artifact"]).resolve()
            artifact_path.relative_to(output_directory)
            artifact = _read_json(artifact_path)
            interval = artifact["final_cut_interval"]
            intervals.append((interval["start_seconds"], interval["end_seconds_exclusive"]))
        preview = write_cut_preview(
            pass2_input.movie.source_path,
            intervals,
            output_directory / "cut-preview.mp4",
            padding_seconds=settings.cut_preview_padding_seconds,
        )
        preview_payload = {
            "status": "completed",
            "path": preview.path.relative_to(output_directory).as_posix(),
            "preview_start_seconds": _decimal(preview.preview_start),
            "preview_end_seconds": _decimal(preview.preview_end),
            "duration_seconds": _decimal(preview.duration_seconds),
            "padding_seconds": _decimal(preview.padding_seconds),
            "cut_intervals": [
                {"start_seconds": _decimal(start), "end_seconds_exclusive": _decimal(end)}
                for start, end in preview.cut_intervals
            ],
            "keep_intervals": [
                {"start_seconds": _decimal(start), "end_seconds_exclusive": _decimal(end)}
                for start, end in preview.keep_intervals
            ],
            "container": "mp4",
            "video_mode": "edited_keep_segments_h264_aac_stereo",
            "scope": "first_cut_start_to_last_cut_end_with_padding",
            "audio": "primary_track_aac_stereo" if preview.has_audio else "none",
        }
    except (Pass2Error, OSError, KeyError, TypeError, ValueError) as exc:
        preview_payload = {
            "status": "failed",
            "error": f"{type(exc).__name__}: {exc}",
            "scope": "first_cut_start_to_last_cut_end_with_padding",
        }
    # Export the finalized CUT intervals as a minimal Kodi EDL beside the movie.
    # Existing unrelated EDL files are never overwritten automatically.
    try:
        if failed:
            raise Pass2Error(
                "Kodi EDL export requires every CUT block to have finalized boundaries."
            )
        edl_intervals = []
        for block in plan.blocks:
            record = block_records[block.block_id]
            artifact_path = (output_directory / record["artifact"]).resolve()
            artifact_path.relative_to(output_directory)
            artifact = _read_json(artifact_path)
            interval = artifact["final_cut_interval"]
            edl_intervals.append((interval["start_seconds"], interval["end_seconds_exclusive"]))
        edl_path = write_kodi_edl(pass2_input.movie.source_path, edl_intervals)
        edl_payload = {
            "status": "completed",
            "path": str(edl_path),
            "format": "HH:MM:SS.sss",
            "action": 0,
            "interval_count": len(edl_intervals),
            "contents": "timestamps_and_action_only",
            "timeline": "original_movie",
            "interval_semantics": "half_open_end_emitted_at_exclusive_boundary",
        }
    except (Pass2Error, OSError, KeyError, TypeError, ValueError) as exc:
        edl_payload = {
            "status": "failed",
            "error": f"{type(exc).__name__}: {exc}",
            "format": "HH:MM:SS.sss",
            "action": 0,
        }
    manifest["kodi_edl"] = edl_payload
    manifest["cut_preview"] = preview_payload
    if progress_callback is not None:
        progress_callback(completed + failed, len(plan.blocks), "cut-preview", "cut_preview")
    _atomic_json(manifest_path, manifest)

    failed = sum(record.get("status") == "failed" for record in block_records.values())
    status = "completed" if failed == 0 else "completed_with_failures"
    manifest["status"] = status
    if qualified_source is not None and not _same_snapshot(
        qualified_source, Path(pass2_input.movie.source_path).stat()
    ):
        raise Pass2Error("Source changed during Pass 2 qualification.")
    manifest["finished_at"] = datetime.now(UTC).isoformat()
    manifest["completed_blocks"] = completed
    manifest["failed_blocks"] = failed
    _atomic_json(manifest_path, manifest)

    summary = {
        "schema_version": PASS2_RUN_SCHEMA_VERSION,
        "run_id": run_id,
        "status": status,
        "input": input_identity,
        "configuration": configuration,
        "total_blocks": len(plan.blocks),
        "completed_blocks": completed,
        "failed_blocks": failed,
        "cut_preview": preview_payload,
        "kodi_edl": edl_payload,
        "block_artifacts": [
            record["artifact"]
            for record in block_records.values()
            if record.get("status") == "completed"
        ],
        "finished_at": manifest["finished_at"],
    }
    _atomic_json(output_directory / "run-summary.json", summary)
    return Pass2RunResult(
        run_id=run_id,
        output_directory=output_directory,
        status=status,
        completed_blocks=completed,
        failed_blocks=failed,
        total_blocks=len(plan.blocks),
    )
