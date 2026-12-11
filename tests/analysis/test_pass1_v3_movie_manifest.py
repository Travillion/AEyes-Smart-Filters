from decimal import Decimal

from aeyes.analysis.artifacts import MovieIdentity, ProcessingMetadata
from aeyes.analysis.pass1_v3_movie_manifest import (
    create_pass1_v3_movie_run_manifest,
    read_pass1_v3_movie_window_plan,
)
from aeyes.analysis.selection_planner import SelectionRate, SelectionSchedule
from aeyes.analysis.window_budget import (
    Pass1ImageBudget,
    derive_non_overlapping_pass1_window_plan,
)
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


def test_movie_manifest_persists_and_restores_exact_window_plan(tmp_path):
    schedule = SelectionSchedule(
        time_range=TimeRange(Decimal(0), Decimal(30)),
        rate=SelectionRate(frames=1, seconds=1),
    )
    plan = derive_non_overlapping_pass1_window_plan(
        schedule,
        budget=Pass1ImageBudget(image_bucket_size=16, follow_up_reserve=4),
    )
    manifest_path = tmp_path / "run-manifest.json"

    create_pass1_v3_movie_run_manifest(
        manifest_path,
        run_id="manifest-plan-test",
        movie=_movie(),
        processing=_processing(),
        plan=plan,
        configuration={"decoder": "d3d11va"},
        budget=Pass1ImageBudget(image_bucket_size=16, follow_up_reserve=4),
    )

    restored = read_pass1_v3_movie_window_plan(manifest_path)

    assert restored.plan == plan
    assert restored.revision == 1
    assert restored.manifest_window_indices == (0, 1, 2)
    assert restored.planned_windows == plan.windows


def test_movie_manifest_maps_every_non_overlapping_window(tmp_path):
    schedule = SelectionSchedule(
        time_range=TimeRange(Decimal(0), Decimal(30)),
        rate=SelectionRate(frames=1, seconds=1),
    )
    plan = derive_non_overlapping_pass1_window_plan(
        schedule,
        budget=Pass1ImageBudget(image_bucket_size=16, follow_up_reserve=4),
    )
    manifest_path = tmp_path / "run-manifest.json"

    create_pass1_v3_movie_run_manifest(
        manifest_path,
        run_id="manifest-window-map-test",
        movie=_movie(),
        processing=_processing(),
        plan=plan,
        configuration={"decoder": "d3d11va"},
        budget=Pass1ImageBudget(image_bucket_size=16, follow_up_reserve=4),
    )

    restored = read_pass1_v3_movie_window_plan(manifest_path)

    assert restored.manifest_window_indices == tuple(range(len(plan.windows)))
    assert restored.planned_windows == plan.windows
    assert all(window.selection_indices for window in restored.planned_windows)
