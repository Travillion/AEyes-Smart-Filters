import json
from decimal import Decimal
from fractions import Fraction

import numpy as np
import pytest

from aeyes.analysis.artifacts import MovieIdentity, ProcessingMetadata
from aeyes.analysis.movie_run_manifest import (
    read_movie_run_manifest,
    reconcile_movie_run_manifest,
    start_movie_window_attempt,
)
from aeyes.analysis.ollama_pass1_v3 import Pass1V3AnalyzerResult
from aeyes.analysis.pass1_manifest_v3 import build_pass1_input_manifest
from aeyes.analysis.pass1_v3_movie_orchestrator import run_pass1_v3_movie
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
        sampling={"selection_rate": "1:1", "decoder": "software"},
        preprocessing_version="ffmpeg-normalization-v1",
        algorithm_version="pass1-v3",
    )


class FakeV3Analyzer:
    def __init__(self, fail_on_calls=()):
        self.calls = 0
        self.fail_on_calls = set(fail_on_calls)

    def analyze(self, window: AnalysisWindow, *, primary_region_end: Decimal):
        self.calls += 1
        if self.calls in self.fail_on_calls:
            raise RuntimeError("simulated v3 window failure")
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


def _frame_loader(media_path, schedule, decoder):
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


def _run_context(tmp_path, *, analyzer=None):
    source = (tmp_path / "movie.mkv").resolve()
    source.write_bytes(b"test movie bytes")
    stat = source.stat()
    movie = MovieIdentity(
        source_path=str(source),
        file_size_bytes=stat.st_size,
        modified_time_ns=stat.st_mtime_ns,
        duration_seconds=Decimal(30),
    )
    processing = _processing()
    schedule = SelectionSchedule(
        time_range=TimeRange(Decimal(0), Decimal(30)),
        rate=SelectionRate(frames=1, seconds=1),
    )
    plan = derive_non_overlapping_pass1_window_plan(
        schedule,
        budget=Pass1ImageBudget(image_bucket_size=16, follow_up_reserve=4),
    )
    output = tmp_path / "run"
    processor = Pass1V3WindowProcessor(
        media_path=source,
        analyzer=analyzer or FakeV3Analyzer(),
        movie=movie,
        processing=processing,
        run_id="v3-movie-orchestrator-test",
        output_directory=output,
        decoder="software",
        frame_loader=_frame_loader,
        budget=Pass1ImageBudget(image_bucket_size=16, follow_up_reserve=4),
    )
    return source, movie, processing, plan, output, processor


def test_v3_movie_orchestrator_processes_and_completes_windows_sequentially(tmp_path):
    context = _run_context(tmp_path)
    _, movie, processing, plan, output, processor = context
    progress = []

    result = run_pass1_v3_movie(
        processor=processor,
        plan=plan,
        run_id=processor.run_id,
        movie=movie,
        processing=processing,
        output_directory=output,
        configuration={"decoder": "software"},
        progress_callback=lambda completed, total, index, window: progress.append(
            (
                completed,
                total,
                index,
                window.status,
                window.analysis_window is not None and bool(window.analysis_window.frames),
                window.artifact is not None,
            )
        ),
    )

    manifest = read_movie_run_manifest(result.manifest_path)
    assert result.completed_window_count == len(plan.windows)
    assert progress == [
        (index, len(plan.windows), index - 1, "completed", True, True)
        for index in range(1, len(plan.windows) + 1)
    ]
    assert manifest["status"] == "completed"
    assert manifest["completed_window_count"] == len(plan.windows)
    assert not list((output / "attempts").glob("*.json"))
    for window in manifest["windows"]:
        artifact_path = output / window["artifact"]
        artifact = json.loads(artifact_path.read_text(encoding="utf-8"))
        assert artifact["attempt_number"] == 1
    assert [window["attempts"][-1]["status"] for window in manifest["windows"]] == [
        "completed"
    ] * len(plan.windows)


def test_v3_movie_orchestrator_resumes_after_failure_without_reprocessing_completed_windows(
    tmp_path,
):
    analyzer = FakeV3Analyzer(fail_on_calls={2})
    _, movie, processing, plan, output, processor = _run_context(
        tmp_path,
        analyzer=analyzer,
    )

    with pytest.raises(RuntimeError, match="simulated v3 window failure"):
        run_pass1_v3_movie(
            processor=processor,
            plan=plan,
            run_id=processor.run_id,
            movie=movie,
            processing=processing,
            output_directory=output,
            configuration={"decoder": "software"},
        )

    failed_manifest = read_movie_run_manifest(output / "run-manifest.json")
    assert failed_manifest["status"] == "failed"
    assert [window["status"] for window in failed_manifest["windows"]] == [
        "completed",
        "pending",
        "pending",
    ]
    assert failed_manifest["windows"][1]["attempts"][-1]["status"] == "failed"

    analyzer.fail_on_calls.clear()
    resumed = run_pass1_v3_movie(
        processor=processor,
        plan=None,
        run_id=processor.run_id,
        movie=movie,
        processing=processing,
        output_directory=output,
        configuration={"decoder": "software"},
        resume=True,
    )

    manifest = read_movie_run_manifest(resumed.manifest_path)
    assert resumed.previously_completed_window_count == 1
    assert resumed.completed_window_count - resumed.previously_completed_window_count == 2
    assert resumed.completed_window_count == len(plan.windows)
    assert manifest["status"] == "completed"
    assert [window["status"] for window in manifest["windows"]] == [
        "completed",
        "completed",
        "completed",
    ]
    assert [window["attempts"][-1]["status"] for window in manifest["windows"]] == [
        "completed",
        "completed",
        "completed",
    ]


def test_v3_movie_orchestrator_rejects_changed_resume_configuration_without_mutation(
    tmp_path,
):
    analyzer = FakeV3Analyzer(fail_on_calls={2})
    _, movie, processing, plan, output, processor = _run_context(
        tmp_path,
        analyzer=analyzer,
    )
    with pytest.raises(RuntimeError, match="simulated v3 window failure"):
        run_pass1_v3_movie(
            processor=processor,
            plan=plan,
            run_id=processor.run_id,
            movie=movie,
            processing=processing,
            output_directory=output,
            configuration={"decoder": "software"},
        )

    manifest_path = output / "run-manifest.json"
    before = manifest_path.read_text(encoding="utf-8")
    with pytest.raises(ValueError, match="configuration differs"):
        run_pass1_v3_movie(
            processor=processor,
            plan=None,
            run_id=processor.run_id,
            movie=movie,
            processing=processing,
            output_directory=output,
            configuration={"decoder": "software", "extra": "changed"},
            resume=True,
        )
    assert manifest_path.read_text(encoding="utf-8") == before


def test_v3_movie_orchestrator_recovers_artifact_published_before_manifest_completion(
    tmp_path,
):
    analyzer = FakeV3Analyzer(fail_on_calls={2})
    _, movie, processing, plan, output, processor = _run_context(
        tmp_path,
        analyzer=analyzer,
    )
    with pytest.raises(RuntimeError, match="simulated v3 window failure"):
        run_pass1_v3_movie(
            processor=processor,
            plan=plan,
            run_id=processor.run_id,
            movie=movie,
            processing=processing,
            output_directory=output,
            configuration={"decoder": "software"},
        )

    # Simulate a hard interruption after the second window's immutable
    # artifact is published but before the manifest records completion.
    analyzer.fail_on_calls.clear()
    start_movie_window_attempt(output / "run-manifest.json", window_index=1)
    processor.process(plan, plan.windows[1], window_index=1)

    resumed = run_pass1_v3_movie(
        processor=processor,
        plan=None,
        run_id=processor.run_id,
        movie=movie,
        processing=processing,
        output_directory=output,
        configuration={"decoder": "software"},
        resume=True,
    )

    manifest = read_movie_run_manifest(resumed.manifest_path)
    assert resumed.previously_completed_window_count == 2
    assert resumed.completed_window_count - resumed.previously_completed_window_count == 1
    assert manifest["status"] == "completed"
    assert manifest["windows"][1]["status"] == "completed"
    assert [attempt["status"] for attempt in manifest["windows"][1]["attempts"]] == [
        "failed",
        "completed",
    ]


def test_circuit_breaker_stops_session_and_resume_resets_counters(tmp_path):
    class InvalidAnalyzer(FakeV3Analyzer):
        model = "gemma4:12b"

        def analyze(self, window: AnalysisWindow, *, primary_region_end: Decimal):
            result = super().analyze(window, primary_region_end=primary_region_end)
            payload = json.loads(result.raw_response)
            payload["frame_assessments"][-1]["unexpected"] = True
            return Pass1V3AnalyzerResult(json.dumps(payload), result.manifest)

    _, movie, processing, plan, output, processor = _run_context(
        tmp_path,
        analyzer=InvalidAnalyzer(),
    )
    processor.fallback_analyzer = InvalidAnalyzer()

    result = run_pass1_v3_movie(
        processor=processor,
        plan=plan,
        run_id=processor.run_id,
        movie=movie,
        processing=processing,
        output_directory=output,
        configuration={"decoder": "software"},
        max_consecutive_unresolved=3,
        max_total_unresolved=10,
    )

    manifest = read_movie_run_manifest(result.manifest_path)
    assert manifest["status"] == "failed"
    assert [window["status"] for window in manifest["windows"]] == [
        "needs_attention",
        "needs_attention",
        "needs_attention",
    ]
    assert manifest["sessions"][0]["unresolved_window_count"] == 3
    assert manifest["sessions"][0]["consecutive_unresolved_window_count"] == 3
    assert manifest["sessions"][0]["circuit_breaker_triggered"] is True
    assert manifest["sessions"][0]["ended_at"] is not None

    processor.analyzer = FakeV3Analyzer()
    processor.fallback_analyzer = None
    resumed = run_pass1_v3_movie(
        processor=processor,
        plan=None,
        run_id=processor.run_id,
        movie=movie,
        processing=processing,
        output_directory=output,
        configuration={"decoder": "software"},
        resume=True,
        max_consecutive_unresolved=3,
        max_total_unresolved=10,
    )

    resumed_manifest = read_movie_run_manifest(resumed.manifest_path)
    assert resumed_manifest["status"] == "completed"
    assert [window["status"] for window in resumed_manifest["windows"]] == [
        "completed",
        "completed",
        "completed",
    ]
    assert len(resumed_manifest["sessions"]) == 2
    assert resumed_manifest["sessions"][1]["unresolved_window_count"] == 0
    assert resumed_manifest["sessions"][1]["consecutive_unresolved_window_count"] == 0


def test_completed_with_exceptions_can_resume_only_unresolved_windows(tmp_path):
    class InvalidFirstWindow(FakeV3Analyzer):
        model = "gemma4:12b"

        def analyze(self, window: AnalysisWindow, *, primary_region_end: Decimal):
            result = super().analyze(window, primary_region_end=primary_region_end)
            if window.index == 0:
                payload = json.loads(result.raw_response)
                payload["frame_assessments"][-1]["unexpected"] = True
                return Pass1V3AnalyzerResult(json.dumps(payload), result.manifest)
            return result

    _, movie, processing, plan, output, processor = _run_context(
        tmp_path,
        analyzer=InvalidFirstWindow(),
    )
    processor.fallback_analyzer = InvalidFirstWindow()

    first = run_pass1_v3_movie(
        processor=processor,
        plan=plan,
        run_id=processor.run_id,
        movie=movie,
        processing=processing,
        output_directory=output,
        configuration={"decoder": "software"},
    )
    first_manifest = read_movie_run_manifest(first.manifest_path)
    assert first_manifest["status"] == "completed_with_exceptions"
    assert [window["status"] for window in first_manifest["windows"]] == [
        "needs_attention",
        "completed",
        "completed",
    ]

    processor.analyzer = FakeV3Analyzer()
    processor.fallback_analyzer = None
    resumed = run_pass1_v3_movie(
        processor=processor,
        plan=None,
        run_id=processor.run_id,
        movie=movie,
        processing=processing,
        output_directory=output,
        configuration={"decoder": "software"},
        resume=True,
    )
    resumed_manifest = read_movie_run_manifest(resumed.manifest_path)
    assert resumed_manifest["status"] == "completed"
    assert [window["status"] for window in resumed_manifest["windows"]] == [
        "completed",
        "completed",
        "completed",
    ]
    assert resumed.previously_completed_window_count == 2


def test_fallback_model_artifact_completes_without_changing_run_primary_identity(tmp_path):
    class InvalidPrimary(FakeV3Analyzer):
        model = "gemma4:12b"

        def analyze(self, window: AnalysisWindow, *, primary_region_end: Decimal):
            result = super().analyze(window, primary_region_end=primary_region_end)
            payload = json.loads(result.raw_response)
            payload["frame_assessments"][-1]["unexpected"] = True
            return Pass1V3AnalyzerResult(json.dumps(payload), result.manifest)

    class ValidFallback(FakeV3Analyzer):
        model = "qwen3-vl:8b-instruct"

    _, movie, processing, plan, output, processor = _run_context(
        tmp_path,
        analyzer=InvalidPrimary(),
    )
    processor.fallback_analyzer = ValidFallback()

    result = run_pass1_v3_movie(
        processor=processor,
        plan=plan,
        run_id=processor.run_id,
        movie=movie,
        processing=processing,
        output_directory=output,
        configuration={"decoder": "software"},
    )

    manifest = read_movie_run_manifest(result.manifest_path)
    assert manifest["status"] == "completed"
    assert manifest["processing"]["model_id"] == "gemma4:12b"
    assert manifest["windows"][0]["status"] == "completed"
    artifact_path = output / manifest["windows"][0]["artifact"]
    artifact = json.loads(artifact_path.read_text(encoding="utf-8"))
    assert artifact["processing"]["model_id"] == "qwen3-vl:8b-instruct"
    assert artifact["attempt_number"] == 3

    attempt_paths = sorted((output / "attempts").glob("window-000000-attempt-*.json"))
    attempts = [json.loads(path.read_text(encoding="utf-8")) for path in attempt_paths]
    assert [item["processing"]["model_id"] for item in attempts] == [
        "gemma4:12b",
        "gemma4:12b",
        "qwen3-vl:8b-instruct",
    ]
    assert [item["validation"]["status"] for item in attempts] == [
        "failed",
        "failed",
        "passed",
    ]

    # Reconciliation revalidates the completed artifact against the durable
    # successful-attempt provenance, not the immutable run-level primary.
    assert reconcile_movie_run_manifest(result.manifest_path) == []


def test_fallback_artifact_rejects_model_not_matching_successful_attempt(tmp_path):
    class InvalidPrimary(FakeV3Analyzer):
        model = "gemma4:12b"

        def analyze(self, window: AnalysisWindow, *, primary_region_end: Decimal):
            result = super().analyze(window, primary_region_end=primary_region_end)
            payload = json.loads(result.raw_response)
            payload["frame_assessments"][-1]["unexpected"] = True
            return Pass1V3AnalyzerResult(json.dumps(payload), result.manifest)

    class ValidFallback(FakeV3Analyzer):
        model = "qwen3-vl:8b-instruct"

    _, movie, processing, plan, output, processor = _run_context(
        tmp_path,
        analyzer=InvalidPrimary(),
    )
    processor.fallback_analyzer = ValidFallback()
    result = run_pass1_v3_movie(
        processor=processor,
        plan=plan,
        run_id=processor.run_id,
        movie=movie,
        processing=processing,
        output_directory=output,
        configuration={"decoder": "software"},
    )

    successful_attempt = output / "attempts" / "window-000000-attempt-03.json"
    attempt_data = json.loads(successful_attempt.read_text(encoding="utf-8"))
    attempt_data["processing"]["model_id"] = "unconfigured-model"
    successful_attempt.write_text(json.dumps(attempt_data), encoding="utf-8")

    with pytest.raises(ValueError, match="processing metadata does not match manifest"):
        reconcile_movie_run_manifest(result.manifest_path)

