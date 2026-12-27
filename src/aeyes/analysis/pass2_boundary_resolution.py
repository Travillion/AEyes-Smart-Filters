from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum
from pathlib import Path

from aeyes.analysis.ffmpeg_scdet import ScdetDetection
from aeyes.analysis.ffmpeg_scdet_runner import ScdetRunnerError
from aeyes.analysis.pass2_models import BoundarySide, BoundaryTask
from aeyes.analysis.pass2_scdet import (
    ScdetBoundaryConfig,
    ScdetBoundaryEvidence,
    detect_scdet_boundary,
)


class BoundaryResolutionStatus(StrEnum):
    SHOT_ALIGNED = "shot_aligned"
    CONTENT_REFINED = "content_refined"
    DEFAULTED = "defaulted"


@dataclass(frozen=True)
class BoundaryResolution:
    """Outcome of one boundary attempt, retaining both detector and vision provenance."""

    task_id: str
    status: BoundaryResolutionStatus
    boundary_timestamp: Decimal | None
    scdet_attempted: bool
    scdet_evidence: ScdetBoundaryEvidence | None
    scdet_error: str | None
    vision_attempted: bool
    vision_error: str | None
    fallback_method: str | None = None

    @property
    def requires_conservative_fallback(self) -> bool:
        return self.status == BoundaryResolutionStatus.DEFAULTED


class VisionRefinementError(RuntimeError):
    """Expected operational failure during Pass 2 vision refinement."""


VisionRefiner = Callable[[BoundaryTask], Decimal | None]


def _validate_vision_timestamp(task: BoundaryTask, timestamp: Decimal) -> None:
    if not isinstance(timestamp, Decimal) or not timestamp.is_finite():
        raise ValueError("Vision refinement must return a finite Decimal timestamp.")
    is_original_cut_reference = (
        task.side == BoundarySide.START and timestamp == task.cut_reference_timestamp
    )
    is_original_keep_reference = (
        task.side == BoundarySide.END and timestamp == task.keep_reference_timestamp
    )
    if not task.envelope.contains(timestamp) and not (
        is_original_cut_reference or is_original_keep_reference
    ):
        raise ValueError("Vision refinement returned a timestamp outside the task envelope.")
    if (
        task.side == BoundarySide.START
        and timestamp > task.anchor_timestamp
        and not is_original_cut_reference
    ):
        raise ValueError("Vision refinement returned a start boundary after its CUT anchor.")
    if task.side == BoundarySide.END and timestamp < task.anchor_timestamp:
        raise ValueError("Vision refinement returned an end boundary before its CUT anchor.")


def _vision_request_attempted(vision_refiner: VisionRefiner) -> bool:
    attempts = getattr(vision_refiner, "model_requests_attempted", None)
    return True if attempts is None else attempts > 0


def _fallback_boundary(task: BoundaryTask) -> tuple[Decimal, str]:
    if task.keep_reference_timestamp is not None:
        return task.keep_reference_timestamp, "defaulted_to_keep"
    timestamp = task.envelope.start if task.side is BoundarySide.START else task.envelope.end
    return timestamp, "defaulted_to_range_limit"


def resolve_boundary(
    task: BoundaryTask,
    movie_path: str | Path,
    *,
    vision_refiner: VisionRefiner,
    scdet_config: ScdetBoundaryConfig | None = None,
    stream_index: int | None = None,
    allow_singleton_fallback: bool = False,
    shot_allowed: Callable[[ScdetDetection], bool] | None = None,
    logger: logging.Logger | None = None,
) -> BoundaryResolution:
    """Resolve a boundary using scdet first, then vision on absence OR detector failure.

    Operational scdet failures are explicitly warned about and retained in the
    result. They do not masquerade as a successful scan with no suitable cut.
    Vision refinement remains constrained to the task envelope. If it cannot
    establish a boundary, this resolver returns the exact Block Builder KEEP
    timestamp or the existing scene-range limit as the fallback.
    """
    log = logger or logging.getLogger(__name__)
    evidence: ScdetBoundaryEvidence | None = None
    scdet_error: str | None = None
    scdet_attempted = not allow_singleton_fallback or task.envelope.end > task.envelope.start

    try:
        if scdet_attempted:
            evidence = detect_scdet_boundary(
                task,
                movie_path,
                stream_index=stream_index,
                config=scdet_config,
                **({"candidate_allowed": shot_allowed} if shot_allowed is not None else {}),
            )
    except (ScdetRunnerError, OSError, TimeoutError) as exc:
        scdet_error = f"{type(exc).__name__}: {exc}"
        log.warning(
            "Pass 2 scene detection failed; attempting vision refinement. "
            "block=%s boundary=%s reason=%s",
            task.block_id,
            task.side.value.upper(),
            scdet_error,
        )

    if evidence is not None and evidence.selected_detection is not None:
        return BoundaryResolution(
            task_id=task.task_id,
            status=BoundaryResolutionStatus.SHOT_ALIGNED,
            boundary_timestamp=evidence.selected_detection.timestamp,
            scdet_attempted=scdet_attempted,
            scdet_evidence=evidence,
            scdet_error=None,
            vision_attempted=False,
            vision_error=None,
        )

    try:
        vision_timestamp = vision_refiner(task)
        if vision_timestamp is None:
            fallback_timestamp, fallback_method = _fallback_boundary(task)
            return BoundaryResolution(
                task_id=task.task_id,
                status=BoundaryResolutionStatus.DEFAULTED,
                boundary_timestamp=fallback_timestamp,
                scdet_attempted=scdet_attempted,
                scdet_evidence=evidence,
                scdet_error=scdet_error,
                vision_attempted=_vision_request_attempted(vision_refiner),
                vision_error=None,
                fallback_method=fallback_method,
            )
        _validate_vision_timestamp(task, vision_timestamp)
    except (VisionRefinementError, ValueError) as exc:
        vision_error = f"{type(exc).__name__}: {exc}"
        fallback_timestamp, fallback_method = _fallback_boundary(task)
        log.warning(
            "Pass 2 vision refinement failed; conservative fallback required. "
            "block=%s boundary=%s reason=%s",
            task.block_id,
            task.side.value.upper(),
            vision_error,
        )
        return BoundaryResolution(
            task_id=task.task_id,
            status=BoundaryResolutionStatus.DEFAULTED,
            boundary_timestamp=fallback_timestamp,
            scdet_attempted=scdet_attempted,
            scdet_evidence=evidence,
            scdet_error=scdet_error,
            vision_attempted=_vision_request_attempted(vision_refiner),
            vision_error=vision_error,
            fallback_method=fallback_method,
        )

    return BoundaryResolution(
        task_id=task.task_id,
        status=BoundaryResolutionStatus.CONTENT_REFINED,
        boundary_timestamp=vision_timestamp,
        scdet_attempted=scdet_attempted,
        scdet_evidence=evidence,
        scdet_error=scdet_error,
        vision_attempted=True,
        vision_error=None,
    )
