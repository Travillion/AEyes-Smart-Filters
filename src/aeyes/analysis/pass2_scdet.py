from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

from aeyes.analysis.ffmpeg_scdet import ScdetCluster, ScdetDetection
from aeyes.analysis.ffmpeg_scdet_runner import ScdetRunResult, run_scdet
from aeyes.analysis.pass2_models import BoundarySide, BoundaryTask
from aeyes.project.progress import timed_phase


@dataclass(frozen=True)
class ScdetBoundaryConfig:
    """Production defaults for deterministic Pass 2 hard-cut detection."""

    threshold: Decimal = Decimal(2)
    max_frame_gap: int = 2
    timeout_seconds: float | None = 300.0

    def __post_init__(self) -> None:
        if not self.threshold.is_finite() or self.threshold < 0:
            raise ValueError("scdet threshold must be finite and non-negative.")
        if (
            isinstance(self.max_frame_gap, bool)
            or not isinstance(self.max_frame_gap, int)
            or self.max_frame_gap < 0
        ):
            raise ValueError("Maximum duplicate frame gap must be a non-negative integer.")
        if self.timeout_seconds is not None and self.timeout_seconds <= 0:
            raise ValueError("scdet timeout must be positive when provided.")


@dataclass(frozen=True)
class ScdetBoundaryEvidence:
    """Raw and consolidated scdet evidence plus the selected boundary, if any."""

    task_id: str
    side: BoundarySide
    threshold: Decimal
    max_frame_gap: int
    run: ScdetRunResult
    selected_cluster: ScdetCluster | None

    @property
    def selected_detection(self) -> ScdetDetection | None:
        return self.selected_cluster.representative if self.selected_cluster else None


def select_boundary_cluster(
    task: BoundaryTask,
    clusters: tuple[ScdetCluster, ...],
    *,
    candidate_allowed: Callable[[ScdetDetection], bool] | None = None,
) -> ScdetCluster | None:
    """Choose the nearest in-envelope hard cut on the outward search side.

    The start task searches backward from its first CUT anchor, so its boundary
    is the latest suitable transition at or before that anchor. The end task
    searches forward from its last CUT anchor, so its boundary is the earliest
    suitable transition at or after that anchor. KEEP barriers are enforced by
    the task envelope and checked again here.
    """
    candidates = [
        cluster
        for cluster in clusters
        if task.envelope.contains(cluster.representative.timestamp)
        and (candidate_allowed is None or candidate_allowed(cluster.representative))
        and (
            cluster.representative.timestamp <= task.anchor_timestamp
            if task.side == BoundarySide.START
            else cluster.representative.timestamp >= task.anchor_timestamp
        )
    ]
    if not candidates:
        return None
    if task.side == BoundarySide.START:
        return max(candidates, key=lambda item: item.representative.timestamp)
    return min(candidates, key=lambda item: item.representative.timestamp)


def detect_scdet_boundary(
    task: BoundaryTask,
    movie_path: str | Path,
    *,
    stream_index: int | None = None,
    config: ScdetBoundaryConfig | None = None,
    candidate_allowed: Callable[[ScdetDetection], bool] | None = None,
) -> ScdetBoundaryEvidence:
    """Run scdet only inside one task's permitted envelope.

    A selected hard cut resolves the boundary directly. A None selection means
    the caller should proceed to the existing vision-refinement path; it does
    not mean that the CUT/KEEP decision itself changes.
    """
    settings = config or ScdetBoundaryConfig()
    duration = task.envelope.end - task.envelope.start
    if duration <= 0:
        raise ValueError("A boundary task must have a positive scdet search duration.")

    with timed_phase("Pass 2 shot search", decoder="software"):
        run = run_scdet(
            movie_path,
            start=task.envelope.start,
            duration=duration,
            threshold=settings.threshold,
            max_frame_gap=settings.max_frame_gap,
            stream_index=stream_index,
            timeout=settings.timeout_seconds,
        )
    selected = select_boundary_cluster(task, run.clusters, candidate_allowed=candidate_allowed)
    return ScdetBoundaryEvidence(
        task_id=task.task_id,
        side=task.side,
        threshold=settings.threshold,
        max_frame_gap=settings.max_frame_gap,
        run=run,
        selected_cluster=selected,
    )
