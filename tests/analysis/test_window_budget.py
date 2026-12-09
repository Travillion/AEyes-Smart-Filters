from decimal import Decimal
from fractions import Fraction

import pytest

from aeyes.analysis.selection_planner import SelectionRate, SelectionSchedule
from aeyes.analysis.window_budget import (
    DEFAULT_INITIAL_IMAGE_BUDGET,
    Pass1WindowBudget,
    derive_pass1_window_plan,
    restore_pass1_window_plan,
    serialize_pass1_window_plan,
)
from aeyes.video.timestamps import TimeRange


@pytest.mark.parametrize(
    ("frames", "seconds", "primary", "overlap", "analysis"),
    (
        (1, 1, "10", "2", "12"),
        (2, 1, "5", "1", "6"),
        (1, 2, "21", "3", "24"),
        (1, 5, "57", "3", "60"),
    ),
)
def test_default_budget_derives_expected_primary_and_overlap(
    frames, seconds, primary, overlap, analysis
):
    schedule = SelectionSchedule(
        time_range=TimeRange(Decimal(0), Decimal(300)),
        rate=SelectionRate(frames=frames, seconds=seconds),
    )

    plan = derive_pass1_window_plan(schedule)

    assert plan.config.stride_seconds == Decimal(primary)
    assert plan.overlap_seconds == Decimal(overlap)
    assert plan.window_seconds == Decimal(analysis)
    assert all(
        len(schedule.indices_in(window.analysis_range)) <= DEFAULT_INITIAL_IMAGE_BUDGET
        for window in plan.windows
    )


def test_budget_counts_context_images_against_initial_request_limit():
    schedule = SelectionSchedule(
        time_range=TimeRange(Decimal(0), Decimal(100)),
        rate=SelectionRate(frames=1, seconds=1),
    )

    plan = derive_pass1_window_plan(schedule)

    first = plan.windows[0]
    assert len(schedule.indices_in(first.primary_range)) == 10
    assert len(schedule.indices_in(first.analysis_range)) == 12
    assert len(schedule.indices_in(first.analysis_range)) <= 12


def test_budget_handles_non_terminating_selection_intervals_without_cadence_drift():
    schedule = SelectionSchedule(
        time_range=TimeRange(Decimal(0), Decimal(100)),
        rate=SelectionRate(frames=3, seconds=2),
    )

    plan = derive_pass1_window_plan(schedule)

    assert plan.config.stride_seconds == Decimal("6.666666666")
    assert plan.overlap_seconds == Decimal("1.333333333")
    assert all(
        len(schedule.indices_in(window.analysis_range)) <= 12
        for window in plan.windows
    )
    flattened = tuple(
        index for window in plan.windows for index in window.selection_indices
    )
    assert flattened == tuple(range(schedule.first_index, schedule.stop_index))


def test_custom_budget_and_overlap_policy_are_serializable():
    budget = Pass1WindowBudget(
        initial_image_budget=8,
        overlap_fraction=Fraction(1, 4),
        max_overlap_seconds=Decimal("2.5"),
    )

    assert budget.to_dict() == {
        "policy_version": 1,
        "initial_image_budget": 8,
        "overlap_fraction": {"numerator": 1, "denominator": 4},
        "max_overlap_seconds": "2.5",
        "boundary_precision_seconds": "1E-9",
    }


@pytest.mark.parametrize(
    ("initial_image_budget", "overlap_fraction", "max_overlap_seconds"),
    (
        (0, Fraction(1, 5), Decimal("3")),
        (True, Fraction(1, 5), Decimal("3")),
        (12, Fraction(-1, 5), Decimal("3")),
        (12, Fraction(1, 1), Decimal("3")),
        (12, Fraction(1, 5), Decimal("-1")),
        (12, Fraction(1, 5), Decimal("NaN")),
    ),
)
def test_window_budget_rejects_invalid_policy_values(
    initial_image_budget, overlap_fraction, max_overlap_seconds
):
    with pytest.raises((TypeError, ValueError)):
        Pass1WindowBudget(
            initial_image_budget=initial_image_budget,
            overlap_fraction=overlap_fraction,
            max_overlap_seconds=max_overlap_seconds,
        )



def test_serialized_plan_persists_explicit_windows_and_restores_without_movie_scan():
    schedule = SelectionSchedule(
        time_range=TimeRange(Decimal("0.1"), Decimal("123.4")),
        rate=SelectionRate(frames=3, seconds=2),
        origin_seconds=Fraction(1, 10),
    )
    original = derive_pass1_window_plan(schedule)
    saved = serialize_pass1_window_plan(original)

    assert len(saved["windows"]) == len(original.windows)
    assert saved["windows"][0]["analysis_range"]["start_seconds"] == "0.1"
    assert saved["windows"][0]["selection_indices"] == list(
        original.windows[0].selection_indices
    )
    assert restore_pass1_window_plan(saved) == original


def test_restored_plan_rejects_modified_persisted_window_boundaries():
    schedule = SelectionSchedule(
        time_range=TimeRange(Decimal(0), Decimal(100)),
        rate=SelectionRate(frames=1, seconds=1),
    )
    saved = serialize_pass1_window_plan(derive_pass1_window_plan(schedule))
    saved["windows"][0]["analysis_range"]["end_seconds"] = "999"

    with pytest.raises(ValueError):
        restore_pass1_window_plan(saved)
