import json
from decimal import Decimal

from aeyes.analysis.artifacts import MovieIdentity, ProcessingMetadata
from aeyes.analysis.movie_run_manifest import (
    create_movie_run_manifest,
    finish_movie_run_manifest,
    mark_movie_window_completed,
)
from aeyes.video.timestamps import TimeRange


def _processing():
    return ProcessingMetadata(
        stage="pass1",
        created_at="2026-12-03T12:00:00Z",
        model_id="gemma4:12b",
        prompt_version="iterative-v2",
        response_schema_version="iterative-response-v2",
        sampling={"sample_rate": 6, "decoder": "d3d11va"},
        preprocessing_version="ffmpeg-normalization-v1",
        algorithm_version="pass1-movie-orchestrator-v1",
    )


def test_movie_manifest_tracks_expected_and_completed_windows(tmp_path):
    output = tmp_path / "run"
    output.mkdir()
    manifest_path = create_movie_run_manifest(
        output / "run-manifest.json",
        run_id="run-001",
        movie=MovieIdentity(
            source_path="E:/Movies/Test.mkv",
            file_size_bytes=123,
            modified_time_ns=456,
            duration_seconds=Decimal("60"),
        ),
        processing=_processing(),
        analysis_range=TimeRange(Decimal("10"), Decimal("40")),
        expected_windows=[
            (Decimal("10"), Decimal("25")),
            (Decimal("22"), Decimal("37")),
            (Decimal("34"), Decimal("40")),
        ],
        configuration={"sample_rate": 6, "cutsheet_enabled": True},
    )

    artifact = output / "window-000000-00-00-10.json"
    artifact.write_text("{}", encoding="utf-8")
    mark_movie_window_completed(
        manifest_path, window_index=0, artifact_path=artifact
    )

    data = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert data["status"] == "running"
    assert data["expected_window_count"] == 3
    assert data["completed_window_count"] == 1
    assert data["windows"][0]["status"] == "completed"
    assert data["windows"][0]["artifact"] == "window-000000-00-00-10.json"
    assert [item["status"] for item in data["windows"]] == [
        "completed", "pending", "pending"
    ]


def test_movie_manifest_refuses_completion_with_pending_windows(tmp_path):
    path = create_movie_run_manifest(
        tmp_path / "run-manifest.json",
        run_id="run-002",
        movie=MovieIdentity(source_path="movie.mkv"),
        processing=_processing(),
        analysis_range=TimeRange(Decimal(0), Decimal(10)),
        expected_windows=[(Decimal(0), Decimal(10))],
        configuration={},
    )

    import pytest
    with pytest.raises(ValueError, match="expected windows remain incomplete"):
        finish_movie_run_manifest(path, status="completed")


def test_movie_manifest_records_failed_and_interrupted_terminal_states(tmp_path):
    for status in ("failed", "interrupted"):
        path = create_movie_run_manifest(
            tmp_path / status / "run-manifest.json",
            run_id=status,
            movie=MovieIdentity(source_path="movie.mkv"),
            processing=_processing(),
            analysis_range=TimeRange(Decimal(0), Decimal(10)),
            expected_windows=[(Decimal(0), Decimal(10))],
            configuration={},
        )
        finish_movie_run_manifest(path, status=status, error="test")
        data = json.loads(path.read_text(encoding="utf-8"))
        assert data["status"] == status
        assert data["error"] == "test"


def test_movie_manifest_refuses_to_complete_window_without_persisted_artifact(tmp_path):
    import pytest

    path = create_movie_run_manifest(
        tmp_path / "run-manifest.json",
        run_id="run-missing-artifact",
        movie=MovieIdentity(source_path="movie.mkv"),
        processing=_processing(),
        analysis_range=TimeRange(Decimal(0), Decimal(10)),
        expected_windows=[(Decimal(0), Decimal(10))],
        configuration={},
    )

    with pytest.raises(FileNotFoundError, match="artifact does not exist"):
        mark_movie_window_completed(
            path,
            window_index=0,
            artifact_path=tmp_path / "missing-window.json",
        )

    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["completed_window_count"] == 0
    assert data["windows"][0]["status"] == "pending"
    assert data["windows"][0]["artifact"] is None
