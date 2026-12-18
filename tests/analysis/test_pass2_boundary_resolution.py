from __future__ import annotations

import logging
from decimal import Decimal
from fractions import Fraction
from pathlib import Path
from unittest.mock import patch

import pytest

from aeyes.analysis.ffmpeg_scdet import ScdetCluster, ScdetDetection
from aeyes.analysis.ffmpeg_scdet_runner import ScdetRunnerError, ScdetRunResult, ScdetStreamTiming
from aeyes.analysis.pass2_boundary_resolution import (
    BoundaryResolutionStatus,
    VisionRefinementError,
    resolve_boundary,
)
from aeyes.analysis.pass2_models import BoundarySide, BoundaryTask, SearchEnvelope
from aeyes.analysis.pass2_scdet import ScdetBoundaryEvidence


def _task(side: BoundarySide = BoundarySide.START) -> BoundaryTask:
    if side == BoundarySide.START:
        envelope = SearchEnvelope(
            start=Decimal(10),
            end=Decimal(20),
            include_start=False,
            include_end=True,
            lower_keep_frame_key="keep-before",
        )
        anchor = Decimal(20)
        barrier = "keep-before"
    else:
        envelope = SearchEnvelope(
            start=Decimal(20),
            end=Decimal(30),
            include_start=True,
            include_end=False,
            upper_keep_frame_key="keep-after",
        )
        anchor = Decimal(20)
        barrier = "keep-after"
    return BoundaryTask(
        task_id=f"block-1:{side.value}",
        block_id="block-1",
        side=side,
        anchor_timestamp=anchor,
        envelope=envelope,
        barrier_frame_key=barrier,
        keep_reference_frame_key=barrier,
        cut_reference_frame_key="cut-anchor",
        keep_reference_timestamp=(Decimal(10) if side == BoundarySide.START else Decimal(30)),
        cut_reference_timestamp=anchor,
    )


def _evidence(task: BoundaryTask, selected: bool) -> ScdetBoundaryEvidence:
    detection = ScdetDetection(
        frame_number=1,
        timestamp=Decimal(18 if task.side == BoundarySide.START else 22),
        pts=1,
        time_base=Fraction(1, 24),
        score=3.0,
        scdet_time=Decimal(18 if task.side == BoundarySide.START else 22),
    )
    cluster = ScdetCluster(representative=detection, detections=(detection,))
    run = ScdetRunResult(
        media_path=Path("movie.mkv"),
        requested_start=task.envelope.start,
        requested_duration=task.envelope.end - task.envelope.start,
        threshold=Decimal(2),
        timing=ScdetStreamTiming(0, Fraction(1, 24), Fraction(24, 1), Decimal(0)),
        detections=(detection,) if selected else (),
        clusters=(cluster,) if selected else (),
        command=("ffmpeg",),
        ffmpeg_stderr="",
    )
    return ScdetBoundaryEvidence(
        task_id=task.task_id,
        side=task.side,
        threshold=Decimal(2),
        max_frame_gap=2,
        run=run,
        selected_cluster=cluster if selected else None,
    )


def test_suitable_hard_cut_resolves_without_vision() -> None:
    task = _task()
    evidence = _evidence(task, selected=True)
    vision = lambda _: pytest.fail("vision must not run after a suitable hard cut")
    with patch(
        "aeyes.analysis.pass2_boundary_resolution.detect_scdet_boundary",
        return_value=evidence,
    ):
        result = resolve_boundary(task, "movie.mkv", vision_refiner=vision)

    assert result.status == BoundaryResolutionStatus.SHOT_ALIGNED
    assert result.boundary_timestamp == Decimal(18)
    assert result.vision_attempted is False
    assert result.scdet_evidence is evidence


def test_successful_scan_without_suitable_cut_invokes_vision() -> None:
    task = _task()
    evidence = _evidence(task, selected=False)
    with patch(
        "aeyes.analysis.pass2_boundary_resolution.detect_scdet_boundary",
        return_value=evidence,
    ):
        result = resolve_boundary(task, "movie.mkv", vision_refiner=lambda _: Decimal("19.5"))

    assert result.status == BoundaryResolutionStatus.CONTENT_REFINED
    assert result.boundary_timestamp == Decimal("19.5")
    assert result.scdet_error is None
    assert result.vision_attempted is True


def test_scdet_operational_failure_warns_and_attempts_vision(caplog) -> None:
    task = _task()
    with (
        patch(
            "aeyes.analysis.pass2_boundary_resolution.detect_scdet_boundary",
            side_effect=ScdetRunnerError("FFmpeg scdet timed out."),
        ),
        caplog.at_level(logging.WARNING),
    ):
        result = resolve_boundary(task, "movie.mkv", vision_refiner=lambda _: Decimal("19.75"))

    assert result.status == BoundaryResolutionStatus.CONTENT_REFINED
    assert result.boundary_timestamp == Decimal("19.75")
    assert result.scdet_evidence is None
    assert result.scdet_error == "ScdetRunnerError: FFmpeg scdet timed out."
    assert result.vision_attempted is True
    assert "scene detection failed; attempting vision refinement" in caplog.text
    assert "block=block-1 boundary=START" in caplog.text


def test_scdet_failure_and_vision_failure_require_conservative_fallback(caplog) -> None:
    task = _task()
    with (
        patch(
            "aeyes.analysis.pass2_boundary_resolution.detect_scdet_boundary",
            side_effect=ScdetRunnerError("FFmpeg unavailable"),
        ),
        caplog.at_level(logging.WARNING),
    ):
        result = resolve_boundary(
            task,
            "movie.mkv",
            vision_refiner=lambda _: (_ for _ in ()).throw(
                VisionRefinementError("Ollama unavailable")
            ),
        )

    assert result.status == BoundaryResolutionStatus.DEFAULTED
    assert result.requires_conservative_fallback
    assert result.scdet_error == "ScdetRunnerError: FFmpeg unavailable"
    assert result.vision_error == "VisionRefinementError: Ollama unavailable"
    assert result.boundary_timestamp == Decimal(10)
    assert result.fallback_method == "defaulted_to_keep"
    assert "conservative fallback required" in caplog.text


def test_invalid_vision_timestamp_requires_fallback() -> None:
    task = _task()
    with patch(
        "aeyes.analysis.pass2_boundary_resolution.detect_scdet_boundary",
        return_value=_evidence(task, selected=False),
    ):
        result = resolve_boundary(task, "movie.mkv", vision_refiner=lambda _: Decimal(21))

    assert result.status == BoundaryResolutionStatus.DEFAULTED
    assert result.boundary_timestamp == Decimal(10)
    assert result.fallback_method == "defaulted_to_keep"
    assert "outside the task envelope" in result.vision_error


def test_vision_none_requires_fallback_without_claiming_exception() -> None:
    task = _task(BoundarySide.END)
    with patch(
        "aeyes.analysis.pass2_boundary_resolution.detect_scdet_boundary",
        return_value=_evidence(task, selected=False),
    ):
        result = resolve_boundary(task, "movie.mkv", vision_refiner=lambda _: None)

    assert result.status == BoundaryResolutionStatus.DEFAULTED
    assert result.boundary_timestamp == Decimal(30)
    assert result.fallback_method == "defaulted_to_keep"
    assert result.vision_attempted
    assert result.vision_error is None


def test_end_boundary_accepts_original_keep_reference_as_exclusive_end() -> None:
    task = _task(BoundarySide.END)
    with patch(
        "aeyes.analysis.pass2_boundary_resolution.detect_scdet_boundary",
        return_value=_evidence(task, selected=False),
    ):
        result = resolve_boundary(
            task,
            "movie.mkv",
            vision_refiner=lambda _: Decimal(30),
        )

    assert result.status == BoundaryResolutionStatus.CONTENT_REFINED
    assert result.boundary_timestamp == Decimal(30)


def test_missing_keep_reference_defaults_to_scene_range_limit() -> None:
    task = _task(BoundarySide.START)
    task = BoundaryTask(
        task_id=task.task_id,
        block_id=task.block_id,
        side=task.side,
        anchor_timestamp=task.anchor_timestamp,
        envelope=SearchEnvelope(
            start=Decimal(10),
            end=Decimal(20),
            include_start=True,
            include_end=True,
        ),
        barrier_frame_key=None,
    )
    with patch(
        "aeyes.analysis.pass2_boundary_resolution.detect_scdet_boundary",
        return_value=_evidence(task, selected=False),
    ):
        result = resolve_boundary(task, "movie.mkv", vision_refiner=lambda _: None)

    assert result.status == BoundaryResolutionStatus.DEFAULTED
    assert result.boundary_timestamp == Decimal(10)
    assert result.fallback_method == "defaulted_to_range_limit"
