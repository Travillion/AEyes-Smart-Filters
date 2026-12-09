from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from fractions import Fraction
from math import ceil, gcd
from typing import Any

from aeyes.video.timestamps import TimeRange, parse_timestamp

SELECTION_SCHEDULE_ALGORITHM_VERSION = 1
SELECTION_WINDOW_PLAN_ALGORITHM_VERSION = 1


def _as_fraction(value: Fraction | Decimal | int) -> Fraction:
    if isinstance(value, bool) or isinstance(value, float):
        raise TypeError("Selection schedule times must not use booleans or floats.")
    if isinstance(value, Decimal) and not value.is_finite():
        raise ValueError("Selection schedule times must be finite.")
    try:
        return Fraction(value)
    except (TypeError, ValueError, ZeroDivisionError) as exc:
        raise ValueError("Invalid rational selection schedule time.") from exc


def _fraction_to_decimal(value: Fraction) -> Decimal:
    """Convert a terminating rational to Decimal without context rounding."""
    denominator = value.denominator
    twos = fives = 0
    while denominator % 2 == 0:
        denominator //= 2
        twos += 1
    while denominator % 5 == 0:
        denominator //= 5
        fives += 1
    if denominator != 1:
        raise ValueError("Window boundaries must have finite decimal representations.")
    scale = max(twos, fives)
    scaled = value.numerator * (2 ** (scale - twos)) * (5 ** (scale - fives))
    return Decimal(f"{scaled}e-{scale}") if scale else Decimal(scaled)


def _parse_serialized_decimal(value: Any, name: str) -> Decimal:
    if not isinstance(value, str):
        raise TypeError(f"Serialized {name} must be a decimal string.")
    try:
        return Decimal(value)
    except InvalidOperation as exc:
        raise ValueError(f"Serialized {name} is not a valid Decimal.") from exc


def _parse_exact_seconds(value: str | int | Decimal, name: str) -> Decimal:
    if isinstance(value, (bool, float)):
        raise TypeError(f"{name} must not be a boolean or float.")
    try:
        return parse_timestamp(value)
    except (TypeError, ValueError, InvalidOperation) as exc:
        raise ValueError(f"Invalid {name}: {value!r}") from exc


@dataclass(frozen=True)
class SelectionRate:
    """Canonical target-selection frequency expressed as frames per seconds."""

    frames: int
    seconds: int

    def __post_init__(self) -> None:
        if isinstance(self.frames, bool) or not isinstance(self.frames, int) or self.frames <= 0:
            raise ValueError("Selection-rate frames must be a positive integer.")
        if isinstance(self.seconds, bool) or not isinstance(self.seconds, int) or self.seconds <= 0:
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
            raise ValueError("Serialized selection rate must contain frames and seconds.")
        return cls(frames=value["frames"], seconds=value["seconds"])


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
        if not isinstance(start, Decimal) or not isinstance(end, Decimal):
            raise TypeError("Selection schedule range bounds must be Decimals.")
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
        return tuple(self.timestamp_at(index) for index in range(self.first_index, self.stop_index))

    def timestamp_at(self, index: int) -> Fraction:
        if isinstance(index, bool) or not isinstance(index, int):
            raise TypeError("Selection index must be an integer.")
        return self.origin_seconds + index * self.rate.interval

    def indices_in(self, time_range: TimeRange) -> tuple[int, ...]:
        """Return global cadence indexes owned by a contained half-open range."""
        if not isinstance(time_range, TimeRange):
            raise TypeError("Selection subrange must be a TimeRange.")
        if time_range.start < self.time_range.start or time_range.end > self.time_range.end:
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
        if not isinstance(value, dict) or set(value) != {
            "algorithm_version",
            "rate",
            "origin",
            "time_range",
        }:
            raise ValueError("Serialized selection schedule is invalid.")
        version = value["algorithm_version"]
        if (
            isinstance(version, bool)
            or not isinstance(version, int)
            or version != SELECTION_SCHEDULE_ALGORITHM_VERSION
        ):
            raise ValueError("Unsupported selection schedule algorithm version.")
        try:
            rate = SelectionRate.from_dict(value["rate"])
            origin_data = value["origin"]
            if not isinstance(origin_data, dict) or set(origin_data) != {
                "numerator",
                "denominator",
            }:
                raise ValueError("Serialized selection origin is invalid.")
            numerator = origin_data["numerator"]
            denominator = origin_data["denominator"]
            if any(
                isinstance(component, bool) or not isinstance(component, int)
                for component in (numerator, denominator)
            ):
                raise ValueError("Serialized selection origin components must be integers.")
            origin = Fraction(numerator, denominator)
            range_data = value["time_range"]
            if not isinstance(range_data, dict) or set(range_data) != {
                "start_seconds",
                "end_seconds",
            }:
                raise ValueError("Serialized selection time range is invalid.")
            time_range = TimeRange(
                _parse_serialized_decimal(range_data["start_seconds"], "range start"),
                _parse_serialized_decimal(range_data["end_seconds"], "range end"),
            )
        except (InvalidOperation, KeyError, TypeError, ValueError, ZeroDivisionError) as exc:
            raise ValueError(f"Invalid serialized selection schedule: {exc}") from exc
        return cls(time_range=time_range, rate=rate, origin_seconds=origin)


@dataclass(frozen=True)
class WindowPlanConfig:
    """Immutable, versioned inputs that determine window boundaries."""

    window_seconds: Decimal
    overlap_seconds: Decimal
    algorithm_version: int = SELECTION_WINDOW_PLAN_ALGORITHM_VERSION

    def __post_init__(self) -> None:
        if not isinstance(self.window_seconds, Decimal) or not self.window_seconds.is_finite():
            raise ValueError("Window duration must be a finite Decimal.")
        if not isinstance(self.overlap_seconds, Decimal) or not self.overlap_seconds.is_finite():
            raise ValueError("Window overlap must be a finite Decimal.")
        if self.window_seconds <= 0:
            raise ValueError("Window duration must be positive.")
        if self.overlap_seconds < 0 or self.overlap_seconds >= self.window_seconds:
            raise ValueError("Window overlap must be non-negative and less than window duration.")
        if (
            isinstance(self.algorithm_version, bool)
            or not isinstance(self.algorithm_version, int)
            or self.algorithm_version != SELECTION_WINDOW_PLAN_ALGORITHM_VERSION
        ):
            raise ValueError("Unsupported window-plan algorithm version.")

    @property
    def stride_seconds(self) -> Decimal:
        return _fraction_to_decimal(Fraction(self.window_seconds) - Fraction(self.overlap_seconds))

    def to_dict(self) -> dict[str, Any]:
        return {
            "algorithm_version": self.algorithm_version,
            "window_seconds": str(self.window_seconds),
            "overlap_seconds": str(self.overlap_seconds),
        }

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> WindowPlanConfig:
        if not isinstance(value, dict) or set(value) != {
            "algorithm_version",
            "window_seconds",
            "overlap_seconds",
        }:
            raise ValueError("Serialized window-plan configuration is invalid.")
        try:
            return cls(
                window_seconds=_parse_serialized_decimal(
                    value["window_seconds"], "window duration"
                ),
                overlap_seconds=_parse_serialized_decimal(
                    value["overlap_seconds"], "window overlap"
                ),
                algorithm_version=value["algorithm_version"],
            )
        except (InvalidOperation, TypeError, ValueError) as exc:
            raise ValueError(f"Invalid serialized window-plan configuration: {exc}") from exc


@dataclass(frozen=True)
class PlannedSelectionWindow:
    """One analysis window and its non-overlapping target-ownership region."""

    index: int
    analysis_range: TimeRange
    primary_range: TimeRange
    selection_indices: tuple[int, ...]
    target_timestamps: tuple[Fraction, ...]

    def __post_init__(self) -> None:
        if isinstance(self.index, bool) or not isinstance(self.index, int) or self.index < 0:
            raise ValueError("Planned window index must be a non-negative integer.")
        if not isinstance(self.analysis_range, TimeRange) or not isinstance(
            self.primary_range, TimeRange
        ):
            raise TypeError("Planned window ranges must be TimeRange instances.")
        if self.primary_range.start != self.analysis_range.start:
            raise ValueError("Primary ownership must begin at the analysis-window start.")
        if (
            self.primary_range.end > self.analysis_range.end
            or self.primary_range.end <= self.primary_range.start
        ):
            raise ValueError("Primary ownership must be non-empty and inside the analysis window.")
        if not isinstance(self.selection_indices, tuple) or not isinstance(
            self.target_timestamps, tuple
        ):
            raise TypeError("Window selections and timestamps must be immutable tuples.")
        if len(self.selection_indices) != len(self.target_timestamps):
            raise ValueError("Selection indexes and target timestamps must align.")
        if any(
            isinstance(index, bool) or not isinstance(index, int) or index < 0
            for index in self.selection_indices
        ):
            raise ValueError("Window selection indexes must be non-negative integers.")
        if any(not isinstance(timestamp, Fraction) for timestamp in self.target_timestamps):
            raise TypeError("Window target timestamps must be Fractions.")
        if any(
            left >= right for left, right in zip(self.selection_indices, self.selection_indices[1:])
        ):
            raise ValueError("Window selection indexes must be strictly increasing.")
        if any(
            not (Fraction(self.primary_range.start) <= timestamp < Fraction(self.primary_range.end))
            for timestamp in self.target_timestamps
        ):
            raise ValueError("Window targets must belong to its half-open primary region.")


@dataclass(frozen=True)
class SelectionWindowPlan:
    """Deterministic window layout and target assignment for one movie range."""

    schedule: SelectionSchedule
    config: WindowPlanConfig
    windows: tuple[PlannedSelectionWindow, ...]

    def __post_init__(self) -> None:
        if not isinstance(self.schedule, SelectionSchedule):
            raise TypeError("Window plan schedule must be a SelectionSchedule.")
        if not isinstance(self.config, WindowPlanConfig):
            raise TypeError("Window plan config must be a WindowPlanConfig.")
        if not isinstance(self.windows, tuple):
            raise TypeError("Window plan windows must be an immutable tuple.")
        if not self.windows:
            raise ValueError("Window plan must contain at least one window.")

        expected_start = self.schedule.time_range.start
        expected_indices: list[int] = []
        for index, window in enumerate(self.windows):
            if not isinstance(window, PlannedSelectionWindow) or window.index != index:
                raise ValueError("Window plan indexes must be contiguous and ordered.")
            if window.primary_range.start != expected_start:
                raise ValueError("Window primary regions must be contiguous and non-overlapping.")

            expected_analysis_end = min(
                _fraction_to_decimal(
                    Fraction(expected_start) + Fraction(self.config.window_seconds)
                ),
                self.schedule.time_range.end,
            )
            expected_primary_end = min(
                _fraction_to_decimal(
                    Fraction(expected_start) + Fraction(self.config.stride_seconds)
                ),
                self.schedule.time_range.end,
            )
            if window.analysis_range != TimeRange(expected_start, expected_analysis_end):
                raise ValueError("Window analysis range does not match its plan configuration.")
            if window.primary_range != TimeRange(expected_start, expected_primary_end):
                raise ValueError("Window primary range does not match its plan configuration.")

            expected_window_indices = self.schedule.indices_in(window.primary_range)
            expected_timestamps = tuple(
                self.schedule.timestamp_at(target_index) for target_index in expected_window_indices
            )
            if window.selection_indices != expected_window_indices:
                raise ValueError("Window selections do not match schedule ownership.")
            if window.target_timestamps != expected_timestamps:
                raise ValueError("Window timestamps do not match their selection indexes.")
            expected_indices.extend(window.selection_indices)
            expected_start = expected_primary_end

        if expected_start != self.schedule.time_range.end:
            raise ValueError("Window primary regions must cover the complete schedule range.")
        if tuple(expected_indices) != tuple(
            range(self.schedule.first_index, self.schedule.stop_index)
        ):
            raise ValueError("Every scheduled selection must be assigned exactly once.")

    @property
    def window_seconds(self) -> Decimal:
        return self.config.window_seconds

    @property
    def overlap_seconds(self) -> Decimal:
        return self.config.overlap_seconds

    @property
    def target_count(self) -> int:
        return sum(len(window.selection_indices) for window in self.windows)

    def to_dict(self) -> dict[str, Any]:
        """Serialize immutable inputs; windows are deterministically regenerated."""
        return {
            "algorithm_version": SELECTION_WINDOW_PLAN_ALGORITHM_VERSION,
            "schedule": self.schedule.to_dict(),
            "config": self.config.to_dict(),
        }

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> SelectionWindowPlan:
        if not isinstance(value, dict) or set(value) != {
            "algorithm_version",
            "schedule",
            "config",
        }:
            raise ValueError("Serialized selection window plan is invalid.")
        version = value["algorithm_version"]
        if (
            isinstance(version, bool)
            or not isinstance(version, int)
            or version != SELECTION_WINDOW_PLAN_ALGORITHM_VERSION
        ):
            raise ValueError("Unsupported selection window plan algorithm version.")
        schedule = SelectionSchedule.from_dict(value["schedule"])
        config = WindowPlanConfig.from_dict(value["config"])
        return _build_selection_window_plan(schedule, config)


def _build_selection_window_plan(
    schedule: SelectionSchedule,
    config: WindowPlanConfig,
) -> SelectionWindowPlan:
    range_start = schedule.time_range.start
    range_end = schedule.time_range.end
    planned: list[PlannedSelectionWindow] = []
    start = range_start

    while start < range_end:
        analysis_end = min(
            _fraction_to_decimal(Fraction(start) + Fraction(config.window_seconds)),
            range_end,
        )
        primary_end = min(
            _fraction_to_decimal(Fraction(start) + Fraction(config.stride_seconds)),
            range_end,
        )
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

    return SelectionWindowPlan(schedule=schedule, config=config, windows=tuple(planned))


def plan_selection_windows(
    schedule: SelectionSchedule,
    *,
    window_seconds: str | int | Decimal,
    overlap_seconds: str | int | Decimal,
) -> SelectionWindowPlan:
    """Plan overlapping analysis windows with trailing context.

    Each analysis window is [start, start + window_seconds). Its primary
    ownership region ends at the next window's start (the stride boundary).
    The preceding window therefore sees the next region as trailing context;
    targets are owned only by the window whose primary region contains them.
    """
    if not isinstance(schedule, SelectionSchedule):
        raise TypeError("schedule must be a SelectionSchedule.")

    window_size = _parse_exact_seconds(window_seconds, "window duration")
    overlap = _parse_exact_seconds(overlap_seconds, "window overlap")
    config = WindowPlanConfig(window_seconds=window_size, overlap_seconds=overlap)
    return _build_selection_window_plan(schedule, config)
