from decimal import Decimal
from fractions import Fraction

import pytest

from aeyes.analysis.selection_planner import SelectionRate, SelectionSchedule
from aeyes.analysis.window_budget import (
    Pass1ImageBudget,
    derive_non_overlapping_pass1_window_plan,
)
from aeyes.video.timestamps import TimeRange


def make_schedule(end: str, rate: SelectionRate) -> SelectionSchedule:
    return SelectionSchedule(
        time_range=TimeRange(Decimal(0), Decimal(end)),
        rate=rate,
    )


def test_default_image_budget_reserves_follow_up_within_total_bucket():
    budget = Pass1ImageBudget()

    assert budget.image_bucket_size == 16
    assert budget.follow_up_reserve == 4
    assert budget.initial_assessment_capacity == 12
    assert budget.to_dict() == {
        "policy_version": 2,
        "image_bucket_size": 16,
        "follow_up_reserve": 4,
        "initial_assessment_capacity": 12,
    }


def test_image_budget_derives_window_span_from_selection_rate():
    budget = Pass1ImageBudget(image_bucket_size=16, follow_up_reserve=4)

    assert budget.window_span(SelectionRate(frames=12, seconds=15)) == Decimal(15)
    assert budget.window_span(SelectionRate(frames=1, seconds=1)) == Decimal(12)
    assert budget.window_span(SelectionRate(frames=2, seconds=1)) == Decimal(6)


def test_image_budget_round_trip_preserves_capacity_and_reserve():
    budget = Pass1ImageBudget(image_bucket_size=20, follow_up_reserve=4)

    assert Pass1ImageBudget.from_dict(budget.to_dict()) == budget


@pytest.mark.parametrize(
    ("bucket", "reserve"),
    ((0, 0), (16, 16), (16, -1), (True, 2), (16, 2.5)),
)
def test_image_budget_rejects_invalid_values(bucket, reserve):
    with pytest.raises((TypeError, ValueError)):
        Pass1ImageBudget(image_bucket_size=bucket, follow_up_reserve=reserve)


def test_non_overlapping_plan_derives_fifteen_second_windows_for_12_of_16_images():
    schedule = make_schedule("45", SelectionRate(frames=12, seconds=15))
    budget = Pass1ImageBudget(image_bucket_size=16, follow_up_reserve=4)

    plan = derive_non_overlapping_pass1_window_plan(schedule, budget=budget)

    assert plan.window_seconds == Decimal(15)
    assert plan.overlap_seconds == Decimal(0)
    assert [
        (window.analysis_range.start, window.analysis_range.end)
        for window in plan.windows
    ] == [
        (Decimal(0), Decimal(15)),
        (Decimal(15), Decimal(30)),
        (Decimal(30), Decimal(45)),
    ]
    assert all(window.analysis_range == window.primary_range for window in plan.windows)
    assert [window.selection_indices for window in plan.windows] == [
        tuple(range(12)),
        tuple(range(12, 24)),
        tuple(range(24, 36)),
    ]


def test_non_overlapping_plan_assigns_every_timestamp_once_without_duplicates():
    schedule = make_schedule("31", SelectionRate(frames=2, seconds=1))
    budget = Pass1ImageBudget(image_bucket_size=16, follow_up_reserve=4)

    plan = derive_non_overlapping_pass1_window_plan(schedule, budget=budget)

    indices = tuple(
        selection_index
        for window in plan.windows
        for selection_index in window.selection_indices
    )
    timestamps = tuple(
        timestamp
        for window in plan.windows
        for timestamp in window.target_timestamps
    )

    assert indices == tuple(range(schedule.first_index, schedule.stop_index))
    assert len(indices) == len(set(indices))
    assert len(timestamps) == len(set(timestamps))
    assert all(len(window.selection_indices) <= budget.initial_assessment_capacity for window in plan.windows)


def test_fractional_selection_rate_uses_exact_capacity_before_boundary_rounding():
    budget = Pass1ImageBudget(image_bucket_size=16, follow_up_reserve=4)

    assert budget.window_span(SelectionRate(frames=10, seconds=12)) == Decimal("14.4")
    assert Fraction(budget.window_span(SelectionRate(frames=10, seconds=12))) == Fraction(72, 5)


def test_non_overlapping_plan_round_trip_preserves_policy_and_exact_windows():
    from aeyes.analysis.window_budget import (
        restore_non_overlapping_pass1_window_plan,
        serialize_non_overlapping_pass1_window_plan,
    )

    schedule = make_schedule("45", SelectionRate(frames=12, seconds=15))
    budget = Pass1ImageBudget(image_bucket_size=20, follow_up_reserve=4)
    plan = derive_non_overlapping_pass1_window_plan(schedule, budget=budget)

    serialized = serialize_non_overlapping_pass1_window_plan(plan, budget=budget)
    restored_plan, restored_budget = restore_non_overlapping_pass1_window_plan(serialized)

    assert restored_plan == plan
    assert restored_budget == budget


def test_non_overlapping_plan_restore_rejects_policy_mismatch():
    from aeyes.analysis.window_budget import (
        restore_non_overlapping_pass1_window_plan,
        serialize_non_overlapping_pass1_window_plan,
    )

    schedule = make_schedule("45", SelectionRate(frames=12, seconds=15))
    plan = derive_non_overlapping_pass1_window_plan(schedule)
    serialized = serialize_non_overlapping_pass1_window_plan(plan)
    serialized["image_budget"]["follow_up_reserve"] = 3

    with pytest.raises(ValueError, match="capacity|policy"):
        restore_non_overlapping_pass1_window_plan(serialized)


def test_non_overlapping_plan_restore_rejects_legacy_schema():
    from aeyes.analysis.window_budget import restore_non_overlapping_pass1_window_plan

    with pytest.raises(ValueError, match="schema version"):
        restore_non_overlapping_pass1_window_plan({"schema_version": 1})
