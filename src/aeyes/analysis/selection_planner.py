from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from fractions import Fraction
from math import ceil, gcd
from typing import Any

from aeyes.video.timestamps import TimeRange, parse_timestamp

SELECTION_SCHEDULE_ALGORITHM_VERSION = 1


@dataclass(frozen=True)
class SelectionRate:
    """Canonical target-selection frequency expressed as frames per seconds."""

    frames: int
    seconds: int

    def __post_init__(self) -> None:
        if (
            isinstance(self.frames, bool)
            or not isinstance(self.frames, int)
            or self.frames <= 0
        ):
            raise ValueError("Selection-rate frames must be a positive integer.")
        if (
            isinstance(self.seconds, bool)
            or not isinstance(self.seconds, int)
            or self.seconds <= 0
        ):
            raise ValueError("Selection-rate seconds must be a positive integer.")

        divisor = gcd(self.frames, self.seconds)
        object.__setattr__(self, "frames", self.frames // divisor)
        object.__setattr__(self, "seconds", self.seconds // divisor)

    @property
    def interval(self) -> Fraction:
        """Exact elapsed movie time between consecutive target selections."""
        return Fraction(self.seconds, self.frames)

    @property
    def frames_per_second(self) -> Fraction:
        """Exact FPS equivalent, primarily for display and diagnostics."""
        return Fraction(self.frames, self.seconds)

    def __str__(self) -> str:
        return f"{self.frames}:{self.seconds}"

    def to_dict(self) -> dict[str, int]:
        """Serialize the normalized ratio without floating-point conversion."""
        return {"frames": self.frames, "seconds": self.seconds}

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> SelectionRate:
        if not isinstance(value, dict) or set(value) != {"frames", "seconds"}:
            raise ValueError(
                "Serialized selection rate must contain frames and seconds."
            )
        return cls(frames=value["frames"], seconds=value["seconds"])


def _as_fraction(value: Fraction | Decimal | int) -> Fraction:
    if isinstance(value, bool) or isinstance(value, float):
        raise TypeError("Selection schedule times must not use booleans or floats.")
    if isinstance(value, Decimal) and not value.is_finite():
        raise ValueError("Selection schedule times must be finite.")
    try:
        return Fraction(value)
    except (TypeError, ValueError, ZeroDivisionError) as exc:
        raise ValueError("Invalid rational selection schedule time.") from exc


@dataclass(frozen=True)
class SelectionSchedule:
    """Reproducible, globally anchored target timestamps for an analysis range.

    Selection index n always maps to origin + n * rate.interval. Window
    boundaries partition this global cadence; they never restart it.
    """

    time_range: TimeRange
    rate: SelectionRate
    origin_seconds: Fraction = Fraction(0)

    def __post_init__(self) -> None:
        if not isinstance(self.time_range, TimeRange):
            raise TypeError("Selection schedule time_range must be a TimeRange.")
        if not isinstance(self.rate, SelectionRate):
            raise TypeError("Selection schedule rate must be a SelectionRate.")
        start = self.time_range.start
        end = self.time_range.end
        if not start.is_finite() or not end.is_finite() or end <= start:
            raise ValueError("Selection schedule range must be finite and non-empty.")
        origin = _as_fraction(self.origin_seconds)
        if origin < 0:
            raise ValueError("Selection schedule origin cannot be negative.")
        object.__setattr__(self, "origin_seconds", origin)

    @property
    def first_index(self) -> int:
        """First global cadence index inside the schedule's half-open range."""
        return self._first_index_in(self.time_range)

    @property
    def stop_index(self) -> int:
        """Exclusive global cadence index at the schedule range end."""
        return self._stop_index_in(self.time_range)

    @property
    def selection_count(self) -> int:
        return max(0, self.stop_index - self.first_index)

    @property
    def timestamps(self) -> tuple[Fraction, ...]:
        return tuple(
            self.timestamp_at(index)
            for index in range(self.first_index, self.stop_index)
        )

    def timestamp_at(self, index: int) -> Fraction:
        if isinstance(index, bool) or not isinstance(index, int):
            raise TypeError("Selection index must be an integer.")
        return self.origin_seconds + index * self.rate.interval

    def indices_in(self, time_range: TimeRange) -> tuple[int, ...]:
        """Return global cadence indexes owned by a contained half-open range."""
        if not isinstance(time_range, TimeRange):
            raise TypeError("Selection subrange must be a TimeRange.")
        if (
            time_range.start < self.time_range.start
            or time_range.end > self.time_range.end
        ):
            raise ValueError("Selection subrange must be inside the schedule range.")
        first = self._first_index_in(time_range)
        stop = self._stop_index_in(time_range)
        return tuple(range(first, stop))

    def timestamps_in(self, time_range: TimeRange) -> tuple[Fraction, ...]:
        return tuple(self.timestamp_at(index) for index in self.indices_in(time_range))

    def _first_index_in(self, time_range: TimeRange) -> int:
        offset = (Fraction(time_range.start) - self.origin_seconds) / self.rate.interval
        return ceil(offset)

    def _stop_index_in(self, time_range: TimeRange) -> int:
        offset = (Fraction(time_range.end) - self.origin_seconds) / self.rate.interval
        return ceil(offset)

    def to_dict(self) -> dict[str, Any]:
        """Persist enough exact information to regenerate the same schedule."""
        return {
            "algorithm_version": SELECTION_SCHEDULE_ALGORITHM_VERSION,
            "rate": self.rate.to_dict(),
            "origin": {
                "numerator": self.origin_seconds.numerator,
                "denominator": self.origin_seconds.denominator,
            },
            "time_range": {
                "start_seconds": str(self.time_range.start),
                "end_seconds": str(self.time_range.end),
            },
        }

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> SelectionSchedule:
        if not isinstance(value, dict):
            raise TypeError("Serialized selection schedule must be an object.")
        if value.get("algorithm_version") != SELECTION_SCHEDULE_ALGORITHM_VERSION:
            raise ValueError("Unsupported selection schedule algorithm version.")
        try:
            rate = SelectionRate.from_dict(value["rate"])
            origin_data = value["origin"]
            if (
                not isinstance(origin_data, dict)
                or set(origin_data) != {"numerator", "denominator"}
            ):
                raise ValueError("Serialized selection origin is invalid.")
            origin = Fraction(
                origin_data["numerator"],
                origin_data["denominator"],
            )
            range_data = value["time_range"]
            time_range = TimeRange(
                Decimal(range_data["start_seconds"]),
                Decimal(range_data["end_seconds"]),
            )
        except (KeyError, TypeError, ValueError, ZeroDivisionError) as exc:
            raise ValueError(f"Invalid serialized selection schedule: {exc}") from exc
        return cls(time_range=time_range, rate=rate, origin_seconds=origin)


@dataclass(frozen=True)
class PlannedSelectionWindow:
    """One analysis window and its non-overlapping target-ownership region."""

    index: int
    analysis_range: TimeRange
    primary_range: TimeRange
    selection_indices: tuple[int, ...]
    target_timestamps: tuple[Fraction, ...]

    def __post_init__(self) -> None:
        if (
            isinstance(self.index, bool)
            or not isinstance(self.index, int)
            or self.index < 0
        ):
            raise ValueError("Planned window index must be a non-negative integer.")
        if self.primary_range.start != self.analysis_range.start:
            raise ValueError(
                "Primary ownership must begin at the analysis-window start."
            )
        if self.primary_range.end > self.analysis_range.end:
            raise ValueError(
                "Primary ownership cannot extend beyond the analysis window."
            )
        if len(self.selection_indices) != len(self.target_timestamps):
            raise ValueError("Selection indexes and target timestamps must align.")
        if any(
            left >= right
            for left, right in zip(self.selection_indices, self.selection_indices[1:])
        ):
            raise ValueError("Window selection indexes must be strictly increasing.")
        if any(
            not (
                Fraction(self.primary_range.start)
                <= timestamp
                < Fraction(self.primary_range.end)
            )
            for timestamp in self.target_timestamps
        ):
            raise ValueError(
                "Window targets must belong to its half-open primary region."
            )


@dataclass(frozen=True)
class SelectionWindowPlan:
    """Deterministic window layout and target assignment for one movie range."""

    schedule: SelectionSchedule
    window_seconds: Decimal
    overlap_seconds: Decimal
    windows: tuple[PlannedSelectionWindow, ...]

    @property
    def target_count(self) -> int:
        return sum(len(window.selection_indices) for window in self.windows)


def plan_selection_windows(
    schedule: SelectionSchedule,
    *,
    window_seconds: str | int | Decimal,
    overlap_seconds: str | int | Decimal,
) -> SelectionWindowPlan:
    """Partition a selection schedule into overlapping analysis windows.

    Each window analyzes [start, start + window_seconds). Its primary ownership
    region ends at the next window's start (the stride boundary). Thus overlap
    frames can provide context to the preceding window but are targets only in
    the window that owns their timestamps.
    """
    if not isinstance(schedule, SelectionSchedule):
        raise TypeError("schedule must be a SelectionSchedule.")

    window_size = parse_timestamp(window_seconds)
    overlap = parse_timestamp(overlap_seconds)
    if window_size <= 0:
        raise ValueError("Window duration must be positive.")
    if overlap < 0 or overlap >= window_size:
        raise ValueError(
            "Window overlap must be non-negative and less than window duration."
        )

    stride = window_size - overlap
    range_start = schedule.time_range.start
    range_end = schedule.time_range.end
    planned: list[PlannedSelectionWindow] = []
    start = range_start

    while start < range_end:
        analysis_end = min(start + window_size, range_end)
        primary_end = min(start + stride, range_end)
        analysis_range = TimeRange(start, analysis_end)
        primary_range = TimeRange(start, primary_end)
        indices = schedule.indices_in(primary_range)
        timestamps = tuple(schedule.timestamp_at(index) for index in indices)
        planned.append(
            PlannedSelectionWindow(
                index=len(planned),
                analysis_range=analysis_range,
                primary_range=primary_range,
                selection_indices=indices,
                target_timestamps=timestamps,
            )
        )
        if primary_end >= range_end:
            break
        start = primary_end

    return SelectionWindowPlan(
        schedule=schedule,
        window_seconds=window_size,
        overlap_seconds=overlap,
        windows=tuple(planned),
    )
