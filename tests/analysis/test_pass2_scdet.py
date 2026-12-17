from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from fractions import Fraction
from pathlib import Path
from unittest.mock import patch

import pytest

from aeyes.analysis.ffmpeg_scdet import ScdetCluster, ScdetDetection
from aeyes.analysis.ffmpeg_scdet_runner import ScdetRunResult, ScdetStreamTiming
from aeyes.analysis.pass2_models import BoundarySide, BoundaryTask, SearchEnvelope
from aeyes.analysis.pass2_scdet import (
    ScdetBoundaryConfig,
    detect_scdet_boundary,
    select_boundary_cluster,
)


def _detection(frame: int, timestamp: str) -> ScdetDetection:
    return ScdetDetection(
        frame_number=frame,
        timestamp=Decimal(timestamp),
        pts=frame,
        time_base=Fraction(1, 24),
        score=2.5,
        scdet_time=Decimal(timestamp),
    )


def _cluster(frame: int, timestamp: str) -> ScdetCluster:
    detection = _detection(frame, timestamp)
    return ScdetCluster(representative=detection, detections=(detection,))


def _task(side: BoundarySide) -> BoundaryTask:
    if side == BoundarySide.START:
        envelope = SearchEnvelope(
            start=Decimal("10"), end=Decimal("20"),
            include_start=False, include_end=True,
            lower_keep_frame_key="keep-before",
        )
        anchor = Decimal("20")
        barrier = "keep-before"
    else:
        envelope = SearchEnvelope(
            start=Decimal("20"), end=Decimal("30"),
            include_start=True, include_end=False,
            upper_keep_frame_key="keep-after",
        )
        anchor = Decimal("20")
        barrier = "keep-after"
    return BoundaryTask(
        task_id=f"block-1:{side.value}",
        block_id="block-1",
        side=side,
        anchor_timestamp=anchor,
        envelope=envelope,
        barrier_frame_key=barrier,
    )


def test_start_selects_latest_hard_cut_before_cut_anchor() -> None:
    task = _task(BoundarySide.START)
    clusters = (_cluster(1, "12"), _cluster(2, "18"), _cluster(3, "20"))
    selected = select_boundary_cluster(task, clusters)
    assert selected is clusters[-1]


def test_end_selects_earliest_hard_cut_after_cut_anchor() -> None:
    task = _task(BoundarySide.END)
    clusters = (_cluster(1, "20"), _cluster(2, "22"), _cluster(3, "28"))
    selected = select_boundary_cluster(task, clusters)
    assert selected is clusters[0]


def test_selection_never_crosses_keep_envelope_or_anchor() -> None:
    start = _task(BoundarySide.START)
    assert select_boundary_cluster(
        start, (_cluster(1, "9"), _cluster(2, "19"))
    ) is not None
    assert select_boundary_cluster(start, (_cluster(1, "21"),)) is None

    end = _task(BoundarySide.END)
    assert select_boundary_cluster(end, (_cluster(1, "30"),)) is None
    assert select_boundary_cluster(end, (_cluster(1, "21"),)) is not None


def test_no_suitable_hard_cut_returns_none_for_vision_fallback() -> None:
    task = _task(BoundarySide.START)
    assert select_boundary_cluster(task, (_cluster(1, "11"),)) is not None
    assert select_boundary_cluster(task, ()) is None


def test_config_uses_calibrated_threshold_and_duplicate_gap() -> None:
    config = ScdetBoundaryConfig()
    assert config.threshold == Decimal("2")
    assert config.max_frame_gap == 2


@pytest.mark.parametrize("threshold", [Decimal("-1"), Decimal("NaN"), Decimal("Infinity")])
def test_config_rejects_invalid_threshold(threshold: Decimal) -> None:
    with pytest.raises(ValueError):
        ScdetBoundaryConfig(threshold=threshold)


def test_detect_boundary_runs_only_the_task_envelope_and_returns_provenance(
    tmp_path: Path,
) -> None:
    task = _task(BoundarySide.START)
    cluster = _cluster(4, "18")
    run = ScdetRunResult(
        media_path=tmp_path / "movie.mkv",
        requested_start=Decimal("10"),
        requested_duration=Decimal("10"),
        threshold=Decimal("2"),
        timing=ScdetStreamTiming(
            stream_index=0,
            time_base=Fraction(1, 24),
            frame_rate=Fraction(24, 1),
            timeline_origin=Decimal(0),
        ),
        detections=cluster.detections,
        clusters=(cluster,),
        command=("ffmpeg",),
        ffmpeg_stderr="",
    )
    with patch("aeyes.analysis.pass2_scdet.run_scdet", return_value=run) as runner:
        evidence = detect_scdet_boundary(task, tmp_path / "movie.mkv")
    runner.assert_called_once_with(
        tmp_path / "movie.mkv",
        start=Decimal("10"),
        duration=Decimal("10"),
        threshold=Decimal("2"),
        max_frame_gap=2,
        stream_index=None,
        timeout=300.0,
    )
    assert evidence.selected_detection == cluster.representative
    assert evidence.run.detections == cluster.detections


def test_zero_width_envelope_is_rejected_before_ffmpeg() -> None:
    task = BoundaryTask(
        task_id="block:start",
        block_id="block",
        side=BoundarySide.START,
        anchor_timestamp=Decimal("10"),
        envelope=SearchEnvelope(
            start=Decimal("10"), end=Decimal("10"),
            include_start=True, include_end=True,
        ),
        barrier_frame_key=None,
    )
    with pytest.raises(ValueError, match="positive scdet search duration"):
        detect_scdet_boundary(task, "unused.mkv")
