from __future__ import annotations

import json
from decimal import Decimal
from fractions import Fraction
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from PIL import Image

from aeyes.analysis.directed_review import DirectedFrame, DirectedReviewSession
from aeyes.analysis.pass2_models import BoundarySide, BoundaryTask, SearchEnvelope
from aeyes.analysis.ollama import LocalOllamaError
from aeyes.analysis.pass2_vision import (
    BoundaryVisionError,
    IterativeBoundaryVisionRefiner,
)
from aeyes.video.sampler import SampledFrame


class FakeFrameProvider:
    def __init__(self, frames: tuple[SampledFrame, ...]) -> None:
        self.frames = frames
        self.requested: list[Decimal] = []

    def extract(self, task: BoundaryTask, requested_timestamps):
        target = requested_timestamps[0]
        self.requested.append(target)
        frame = next(frame for frame in self.frames if frame.timestamp >= target)
        return SimpleNamespace(frames=(frame,))


class FakeAnalyzer:
    model = "test-vision"
    max_images = 3

    def __init__(self, classifications: list[str]) -> None:
        self.classifications = list(classifications)
        self.requests = []

    def _request_json(self, method, path, payload):
        self.requests.append((method, path, payload))
        assert method == "POST"
        assert path == "/api/chat"
        assert len(payload["messages"][1]["images"]) == 3
        classification = self.classifications.pop(0)
        return {
            "message": {
                "content": json.dumps({"classification": classification}),
            }
        }


def _sampled_frame(timestamp: int) -> SampledFrame:
    return SampledFrame(
        index=timestamp,
        requested_timestamp=Decimal(timestamp),
        timestamp=Decimal(timestamp),
        pts=timestamp * 24,
        time_base=Fraction(1, 24),
        width=2,
        height=2,
        image=np.full((2, 2, 3), timestamp, dtype=np.uint8),
    )


def _session(tmp_path: Path) -> DirectedReviewSession:
    frames = []
    for index in range(4):
        image_path = tmp_path / f"reference-{index}.jpg"
        Image.new("RGB", (2, 2), (index, index, index)).save(image_path)
        frames.append(
            DirectedFrame(
                frame_id=f"F{index + 1:03d}",
                frame_key=f"key-{index}",
                requested_timestamp=Decimal(index),
                actual_timestamp=Decimal(index),
                pts=index * 24,
                time_base_numerator=1,
                time_base_denominator=24,
                image_path=image_path,
                model_classification="unassessed",
                reason="",
                model_id="directed-model",
                batch_index=0,
                width=2,
                height=2,
            )
        )
    (tmp_path / "archive-manifest.json").write_text(
        json.dumps(
            {
                "archive_id": "archive-1",
                "scene": {
                    "id": "scene-1",
                    "title": "Test scene",
                    "description": "Two people in a room.",
                    "filters": [
                        {
                            "category": "nudity",
                            "instructions": "Flag visible nudity.",
                            "exclusions": ["ordinary swimwear"],
                        }
                    ],
                },
            }
        ),
        encoding="utf-8",
    )
    return DirectedReviewSession(
        run_directory=tmp_path,
        run_id="directed-run-1",
        archive_id="archive-1",
        movie_path="movie.mkv",
        movie_fingerprint="fingerprint",
        scene_id="scene-1",
        scene_title="Test scene",
        scene_start=Decimal(0),
        scene_end=Decimal(4),
        model_id="directed-model",
        sampling_rate="4fps",
        batch_size=4,
        frames=tuple(frames),
        archive_directory=tmp_path,
    )


def _task(side: BoundarySide) -> BoundaryTask:
    if side is BoundarySide.START:
        envelope = SearchEnvelope(
            start=Decimal(0),
            end=Decimal(3),
            include_start=False,
            include_end=True,
            lower_keep_frame_key="key-0",
        )
        return BoundaryTask(
            task_id="block-1:start",
            block_id="block-1",
            side=side,
            anchor_timestamp=Decimal(3),
            envelope=envelope,
            barrier_frame_key="key-0",
            keep_reference_frame_key="key-0",
            cut_reference_frame_key="key-3",
            keep_reference_timestamp=Decimal(0),
            cut_reference_timestamp=Decimal(3),
        )
    envelope = SearchEnvelope(
        start=Decimal(0),
        end=Decimal(3),
        include_start=True,
        include_end=False,
        upper_keep_frame_key="key-3",
    )
    return BoundaryTask(
        task_id="block-1:end",
        block_id="block-1",
        side=side,
        anchor_timestamp=Decimal(0),
        envelope=envelope,
        barrier_frame_key="key-3",
        keep_reference_frame_key="key-3",
        cut_reference_frame_key="key-0",
        keep_reference_timestamp=Decimal(3),
        cut_reference_timestamp=Decimal(0),
    )


def test_start_boundary_refines_to_adjacent_clear_and_flagged_frames(tmp_path) -> None:
    session = _session(tmp_path)
    provider = FakeFrameProvider(tuple(_sampled_frame(i) for i in range(4)))
    analyzer = FakeAnalyzer(["flagged", "clear"])
    refiner = IterativeBoundaryVisionRefiner(
        _task(BoundarySide.START),
        session,
        provider,
        analyzer=analyzer,
    )

    result = refiner(_task(BoundarySide.START))

    assert result == Decimal(2)
    assert len(analyzer.requests) == 2
    assert [item.classification.value for item in refiner.evaluations] == ["flagged", "clear"]
    assert refiner.termination_reason == "adjacent_source_frames"
    assert refiner.resolved_bracket.keep.timestamp == Decimal(1)
    assert refiner.resolved_bracket.cut.timestamp == Decimal(2)
    assert all(len(request[2]["messages"][1]["images"]) == 3 for request in analyzer.requests)


def test_end_boundary_returns_first_clear_keep_frame(tmp_path) -> None:
    session = _session(tmp_path)
    provider = FakeFrameProvider(tuple(_sampled_frame(i) for i in range(4)))
    analyzer = FakeAnalyzer(["flagged"])
    refiner = IterativeBoundaryVisionRefiner(
        _task(BoundarySide.END),
        session,
        provider,
        analyzer=analyzer,
    )

    result = refiner(_task(BoundarySide.END))

    assert result == Decimal(3)
    assert len(analyzer.requests) == 1
    assert refiner.evaluations[0].classification.value == "flagged"
    assert refiner.termination_reason == "adjacent_source_frames"
    assert refiner.resolved_bracket.cut.timestamp == Decimal(2)
    assert refiner.resolved_bracket.keep.timestamp == Decimal(3)


def test_missing_block_builder_keep_reference_uses_fallback(tmp_path) -> None:
    session = _session(tmp_path)
    provider = FakeFrameProvider(tuple(_sampled_frame(i) for i in range(4)))
    analyzer = FakeAnalyzer([])
    task = _task(BoundarySide.START)
    task = BoundaryTask(
        task_id=task.task_id,
        block_id=task.block_id,
        side=task.side,
        anchor_timestamp=task.anchor_timestamp,
        envelope=task.envelope,
        barrier_frame_key=None,
        keep_reference_frame_key=None,
        cut_reference_frame_key=task.cut_reference_frame_key,
        keep_reference_timestamp=None,
        cut_reference_timestamp=task.cut_reference_timestamp,
    )
    refiner = IterativeBoundaryVisionRefiner(task, session, provider, analyzer=analyzer)

    assert refiner(task) is None
    assert analyzer.requests == []
    assert refiner.termination_reason == "missing_keep_reference"
    assert refiner.model_requests_attempted == 0
    assert refiner.resolved_bracket is None



class FailingAnalyzer(FakeAnalyzer):
    def _request_json(self, method, path, payload):
        self.requests.append((method, path, payload))
        raise LocalOllamaError("local model unavailable")


def test_candidate_request_failure_is_not_retried(tmp_path) -> None:
    session = _session(tmp_path)
    provider = FakeFrameProvider(tuple(_sampled_frame(i) for i in range(4)))
    analyzer = FailingAnalyzer([])
    task = _task(BoundarySide.START)
    refiner = IterativeBoundaryVisionRefiner(task, session, provider, analyzer=analyzer)

    with pytest.raises(BoundaryVisionError, match="Local vision request failed"):
        refiner(task)

    assert len(analyzer.requests) == 1
    assert refiner.model_requests_attempted == 1
    assert refiner.evaluations == []
