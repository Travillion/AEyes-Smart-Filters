from decimal import Decimal
from fractions import Fraction

import pytest

from aeyes.analysis.selection_planner import (
    SelectionRate,
    SelectionSchedule,
    plan_selection_windows,
)
from aeyes.video.timestamps import TimeRange


def test_selection_rate_normalizes_integer_ratio():
    rate = SelectionRate(frames=10, seconds=12)

    assert rate == SelectionRate(frames=5, seconds=6)
    assert str(rate) == "5:6"
    assert rate.interval == Fraction(6, 5)
    assert rate.frames_per_second == Fraction(5, 6)


@pytest.mark.parametrize(
    ("frames", "seconds"),
    ((0, 1), (1, 0), (-1, 2), (2, -1), (True, 1), (1, False), (1.5, 2)),
)
def test_selection_rate_rejects_invalid_components(frames, seconds):
    with pytest.raises(ValueError):
        SelectionRate(frames=frames, seconds=seconds)


def test_selection_schedule_uses_exact_globally_anchored_ratio():
    schedule = SelectionSchedule(
        time_range=TimeRange(Decimal("0"), Decimal("12")),
        rate=SelectionRate(frames=10, seconds=12),
    )

    assert schedule.selection_count == 10
    assert schedule.timestamps == tuple(
        Fraction(index * 6, 5) for index in range(10)
    )
    assert schedule.timestamp_at(9) == Fraction(54, 5)


def test_selection_schedule_subrange_keeps_global_cadence_phase():
    schedule = SelectionSchedule(
        time_range=TimeRange(Decimal("0"), Decimal("10")),
        rate=SelectionRate(frames=1, seconds=1),
    )

    subrange = TimeRange(Decimal("1.2"), Decimal("3.2"))

    assert schedule.indices_in(subrange) == (2, 3)
    assert schedule.timestamps_in(subrange) == (Fraction(2), Fraction(3))


def test_selection_schedule_serialization_reconstructs_identical_cadence():
    original = SelectionSchedule(
        time_range=TimeRange(Decimal("0"), Decimal("20")),
        rate=SelectionRate(frames=10, seconds=12),
        origin_seconds=Fraction(1, 10),
    )

    restored = SelectionSchedule.from_dict(original.to_dict())

    assert restored == original
    assert restored.timestamps == original.timestamps


def test_selection_schedule_rejects_unsupported_serialization_version():
    schedule = SelectionSchedule(
        time_range=TimeRange(Decimal("0"), Decimal("5")),
        rate=SelectionRate(frames=1, seconds=1),
    )
    record = schedule.to_dict()
    record["algorithm_version"] = 999

    with pytest.raises(ValueError, match="algorithm version"):
        SelectionSchedule.from_dict(record)


def test_window_plan_uses_half_open_primary_ownership_and_overlap():
    schedule = SelectionSchedule(
        time_range=TimeRange(Decimal("0"), Decimal("30")),
        rate=SelectionRate(frames=1, seconds=1),
    )

    plan = plan_selection_windows(
        schedule,
        window_seconds=Decimal("15"),
        overlap_seconds=Decimal("3"),
    )

    assert [
        (window.analysis_range.start, window.analysis_range.end)
        for window in plan.windows
    ] == [
        (Decimal("0"), Decimal("15")),
        (Decimal("12"), Decimal("27")),
        (Decimal("24"), Decimal("30")),
    ]
    assert [
        (window.primary_range.start, window.primary_range.end)
        for window in plan.windows
    ] == [
        (Decimal("0"), Decimal("12")),
        (Decimal("12"), Decimal("24")),
        (Decimal("24"), Decimal("30")),
    ]
    assert [window.selection_indices for window in plan.windows] == [
        tuple(range(0, 12)),
        tuple(range(12, 24)),
        tuple(range(24, 30)),
    ]
    assert plan.target_count == 30


def test_window_plan_preserves_fractional_selection_boundaries_without_drift():
    schedule = SelectionSchedule(
        time_range=TimeRange(Decimal("0"), Decimal("24")),
        rate=SelectionRate(frames=10, seconds=12),
    )

    plan = plan_selection_windows(
        schedule,
        window_seconds=Decimal("10"),
        overlap_seconds=Decimal("2"),
    )

    assert [window.selection_indices for window in plan.windows] == [
        tuple(range(0, 7)),
        tuple(range(7, 14)),
        tuple(range(14, 20)),
    ]
    assert [
        window.target_timestamps[-1]
        for window in plan.windows
    ] == [
        Fraction(36, 5),
        Fraction(93, 5),
        Fraction(114, 5),
    ]
    flattened = tuple(
        index
        for window in plan.windows
        for index in window.selection_indices
    )
    assert flattened == tuple(range(schedule.first_index, schedule.stop_index))


def test_selection_exactly_on_window_boundary_belongs_to_successor():
    schedule = SelectionSchedule(
        time_range=TimeRange(Decimal("0"), Decimal("24")),
        rate=SelectionRate(frames=1, seconds=1),
    )

    plan = plan_selection_windows(
        schedule,
        window_seconds=Decimal("15"),
        overlap_seconds=Decimal("3"),
    )

    assert 12 not in plan.windows[0].selection_indices
    assert 12 in plan.windows[1].selection_indices


@pytest.mark.parametrize(
    ("window_seconds", "overlap_seconds"),
    ((0, 0), (10, -1), (10, 10), (10, 11)),
)
def test_window_planner_rejects_invalid_window_configuration(
    window_seconds, overlap_seconds
):
    schedule = SelectionSchedule(
        time_range=TimeRange(Decimal("0"), Decimal("30")),
        rate=SelectionRate(frames=1, seconds=1),
    )

    with pytest.raises(ValueError):
        plan_selection_windows(
            schedule,
            window_seconds=window_seconds,
            overlap_seconds=overlap_seconds,
        )
