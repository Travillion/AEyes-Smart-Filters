from decimal import Decimal
from fractions import Fraction

import numpy as np
import pytest

from aeyes.analysis.windows import iter_analysis_windows
from aeyes.video.sampler import SampledFrame


def make_frame(index: int, timestamp: str) -> SampledFrame:
    return SampledFrame(
        index=index,
        requested_timestamp=Decimal(timestamp),
        timestamp=Decimal(timestamp),
        pts=index,
        time_base=Fraction(1, 1000),
        width=2,
        height=2,
        image=np.zeros((2, 2, 3), dtype=np.uint8),
    )


def test_windows_cover_movie_with_configured_overlap():
    frames = [make_frame(index, str(index * 3)) for index in range(10)]

    windows = list(
        iter_analysis_windows(
            frames,
            movie_duration=30,
            window_seconds=15,
            overlap_seconds=3,
        )
    )

    assert [window.time_range for window in windows] == [
        pytest.approx(windows[0].time_range),
        pytest.approx(windows[1].time_range),
        pytest.approx(windows[2].time_range),
    ]
    assert [(window.start, window.end) for window in windows] == [
        (Decimal(0), Decimal(15)),
        (Decimal(12), Decimal(27)),
        (Decimal(24), Decimal(30)),
    ]
    assert [[frame.timestamp for frame in window.frames] for window in windows] == [
        [Decimal("0"), Decimal("3"), Decimal("6"), Decimal("9"), Decimal("12")],
        [Decimal("12"), Decimal("15"), Decimal("18"), Decimal("21"), Decimal("24")],
        [Decimal("24"), Decimal("27")],
    ]


def test_frames_in_overlap_are_reused_not_copied():
    frames = [make_frame(index, str(index * 3)) for index in range(7)]

    windows = list(
        iter_analysis_windows(
            frames,
            movie_duration=24,
            window_seconds=15,
            overlap_seconds=3,
        )
    )

    first_overlap_frame = windows[0].frames[-1]
    second_overlap_frame = windows[1].frames[0]

    assert first_overlap_frame is second_overlap_frame
    assert first_overlap_frame.image is second_overlap_frame.image


def test_short_movie_produces_one_clamped_window():
    frames = [make_frame(0, "0"), make_frame(1, "3")]

    windows = list(iter_analysis_windows(frames, movie_duration=5))

    assert len(windows) == 1
    assert windows[0].time_range.start == Decimal(0)
    assert windows[0].time_range.end == Decimal(5)
    assert windows[0].frames == tuple(frames)


def test_empty_frame_stream_still_describes_movie_windows():
    windows = list(iter_analysis_windows([], movie_duration=30))

    assert [(window.start, window.end) for window in windows] == [
        (Decimal(0), Decimal(15)),
        (Decimal(12), Decimal(27)),
        (Decimal(24), Decimal(30)),
    ]
    assert all(not window.frames for window in windows)


def test_frames_at_window_end_are_excluded_from_that_window():
    frames = [make_frame(0, "0"), make_frame(1, "15"), make_frame(2, "27")]

    windows = list(
        iter_analysis_windows(
            frames,
            movie_duration=30,
            window_seconds=15,
            overlap_seconds=3,
        )
    )

    assert [frame.timestamp for frame in windows[0].frames] == [Decimal("0")]
    assert [frame.timestamp for frame in windows[1].frames] == [Decimal("15")]
    assert [frame.timestamp for frame in windows[2].frames] == [Decimal("27")]


@pytest.mark.parametrize(
    ("duration", "window", "overlap", "message"),
    [
        (0, 15, 3, "Movie duration must be positive"),
        (30, 0, 0, "Window duration must be positive"),
        (30, 15, 15, "Window overlap must be less"),
        (30, 15, 16, "Window overlap must be less"),
    ],
)
def test_invalid_window_configuration_is_rejected(duration, window, overlap, message):
    with pytest.raises(ValueError, match=message):
        list(
            iter_analysis_windows(
                [],
                movie_duration=duration,
                window_seconds=window,
                overlap_seconds=overlap,
            )
        )


def test_out_of_order_frames_are_rejected():
    frames = [make_frame(0, "3"), make_frame(1, "2")]

    with pytest.raises(ValueError, match="ordered by timestamp"):
        list(iter_analysis_windows(frames, movie_duration=10))
