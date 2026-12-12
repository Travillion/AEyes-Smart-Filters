import json
from decimal import Decimal
from fractions import Fraction

import numpy as np
import pytest
from PIL import Image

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
    plan = derive_non_overlapping_pass1_window_plan(
        schedule,
        budget=Pass1ImageBudget(image_bucket_size=16, follow_up_reserve=4),
    )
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
    assert result.artifact.attempt_number == 1
    assert not list((tmp_path / "artifacts" / "attempts").glob("*.json"))
    assert result.artifact.submitted_frames[-1]["role"] == "target"
    assert not (tmp_path / "artifacts" / "review" / "evidence").exists()


def test_window_processor_uses_manifest_index_for_revision_allocated_window(tmp_path):
    schedule = SelectionSchedule(
        time_range=TimeRange(Decimal(0), Decimal(30)),
        rate=SelectionRate(frames=1, seconds=1),
    )
    plan = derive_non_overlapping_pass1_window_plan(
        schedule,
        budget=Pass1ImageBudget(image_bucket_size=16, follow_up_reserve=4),
    )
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


def test_window_processor_persists_raw_attempt_when_contract_validation_fails(tmp_path):
    class InvalidResponseAnalyzer(FakeV3Analyzer):
        def analyze(self, window: AnalysisWindow, *, primary_region_end: Decimal):
            result = super().analyze(window, primary_region_end=primary_region_end)
            payload = json.loads(result.raw_response)
            payload["frame_assessments"][-1]["unexpected"] = "extra field"
            return Pass1V3AnalyzerResult(
                raw_response=json.dumps(payload),
                manifest=result.manifest,
            )

    schedule = SelectionSchedule(
        time_range=TimeRange(Decimal(0), Decimal(30)),
        rate=SelectionRate(frames=1, seconds=1),
    )
    plan = derive_non_overlapping_pass1_window_plan(
        schedule,
        budget=Pass1ImageBudget(image_bucket_size=16, follow_up_reserve=4),
    )
    processor = Pass1V3WindowProcessor(
        media_path=tmp_path / "movie.mkv",
        analyzer=InvalidResponseAnalyzer(),
        movie=_movie(),
        processing=_processing(),
        run_id="invalid-response-attempt-test",
        output_directory=tmp_path / "artifacts",
        decoder="software",
        frame_loader=_frame_loader([]),
    )

    result = processor.process(plan, plan.windows[0])
    assert result.status == "needs_attention"
    assert result.artifact_path is None
    assert "All 2 analysis attempts failed" in result.reason

    attempt_path = tmp_path / "artifacts" / "attempts" / "window-000000-attempt-01.json"
    attempt = json.loads(attempt_path.read_text(encoding="utf-8"))
    assert attempt["validation"]["status"] == "failed"
    assert attempt["validation"]["error"]["type"] == "AssessmentContractError"
    assert attempt["validation"]["error"]["error_class"] == "invalid_frame_record"
    assert attempt["processing"]["model_id"] == "gemma4:12b"
    assert attempt["input_manifest"]["images"][-1]["frame_id"] == "F012"
    raw_response = json.loads(attempt["raw_response"])
    assert raw_response["frame_assessments"][-1]["unexpected"] == "extra field"


def test_window_processor_retries_primary_then_uses_fallback_and_records_model(tmp_path):
    class InvalidPrimary(FakeV3Analyzer):
        model = "gemma4:12b"

        def analyze(self, window: AnalysisWindow, *, primary_region_end: Decimal):
            result = super().analyze(window, primary_region_end=primary_region_end)
            payload = json.loads(result.raw_response)
            payload["frame_assessments"][-1]["unexpected"] = True
            return Pass1V3AnalyzerResult(json.dumps(payload), result.manifest)

    class ValidFallback(FakeV3Analyzer):
        model = "qwen3-vl:8b-instruct"

    schedule = SelectionSchedule(
        time_range=TimeRange(Decimal(0), Decimal(30)),
        rate=SelectionRate(frames=1, seconds=1),
    )
    plan = derive_non_overlapping_pass1_window_plan(
        schedule,
        budget=Pass1ImageBudget(image_bucket_size=16, follow_up_reserve=4),
    )
    primary = InvalidPrimary()
    fallback = ValidFallback()
    processor = Pass1V3WindowProcessor(
        media_path=tmp_path / "movie.mkv",
        analyzer=primary,
        fallback_analyzer=fallback,
        movie=_movie(),
        processing=_processing(),
        run_id="fallback-recovery-test",
        output_directory=tmp_path / "artifacts",
        decoder="software",
        frame_loader=_frame_loader([]),
    )

    result = processor.process(plan, plan.windows[0])

    assert result.status == "completed"
    assert len(primary.calls) == 2
    assert len(fallback.calls) == 1
    attempts = sorted((tmp_path / "artifacts" / "attempts").glob("*.json"))
    assert len(attempts) == 3
    records = [json.loads(path.read_text(encoding="utf-8")) for path in attempts]
    assert [record["processing"]["model_id"] for record in records] == [
        "gemma4:12b",
        "gemma4:12b",
        "qwen3-vl:8b-instruct",
    ]
    assert [record["validation"]["status"] for record in records] == [
        "failed",
        "failed",
        "passed",
    ]
    assert result.artifact.processing.model_id == "qwen3-vl:8b-instruct"


def test_window_processor_persists_only_flagged_frames_from_decoded_arrays(tmp_path):
    class OneFlaggedFrameAnalyzer(FakeV3Analyzer):
        def analyze(self, window: AnalysisWindow, *, primary_region_end: Decimal):
            self.calls.append((window, primary_region_end))
            manifest = build_pass1_input_manifest(
                window,
                primary_region_end=primary_region_end,
            )
            frame_assessments = [
                {
                    "frame_id": frame_id,
                    "category_assessments": (
                        [
                            {
                                "category": "nudity",
                                "assessment": "suspicious",
                                "reason": "Possible visible nudity.",
                            }
                        ]
                        if index == 2
                        else []
                    ),
                }
                for index, frame_id in enumerate(manifest.target_frame_ids)
            ]
            return Pass1V3AnalyzerResult(
                raw_response=json.dumps({"frame_assessments": frame_assessments}),
                manifest=manifest,
            )

    schedule = SelectionSchedule(
        time_range=TimeRange(Decimal(0), Decimal(30)),
        rate=SelectionRate(frames=1, seconds=1),
    )
    plan = derive_non_overlapping_pass1_window_plan(schedule)
    decoded_images = {}

    def load_frames(media_path, selection_schedule, decoder):
        frames = []
        for index, target in enumerate(selection_schedule.targets):
            timestamp = Decimal(target.numerator) / Decimal(target.denominator)
            image = np.full((2, 2, 3), index, dtype=np.uint8)
            decoded_images[index] = image
            frames.append(
                SampledFrame(
                    index=index,
                    requested_timestamp=timestamp,
                    timestamp=timestamp,
                    pts=index,
                    time_base=Fraction(1, 1000),
                    width=2,
                    height=2,
                    image=image,
                )
            )
        return frames

    processor = Pass1V3WindowProcessor(
        media_path=tmp_path / "movie.mkv",
        analyzer=OneFlaggedFrameAnalyzer(),
        movie=_movie(),
        processing=_processing(),
        run_id="flagged-evidence-test",
        output_directory=tmp_path / "run",
        decoder="software",
        frame_loader=load_frames,
    )

    result = processor.process(plan, plan.windows[0])

    evidence_directory = tmp_path / "run" / "review" / "evidence"
    saved = list(evidence_directory.glob("*.png"))
    assert result.status == "completed"
    assert len(saved) == 1
    assert saved[0].is_file()
    assert saved[0].stat().st_size > 0
    with Image.open(saved[0]) as evidence_image:
        persisted_pixels = np.asarray(evidence_image.convert("RGB"))
    np.testing.assert_array_equal(persisted_pixels, decoded_images[2])
    assert result.artifact_path is not None and result.artifact_path.is_file()


def test_evidence_persistence_failure_prevents_window_artifact_publication(tmp_path, monkeypatch):
    import aeyes.analysis.pass1_v3_window_processor as processor_module

    schedule = SelectionSchedule(
        time_range=TimeRange(Decimal(0), Decimal(30)),
        rate=SelectionRate(frames=1, seconds=1),
    )
    plan = derive_non_overlapping_pass1_window_plan(schedule)

    class FlaggedAnalyzer(FakeV3Analyzer):
        def analyze(self, window: AnalysisWindow, *, primary_region_end: Decimal):
            result = super().analyze(window, primary_region_end=primary_region_end)
            payload = json.loads(result.raw_response)
            payload["frame_assessments"][0]["category_assessments"] = [
                {
                    "category": "nudity",
                    "assessment": "qualifying",
                    "reason": "Visible nudity.",
                }
            ]
            return Pass1V3AnalyzerResult(json.dumps(payload), result.manifest)

    monkeypatch.setattr(
        processor_module,
        "persist_pass1_v3_window_evidence",
        lambda *args, **kwargs: (_ for _ in ()).throw(OSError("disk full")),
    )
    processor = Pass1V3WindowProcessor(
        media_path=tmp_path / "movie.mkv",
        analyzer=FlaggedAnalyzer(),
        movie=_movie(),
        processing=_processing(),
        run_id="evidence-write-failure-test",
        output_directory=tmp_path / "run",
        decoder="software",
        frame_loader=_frame_loader([]),
    )

    with pytest.raises(OSError, match="disk full"):
        processor.process(plan, plan.windows[0])
    assert not list((tmp_path / "run").glob("window-*.json"))
