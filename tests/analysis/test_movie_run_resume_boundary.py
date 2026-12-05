import pytest
from decimal import Decimal

from aeyes.analysis.artifacts import (
    MovieIdentity,
    ProcessingMetadata,
    WindowArtifact,
    write_window_artifact,
)
from aeyes.analysis.movie_run_manifest import (
    create_movie_run_manifest,
    mark_movie_window_completed,
    movie_run_resume_boundary,
)
from aeyes.video.timestamps import TimeRange


def _processing():
    return ProcessingMetadata(
        stage="pass1",
        created_at="2026-12-03T12:00:00Z",
        model_id="gemma4:12b",
        prompt_version="iterative-v3",
        response_schema_version="iterative-response-v3",
        sampling={"sample_rate": 6, "decoder": "software"},
        preprocessing_version="ffmpeg-normalization-v1",
        algorithm_version="pass1-movie-orchestrator-v1",
    )


def _movie():
    return MovieIdentity(
        source_path="E:/Movies/Test.mkv",
        file_size_bytes=123,
        modified_time_ns=456,
        duration_seconds=Decimal("60"),
    )


def _complete_window(output, manifest_path, *, index, start, end):
    artifact = WindowArtifact(
        run_id="resume-boundary",
        movie=_movie(),
        window_index=index,
        start_seconds=Decimal(start),
        end_seconds=Decimal(end),
        processing=_processing(),
        interactions=(),
        observations=(),
    )
    artifact_path = write_window_artifact(output, artifact)
    mark_movie_window_completed(
        manifest_path,
        window_index=index,
        artifact_path=artifact_path,
    )


def _manifest(output):
    return create_movie_run_manifest(
        output / "run-manifest.json",
        run_id="resume-boundary",
        movie=_movie(),
        processing=_processing(),
        analysis_range=TimeRange(Decimal("0"), Decimal("30")),
        expected_windows=[
            (Decimal("0"), Decimal("15")),
            (Decimal("12"), Decimal("27")),
            (Decimal("24"), Decimal("30")),
        ],
        configuration={"cutsheet_enabled": False},
    )


def test_resume_boundary_rewinds_to_start_of_unfinished_successor_overlap(tmp_path):
    output = tmp_path / "run"
    output.mkdir()
    manifest = _manifest(output)
    _complete_window(output, manifest, index=0, start="0", end="15")

    # Window 1 owns 12–27s. Its failure leaves the 12–15s overlap
    # outstanding even though window 0 completed successfully.
    assert movie_run_resume_boundary(manifest) == Decimal("12")


def test_resume_boundary_uses_first_unfinished_window_after_completed_prefix(tmp_path):
    output = tmp_path / "run"
    output.mkdir()
    manifest = _manifest(output)
    _complete_window(output, manifest, index=0, start="0", end="15")
    _complete_window(output, manifest, index=1, start="12", end="27")

    assert movie_run_resume_boundary(manifest) == Decimal("24")


def test_resume_boundary_is_original_range_start_when_nothing_completed(tmp_path):
    output = tmp_path / "run"
    output.mkdir()
    manifest = _manifest(output)

    assert movie_run_resume_boundary(manifest) == Decimal("0")


def test_resume_boundary_rejects_fully_completed_run(tmp_path):
    output = tmp_path / "run"
    output.mkdir()
    manifest = _manifest(output)
    _complete_window(output, manifest, index=0, start="0", end="15")
    _complete_window(output, manifest, index=1, start="12", end="27")
    _complete_window(output, manifest, index=2, start="24", end="30")

    with pytest.raises(ValueError, match="all windows are already completed"):
        movie_run_resume_boundary(manifest)
