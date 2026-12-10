from decimal import Decimal
from fractions import Fraction

import numpy as np
import pytest

from aeyes.analysis.artifacts import MovieIdentity, ProcessingMetadata
from aeyes.analysis.movie_run_manifest import (
    create_movie_run_manifest,
    mark_movie_window_completed,
    read_movie_run_manifest,
)
from aeyes.analysis.ollama_pass1_v3 import Pass1V3AnalyzerResult
from aeyes.analysis.pass1_artifacts_v3 import (
    Pass1V3WindowArtifact,
    build_pass1_v3_window_artifact,
    read_pass1_v3_window_artifact,
    write_pass1_v3_window_artifact,
)
from aeyes.analysis.pass1_evidence_v3 import parse_pass1_v3_analyzer_result
from aeyes.analysis.pass1_manifest_v3 import build_pass1_input_manifest
from aeyes.analysis.windows import AnalysisWindow
from aeyes.video.sampler import SampledFrame
from aeyes.video.timestamps import TimeRange


def _frame(index: int, timestamp: str) -> SampledFrame:
    return SampledFrame(
        index=index,
        requested_timestamp=Decimal(timestamp),
        timestamp=Decimal(timestamp),
        pts=index,
        time_base=Fraction(1, 1000),
        width=2,
        height=2,
        image=np.full((2, 2, 3), index, dtype=np.uint8),
    )


def _artifact() -> Pass1V3WindowArtifact:
    frames = (_frame(17, "1.25"), _frame(23, "4.5"), _frame(31, "8.75"))
    window = AnalysisWindow(
        index=0,
        time_range=TimeRange(Decimal(0), Decimal(12)),
        frames=frames,
    )
    input_manifest = build_pass1_input_manifest(
        window,
        primary_region_end=Decimal(12),
    )
    result = Pass1V3AnalyzerResult(
        raw_response='{"frame_assessments":[{"frame_id":"F001","category_assessments":[]},'
        '{"frame_id":"F002","category_assessments":[{"category":"gore",'
        '"assessment":"suspicious","reason":"Possible injury is partly obscured."}]},{"frame_id":"F003","category_assessments":[]}]}',
        manifest=input_manifest,
    )
    evidence = parse_pass1_v3_analyzer_result(result)
    processing = ProcessingMetadata(
        stage="pass1",
        created_at="2026-12-08T12:00:00Z",
        model_id="gemma4:12b",
        prompt_version="pass1-assessment-v3",
        response_schema_version="pass1-assessment-v3",
        sampling={"sample_rate": 2, "decoder": "d3d11va"},
        preprocessing_version="ffmpeg-normalization-v1",
        algorithm_version="pass1-v3",
    )
    return build_pass1_v3_window_artifact(
        result,
        evidence,
        run_id="v3-artifact-test",
        movie=MovieIdentity(
            source_path="movie.mkv",
            file_size_bytes=100,
            modified_time_ns=200,
            duration_seconds=Decimal(12),
        ),
        window=window,
        processing=processing,
    )


def test_v3_artifact_round_trip_preserves_manifest_raw_response_and_empty_target(tmp_path):
    artifact = _artifact()
    path = write_pass1_v3_window_artifact(tmp_path, artifact)

    restored = read_pass1_v3_window_artifact(path)

    assert restored.to_dict() == artifact.to_dict()
    assert restored.frame_assessments[0]["category_assessments"] == []
    assert restored.frame_assessments[1]["category_assessments"][0]["assessment"] == "suspicious"
    assert restored.input_manifest["images"][-1] == {"role": "target", "frame_id": "F003"}
    assert restored.submitted_frames[-1]["source_frame_index"] == 31


def test_v3_artifact_writer_is_immutable_and_idempotent(tmp_path):
    artifact = _artifact()
    first = write_pass1_v3_window_artifact(tmp_path, artifact)
    second = write_pass1_v3_window_artifact(tmp_path, artifact)

    assert first == second
    changed = Pass1V3WindowArtifact(
        **{
            **artifact.__dict__,
            "raw_response": artifact.raw_response + " ",
        }
    )
    with pytest.raises(FileExistsError, match="immutable"):
        write_pass1_v3_window_artifact(tmp_path, changed)


def test_v3_artifact_rejects_manifest_assessment_coverage_mismatch():
    artifact = _artifact()
    with pytest.raises(ValueError, match="cover target IDs exactly"):
        Pass1V3WindowArtifact(
            **{
                **artifact.__dict__,
                "frame_assessments": artifact.frame_assessments[:1],
            }
        )


def test_movie_manifest_accepts_v3_artifact_as_durable_completion(tmp_path):
    artifact = _artifact()
    output = tmp_path / "run"
    output.mkdir()
    manifest_path = create_movie_run_manifest(
        output / "run-manifest.json",
        run_id=artifact.run_id,
        movie=artifact.movie,
        processing=artifact.processing,
        analysis_range=TimeRange(Decimal(0), Decimal(12)),
        expected_windows=[(Decimal(0), Decimal(12))],
        configuration={"cutsheet_enabled": False, "sample_rate": 2},
    )
    artifact_path = write_pass1_v3_window_artifact(output, artifact)

    mark_movie_window_completed(
        manifest_path,
        window_index=0,
        artifact_path=artifact_path,
    )

    manifest = read_movie_run_manifest(manifest_path)
    assert manifest["windows"][0]["status"] == "completed"
    assert manifest["completed_window_count"] == 1
