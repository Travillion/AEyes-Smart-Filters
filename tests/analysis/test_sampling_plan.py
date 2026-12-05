from decimal import Decimal
from fractions import Fraction

import pytest

from aeyes.analysis.sampling_plan import (
    FrameKey,
    plan_initial_frame_transfer,
    select_evenly_spaced_indices,
)
from aeyes.analysis.windows import AnalysisWindow, iter_analysis_windows
from aeyes.video.sampler import SampledFrameMetadata
from aeyes.video.timestamps import TimeRange


def make_frame(index: int, timestamp: Decimal | str) -> SampledFrameMetadata:
    value = timestamp if isinstance(timestamp, Decimal) else Decimal(timestamp)
    return SampledFrameMetadata(
        index=index,
        requested_timestamp=value,
        timestamp=value,
        pts=index,
        time_base=Fraction(1, 6),
        width=640,
        height=360,
    )


def make_window(index: int, start: str, end: str, frames) -> AnalysisWindow:
    return AnalysisWindow(
        index=index,
        time_range=TimeRange(Decimal(start), Decimal(end)),
        frames=tuple(frames),
    )


def test_even_selection_indices_match_existing_endpoint_preserving_rule():
    assert select_evenly_spaced_indices(90, 12) == (
        0, 8, 16, 24, 32, 40, 48, 56, 64, 72, 80, 89
    )
    assert select_evenly_spaced_indices(12, 12) == tuple(range(12))
    assert select_evenly_spaced_indices(3, 12) == (0, 1, 2)
    assert select_evenly_spaced_indices(0, 12) == ()


@pytest.mark.parametrize(
    ("frame_count", "budget"),
    [(-1, 12), (2, 1), (2, 0), (True, 12), (12, True)],
)
def test_even_selection_rejects_invalid_counts_and_budgets(frame_count, budget):
    with pytest.raises(ValueError):
        select_evenly_spaced_indices(frame_count, budget)


def test_plan_matches_current_selection_for_real_window_membership():
    candidates = [
        make_frame(index, Decimal(index) / Decimal(6))
        for index in range(180)
    ]
    windows = tuple(
        iter_analysis_windows(
            candidates,
            movie_duration=30,
            window_seconds=15,
            overlap_seconds=3,
        )
    )

    plan = plan_initial_frame_transfer(windows, image_budget=12)

    assert [len(window.frames) for window in windows] == [90, 90, 36]
    for source_window, planned_window in zip(windows, plan.windows):
        ordered = tuple(sorted(source_window.frames, key=lambda frame: frame.timestamp))
        expected_indices = select_evenly_spaced_indices(len(ordered), 12)
        expected_keys = tuple(
            FrameKey(ordered[index].pts, ordered[index].time_base)
            for index in expected_indices
        )
        assert planned_window.window_index == source_window.index
        assert planned_window.frame_keys == expected_keys
        for planned_key in planned_window.frame_keys:
            planned_frame = next(frame for frame in plan.frames if frame.key == planned_key)
            source_frame = next(
                frame for frame in ordered if FrameKey(frame.pts, frame.time_base) == planned_key
            )
            assert planned_frame.requested_timestamp == source_frame.requested_timestamp

    assert plan.schedule.strategy == "selective_window_initial"
    assert len(plan.schedule.targets) == len(plan.frames)
    assert plan.schedule.targets == tuple(
        Fraction(frame.timestamp) for frame in plan.frames
    )
    assert [frame.timestamp for frame in plan.frames] == sorted(
        frame.timestamp for frame in plan.frames
    )


def test_shared_overlap_frames_are_transferred_once_but_routed_to_both_windows():
    shared = [make_frame(index, str(index)) for index in range(8, 12)]
    first_frames = [make_frame(index, str(index)) for index in range(8)] + shared
    second_frames = shared + [make_frame(index, str(index)) for index in range(12, 20)]
    windows = (
        make_window(0, "0", "12", first_frames),
        make_window(1, "8", "20", second_frames),
    )

    plan = plan_initial_frame_transfer(windows, image_budget=12)

    assert len(plan.frames) == 20
    assert len(plan.schedule.targets) == 20
    first_keys = plan.windows[0].frame_keys
    second_keys = plan.windows[1].frame_keys
    shared_keys = set(first_keys).intersection(second_keys)
    assert len(shared_keys) == 4
    assert all(sum(frame.key == key for frame in plan.frames) == 1 for key in shared_keys)


def test_plan_rejects_empty_windows_and_empty_selection():
    with pytest.raises(ValueError, match="At least one analysis window"):
        plan_initial_frame_transfer([], image_budget=12)

    empty_window = make_window(0, "0", "15", [])
    with pytest.raises(ValueError, match="No initial frames"):
        plan_initial_frame_transfer([empty_window], image_budget=12)


def test_plan_rejects_distinct_frames_with_the_same_timestamp():
    frames = [make_frame(1, "1.0"), make_frame(2, "1.0")]
    window = make_window(0, "0", "2", frames)

    with pytest.raises(ValueError, match="Distinct selected source frames share a timestamp"):
        plan_initial_frame_transfer([window], image_budget=12)


def test_plan_rejects_duplicate_window_indices():
    first = make_window(0, "0", "2", [make_frame(0, "0")])
    second = make_window(0, "2", "4", [make_frame(12, "2")])

    with pytest.raises(ValueError, match="Duplicate analysis window index"):
        plan_initial_frame_transfer([first, second], image_budget=12)
