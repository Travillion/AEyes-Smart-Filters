import json
from decimal import Decimal
from fractions import Fraction

import numpy as np
import pytest

from aeyes.analysis.artifact_pipeline import (
    ArtifactRunConfig,
    analyze_windows_iteratively_with_artifacts,
)
from aeyes.analysis.artifacts import (
    MovieIdentity,
    ProcessingMetadata,
    read_window_artifact,
)
from aeyes.analysis.iterative_pipeline import analyze_windows_iteratively
from aeyes.analysis.response import AnalyzerResponseError
from aeyes.analysis.windows import AnalysisWindow
from aeyes.video.sampler import SampledFrame
from aeyes.video.timestamps import TimeRange


def _frame(index: int, timestamp: str) -> SampledFrame:
    return SampledFrame(
        index=index,
        requested_timestamp=Decimal(timestamp),
        timestamp=Decimal(timestamp),
        pts=index * 100,
        time_base=Fraction(1, 2400),
        width=4,
        height=4,
        image=np.zeros((4, 4, 3), dtype=np.uint8),
    )


def _window() -> AnalysisWindow:
    frames = tuple(_frame(i, str(Decimal("0.1") + Decimal(i) / 2)) for i in range(12))
    return AnalysisWindow(0, TimeRange(Decimal(0), Decimal(15)), frames)


class _Analyzer:
    def __init__(self, responses):
        self.responses = iter(responses)

    def analyze(self, window, context):
        return next(self.responses)


class _Provider:
    def extract(self, window, request):
        return (_frame(100, "1.4"),)


def _config(directory):
    return ArtifactRunConfig(
        output_directory=directory,
        run_id="test-run",
        movie=MovieIdentity(source_path="E:/Movies/Test.mkv", file_size_bytes=1234),
        processing=ProcessingMetadata(
            stage="pass1",
            created_at="2026-12-02T17:00:00Z",
            model_id="gemma4:12b",
            prompt_version="iterative-v1",
            response_schema_version="2",
            sampling={"window_seconds": 15, "sample_rate": 2},
            preprocessing_version="hdr-sdr-v1",
            algorithm_version="pass1-v1",
        ),
    )


def _assessments(count, suspicious=None):
    return [
        {
            "frame_index": i,
            "assessment": "suspicious" if i == suspicious else "clear",
            "category": "nudity" if i == suspicious else None,
            "reason": "Possible exposure is obscured."
            if i == suspicious
            else "No relevant content visible.",
        }
        for i in range(count)
    ]


def test_artifact_runner_persists_raw_interaction_and_frame_assessments(tmp_path):
    result = analyze_windows_iteratively_with_artifacts(
        [_window()],
        _Analyzer(
            [
                {
                    "decision": "complete",
                    "frame_assessments": _assessments(12),
                    "findings": [],
                }
            ]
        ),
        _Provider(),
        _config(tmp_path),
    )

    assert len(result.windows) == 1
    paths = list(tmp_path.glob("window-*.json"))
    assert len(paths) == 1
    artifact = read_window_artifact(paths[0])
    assert artifact.run_id == "test-run"
    assert len(artifact.interactions) == 1
    assert artifact.interactions[0].raw_response
    assert artifact.interactions[0].parsed_response["decision"] == "complete"
    assert len(artifact.observations) == 12
    observation = artifact.observations[3]
    assert observation.timestamp == Decimal("1.6")
    assert observation.pts == 300
    assert observation.time_base_numerator == 1
    assert observation.time_base_denominator == 2400
    assert observation.status.value == "clear"
    assert observation.image is None


def test_artifact_runner_records_follow_up_round_and_its_accumulated_frames(tmp_path):
    analyzer = _Analyzer(
        [
            {
                "decision": "request_more",
                "frame_assessments": _assessments(12),
                "requests": [{"timestamp": 1.35, "reason": "Inspect the ambiguous moment."}],
            },
            {
                "decision": "complete",
                "frame_assessments": _assessments(13),
                "findings": [],
            },
        ]
    )
    analyze_windows_iteratively_with_artifacts(
        [_window()], analyzer, _Provider(), _config(tmp_path)
    )

    artifact = read_window_artifact(next(tmp_path.glob("window-*.json")))
    assert [item.request_round for item in artifact.interactions] == [0, 1]
    assert [len(item.request["frames"]) for item in artifact.interactions] == [12, 13]
    assert len(artifact.observations) == 25
    follow_up = [item for item in artifact.observations if item.request_round == 1]
    assert len(follow_up) == 13
    assert any(item.timestamp == Decimal("1.4") for item in follow_up)


def test_existing_pipeline_api_remains_available_without_artifact_configuration():
    result = analyze_windows_iteratively(
        [_window()],
        _Analyzer([{"decision": "complete", "findings": []}]),
        _Provider(),
    )
    assert len(result.windows) == 1


def test_cutsheet_failure_does_not_mark_window_complete(tmp_path, monkeypatch):
    callback_calls = []

    def fail_cutsheet(*args, **kwargs):
        raise OSError("cutsheet image write failed")

    monkeypatch.setattr(
        "aeyes.analysis.artifact_pipeline.write_window_cutsheet",
        fail_cutsheet,
    )

    with pytest.raises(OSError, match="cutsheet image write failed"):
        analyze_windows_iteratively_with_artifacts(
            [_window()],
            _Analyzer(
                [
                    {
                        "decision": "complete",
                        "frame_assessments": _assessments(12),
                        "findings": [],
                    }
                ]
            ),
            _Provider(),
            _config(tmp_path),
            on_window_complete=lambda result: callback_calls.append(result.window_index),
        )

    assert callback_calls == []
    assert list(tmp_path.glob("window-*.json")) == []


def test_artifact_write_failure_does_not_mark_window_complete(tmp_path, monkeypatch):
    callback_calls = []

    def fail_artifact(*args, **kwargs):
        raise OSError("window artifact write failed")

    monkeypatch.setattr(
        "aeyes.analysis.artifact_pipeline.write_window_artifact",
        fail_artifact,
    )

    with pytest.raises(OSError, match="window artifact write failed"):
        analyze_windows_iteratively_with_artifacts(
            [_window()],
            _Analyzer(
                [
                    {
                        "decision": "complete",
                        "frame_assessments": _assessments(12),
                        "findings": [],
                    }
                ]
            ),
            _Provider(),
            _config(tmp_path),
            on_window_complete=lambda result: callback_calls.append(result.window_index),
        )

    assert callback_calls == []
    assert list(tmp_path.glob("window-*.json")) == []


def test_artifact_runner_releases_captured_rgb_frames_after_each_window(tmp_path, monkeypatch):
    from aeyes.analysis.artifact_pipeline import _RecordingAnalyzer

    first = _window()
    second_frames = tuple(
        _frame(index + 12, str(Decimal("12.1") + Decimal(index) / 2)) for index in range(12)
    )
    second = AnalysisWindow(1, TimeRange(Decimal(12), Decimal(27)), second_frames)
    recordings = []
    original_analyze = _RecordingAnalyzer.analyze

    def capture_recording(self, window, context):
        recordings.append(self)
        return original_analyze(self, window, context)

    monkeypatch.setattr(_RecordingAnalyzer, "analyze", capture_recording)
    responses = [
        {
            "decision": "complete",
            "frame_assessments": _assessments(12),
            "findings": [],
        },
        {
            "decision": "complete",
            "frame_assessments": _assessments(12),
            "findings": [],
        },
    ]

    result = analyze_windows_iteratively_with_artifacts(
        (first, second), _Analyzer(responses), _Provider(), _config(tmp_path)
    )

    assert len(result.windows) == 2
    assert recordings
    assert all(not recording.interactions for recording in recordings)
    assert len(list(tmp_path.glob("window-*.json"))) == 2


def test_artifact_runner_saves_raw_response_and_frame_context_on_validation_error(tmp_path):
    window = _window()
    assessments = _assessments(12)
    assessments[7]["assessment"] = "maybe"
    raw_response = json.dumps(
        {
            "decision": "complete",
            "frame_assessments": assessments,
            "findings": [],
        }
    )
    analyzer = _Analyzer([raw_response])

    with pytest.raises(AnalyzerResponseError, match="Frame 7 has invalid assessment value 'maybe'"):
        analyze_windows_iteratively_with_artifacts(
            [window], analyzer, _Provider(), _config(tmp_path)
        )

    diagnostic_path = tmp_path / "diagnostics" / "window-000000-round-00-response-error.json"
    diagnostic = json.loads(diagnostic_path.read_text(encoding="utf-8"))
    assert diagnostic["run_id"] == "test-run"
    assert diagnostic["model_id"] == "gemma4:12b"
    assert diagnostic["window"]["index"] == 0
    assert diagnostic["window"]["request_round"] == 0
    assert diagnostic["error"]["type"] == "AnalyzerResponseError"
    assert "Frame 7 has invalid assessment value 'maybe'" in diagnostic["error"]["message"]
    assert diagnostic["raw_model_response"] == raw_response
    assert diagnostic["submitted_frames"][7]["frame_index"] == 7
    assert diagnostic["submitted_frames"][7]["actual_timestamp"] == str(window.frames[7].timestamp)
    assert not list(tmp_path.glob("window-*.json"))


class _CorrectingAnalyzer(_Analyzer):
    def __init__(self, responses, corrected_response):
        super().__init__(responses)
        self.corrected_response = corrected_response

    def correct_response(self, window, context, original_response, validation_error):
        return self.corrected_response


def test_artifact_persists_original_and_corrected_response_attempt(tmp_path):
    original = {"decision": "uncertain", "observations": []}
    corrected = {
        "decision": "uncertain",
        "candidates": [
            {
                "category": "nudity",
                "reason": "Possible exposure remains inconclusive.",
                "frame_indices": [0],
            }
        ],
    }
    result = analyze_windows_iteratively_with_artifacts(
        [_window()],
        _CorrectingAnalyzer([original], corrected),
        _Provider(),
        _config(tmp_path),
    )

    assert len(result.windows) == 1
    artifact = read_window_artifact(next(tmp_path.glob("window-*.json")))
    interaction = artifact.interactions[0]
    assert json.loads(interaction.raw_response) == original
    assert interaction.parsed_response == corrected
    attempts = interaction.request["correction_attempts"]
    assert len(attempts) == 1
    assert "missing fields: candidates" in attempts[0]["validation_error"]
    assert json.loads(attempts[0]["corrected_raw_response"]) == corrected
