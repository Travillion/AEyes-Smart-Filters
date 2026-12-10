import json
from decimal import Decimal
from fractions import Fraction

import numpy as np

from aeyes.analysis.artifacts import MovieIdentity, ProcessingMetadata
from aeyes.analysis.ollama_pass1_v3 import Pass1V3AnalyzerResult
from aeyes.analysis.pass1_manifest_v3 import build_pass1_input_manifest
from aeyes.analysis.pass1_v3_window_processor import Pass1V3WindowProcessor
from aeyes.analysis.selection_planner import SelectionRate, SelectionSchedule
from aeyes.analysis.window_budget import (
    Pass1ImageBudget,
    derive_non_overlapping_pass1_window_plan,
)
from aeyes.analysis.windows import AnalysisWindow
from aeyes.video.sampler import SampledFrame
from aeyes.video.timestamps import TimeRange


def _processing():
    return ProcessingMetadata(
        stage="pass1",
        created_at="2026-12-09T12:00:00Z",
        model_id="gemma4:12b",
        prompt_version="pass1-assessment-v3",
        response_schema_version="pass1-assessment-v3",
        sampling={"selection_rate": "1:1", "decoder": "d3d11va"},
        preprocessing_version="ffmpeg-normalization-v1",
        algorithm_version="pass1-v3",
    )


def _movie():
    return MovieIdentity(
        source_path="movie.mkv",
        file_size_bytes=100,
        modified_time_ns=200,
        duration_seconds=Decimal(300),
    )


class FakeV3Analyzer:
    def __init__(self):
        self.calls = []

    def analyze(self, window: AnalysisWindow, *, primary_region_end: Decimal):
        self.calls.append((window, primary_region_end))
        manifest = build_pass1_input_manifest(
            window,
            primary_region_end=primary_region_end,
        )
        assessments = [
            {"frame_id": frame_id, "category_assessments": []}
            for frame_id in manifest.target_frame_ids
        ]
        return Pass1V3AnalyzerResult(
            raw_response=json.dumps({"frame_assessments": assessments}),
            manifest=manifest,
        )


def _frame_loader(calls):
    def load(media_path, schedule, decoder):
        calls.append((media_path, schedule, decoder))
        frames = []
        for index, target in enumerate(schedule.targets):
            timestamp = Decimal(target.numerator) / Decimal(target.denominator)
            frames.append(
                SampledFrame(
                    index=index,
                    requested_timestamp=timestamp,
                    timestamp=timestamp,
                    pts=index,
                    time_base=Fraction(1, 1000),
                    width=2,
                    height=2,
                    image=np.zeros((2, 2, 3), dtype=np.uint8),
                )
            )
        return frames

    return load


def test_window_processor_decodes_only_one_window_and_persists_v3_artifact(tmp_path):
    schedule = SelectionSchedule(
        time_range=TimeRange(Decimal(0), Decimal(30)),
        rate=SelectionRate(frames=1, seconds=1),
    )
    plan = derive_non_overlapping_pass1_window_plan(schedule)
    analyzer = FakeV3Analyzer()
    loader_calls = []
    processor = Pass1V3WindowProcessor(
        media_path=tmp_path / "movie.mkv",
        analyzer=analyzer,
        movie=_movie(),
        processing=_processing(),
        run_id="window-processor-test",
        output_directory=tmp_path / "artifacts",
        decoder="software",
        frame_loader=_frame_loader(loader_calls),
    )

    result = processor.process(plan, plan.windows[0])

    assert result.status == "completed"
    assert result.artifact_path is not None and result.artifact_path.is_file()
    assert len(loader_calls) == 1
    assert loader_calls[0][1].time_range == plan.windows[0].analysis_range
    assert len(loader_calls[0][1].targets) == 12
    assert len(analyzer.calls) == 1
    assert len(analyzer.calls[0][0].frames) == 12
    assert len(result.artifact.frame_assessments) == 12
    assert result.artifact.submitted_frames[-1]["role"] == "target"


def test_window_processor_skips_primary_region_without_scheduled_targets(tmp_path):
    schedule = SelectionSchedule(
        time_range=TimeRange(Decimal(0), Decimal(121)),
        rate=SelectionRate(frames=1, seconds=10),
    )
    plan = derive_pass1_window_plan(schedule)
    assert len(plan.windows) == 2
    assert not plan.windows[1].selection_indices

    analyzer = FakeV3Analyzer()
    loader_calls = []
    processor = Pass1V3WindowProcessor(
        media_path=tmp_path / "movie.mkv",
        analyzer=analyzer,
        movie=_movie(),
        processing=_processing(),
        run_id="empty-window-test",
        budget=Pass1ImageBudget(),
        output_directory=tmp_path / "artifacts",
        decoder="software",
        frame_loader=_frame_loader(loader_calls),
    )

    result = processor.process(plan, plan.windows[1])

    assert result.status == "skipped_no_targets"
    assert result.artifact is None
    assert not loader_calls
    assert not analyzer.calls


def test_window_processor_uses_manifest_index_for_revision_allocated_window(tmp_path):
    schedule = SelectionSchedule(
        time_range=TimeRange(Decimal(0), Decimal(30)),
        rate=SelectionRate(frames=1, seconds=1),
    )
    plan = derive_pass1_window_plan(schedule)
    analyzer = FakeV3Analyzer()
    processor = Pass1V3WindowProcessor(
        media_path=tmp_path / "movie.mkv",
        analyzer=analyzer,
        movie=_movie(),
        processing=_processing(),
        run_id="revision-index-test",
        output_directory=tmp_path / "artifacts",
        decoder="software",
        frame_loader=_frame_loader([]),
    )

    result = processor.process(plan, plan.windows[0], window_index=17)

    assert result.window_index == 17
    assert result.artifact.window_index == 17
