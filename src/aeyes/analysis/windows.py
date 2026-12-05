from __future__ import annotations

from collections import deque
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from decimal import Decimal
from typing import Generic, Protocol, TypeVar

from aeyes.video.timestamps import TimeRange, parse_timestamp

DEFAULT_WINDOW_SECONDS = Decimal("15")
DEFAULT_OVERLAP_SECONDS = Decimal("3")

class TimestampedFrame(Protocol):
    """Minimal frame contract required for window grouping."""

    timestamp: Decimal


FrameT = TypeVar("FrameT", bound=TimestampedFrame)


@dataclass(frozen=True)
class AnalysisWindow(Generic[FrameT]):
    """A time-bounded group of sampled frames for one analysis request."""

    index: int
    time_range: TimeRange
    frames: tuple[FrameT, ...]

    @property
    def start(self) -> Decimal:
        """Start of this window on the movie timeline."""
        return self.time_range.start

    @property
    def end(self) -> Decimal:
        """End of this window on the movie timeline."""
        return self.time_range.end


def iter_analysis_windows(
    frames: Iterable[FrameT],
    movie_duration: str | float | Decimal,
    window_seconds: str | float | Decimal = DEFAULT_WINDOW_SECONDS,
    overlap_seconds: str | float | Decimal = DEFAULT_OVERLAP_SECONDS,
    *,
    start_seconds: str | float | Decimal = Decimal(0),
    end_seconds: str | float | Decimal | None = None,
) -> Iterator[AnalysisWindow[FrameT]]:
    """
    Group timestamped samples into fixed-duration, overlapping windows.

    Windows use half-open time ranges and retain their original movie
    timestamps. Optional start/end bounds select a portion of the movie
    without rebasing timestamps to zero. Frames in overlaps are shared by
    neighboring windows; frame objects are shared without copying pixel data.

    The input must be ordered by actual movie timestamp. Frames are consumed
    incrementally and older frames are released once no later window needs
    them, keeping the working set bounded to approximately one window.
    """
    duration = parse_timestamp(movie_duration)
    window_size = parse_timestamp(window_seconds)
    overlap = parse_timestamp(overlap_seconds)
    range_start = parse_timestamp(start_seconds)
    range_end = duration if end_seconds is None else parse_timestamp(end_seconds)

    if duration <= 0:
        raise ValueError("Movie duration must be positive.")
    if window_size <= 0:
        raise ValueError("Window duration must be positive.")
    if overlap < 0 or overlap >= window_size:
        raise ValueError("Window overlap must be non-negative and less than the window duration.")
    if range_start >= duration:
        raise ValueError("Range start must be before the end of the movie.")
    if range_end > duration:
        raise ValueError("Range end cannot exceed movie duration.")
    if range_end <= range_start:
        raise ValueError("Range end must be greater than range start.")

    stride = window_size - overlap
    source = iter(frames)
    pending: deque[FrameT] = deque()
    next_frame = next(source, None)
    previous_timestamp: Decimal | None = None

    def validate_order(frame: FrameT) -> None:
        nonlocal previous_timestamp
        timestamp = frame.timestamp
        if not timestamp.is_finite() or timestamp < 0:
            raise ValueError("Sampled frame timestamps must be finite and non-negative.")
        if previous_timestamp is not None and timestamp < previous_timestamp:
            raise ValueError("Sampled frames must be ordered by timestamp.")
        previous_timestamp = timestamp

    index = 0
    start = range_start

    while start < range_end:
        end = min(start + window_size, range_end)

        while next_frame is not None:
            validate_order(next_frame)
            if next_frame.timestamp >= end:
                break
            if next_frame.timestamp >= start:
                pending.append(next_frame)
            next_frame = next(source, None)

        yield AnalysisWindow(
            index=index,
            time_range=TimeRange(start, end),
            frames=tuple(pending),
        )

        # The current window already owns the tail when it reaches the
        # selected range end. Do not create a successor solely because the
        # stride is shorter than the window duration.
        if end >= range_end:
            break

        index += 1
        start += stride

        while pending and pending[0].timestamp < start:
            pending.popleft()

    # Frames at or beyond range_end are outside every selected window.
