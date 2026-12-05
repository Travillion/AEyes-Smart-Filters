from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from fractions import Fraction
from typing import Protocol

from aeyes.video.timestamps import TimeRange

SUPPORTED_SAMPLE_RATES = (2, 4, 6, 12)


def _fraction_to_decimal(value: Fraction) -> Decimal:
    return Decimal(value.numerator) / Decimal(value.denominator)


@dataclass(frozen=True)
class SamplingSchedule:
    """Immutable, decoder-independent list of requested movie timestamps."""

    time_range: TimeRange
    targets: tuple[Fraction, ...]
    strategy: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "targets", tuple(self.targets))
        if not self.strategy.strip():
            raise ValueError("Sampling schedule strategy cannot be empty.")
        if not self.targets:
            raise ValueError("Sampling schedule must contain at least one timestamp.")
        start, end = Fraction(self.time_range.start), Fraction(self.time_range.end)
        previous: Fraction | None = None
        for target in self.targets:
            if target < start or target >= end:
                raise ValueError("Sampling timestamps must fall inside the half-open time range.")
            if previous is not None and target <= previous:
                raise ValueError("Sampling timestamps must be strictly increasing.")
            previous = target

    @property
    def requested_timestamps(self) -> tuple[Decimal, ...]:
        """Return requested timestamps in the Decimal form used by SampledFrame."""
        return tuple(_fraction_to_decimal(target) for target in self.targets)


class SamplingPolicy(Protocol):
    """A strategy that produces requested timestamps independently of decoding."""

    def build_schedule(self, time_range: TimeRange) -> SamplingSchedule:
        """Create an immutable timestamp schedule for one analysis range."""
        ...


@dataclass(frozen=True)
class UniformFpsPolicy:
    """Request frames on a uniform, range-anchored FPS grid."""

    sample_rate: int

    def __post_init__(self) -> None:
        if isinstance(self.sample_rate, bool) or self.sample_rate not in SUPPORTED_SAMPLE_RATES:
            raise ValueError(
                f"Unsupported sample rate: {self.sample_rate}. "
                f"Choose one of {SUPPORTED_SAMPLE_RATES}."
            )

    def build_schedule(self, time_range: TimeRange) -> SamplingSchedule:
        start, end = Fraction(time_range.start), Fraction(time_range.end)
        targets = []
        index = 0
        while True:
            target = start + Fraction(index, self.sample_rate)
            if target >= end:
                break
            targets.append(target)
            index += 1
        return SamplingSchedule(time_range, tuple(targets), "uniform_fps")


@dataclass(frozen=True)
class ExplicitTimestampPolicy:
    """Request a supplied set of timestamps, independent of any FPS cadence."""

    timestamps: Sequence[Decimal]

    def __post_init__(self) -> None:
        object.__setattr__(self, "timestamps", tuple(self.timestamps))

    def build_schedule(self, time_range: TimeRange) -> SamplingSchedule:
        targets: list[Fraction] = []
        previous: Fraction | None = None
        start, end = Fraction(time_range.start), Fraction(time_range.end)
        for timestamp in self.timestamps:
            if not isinstance(timestamp, Decimal) or not timestamp.is_finite():
                raise ValueError("Explicit sampling timestamps must be finite Decimals.")
            target = Fraction(timestamp)
            if target < start or target >= end:
                raise ValueError("Explicit sampling timestamps must fall inside the time range.")
            if previous is not None and target <= previous:
                raise ValueError("Explicit sampling timestamps must be strictly increasing.")
            targets.append(target)
            previous = target
        return SamplingSchedule(time_range, tuple(targets), "explicit_timestamps")
