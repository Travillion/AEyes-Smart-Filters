from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, ROUND_FLOOR
from fractions import Fraction
from typing import Any

from aeyes.analysis.selection_planner import (
    SelectionSchedule,
    SelectionWindowPlan,
    plan_selection_windows,
)

PASS1_WINDOW_BUDGET_POLICY_VERSION = 1
DEFAULT_INITIAL_IMAGE_BUDGET = 12
DEFAULT_OVERLAP_FRACTION = Fraction(1, 5)
DEFAULT_MAX_OVERLAP_SECONDS = Decimal("3")
_WINDOW_BOUNDARY_QUANTUM = Decimal("0.000000001")


def _floor_fraction_to_decimal(value: Fraction) -> Decimal:
    """Represent a rational boundary at nanosecond precision, rounding down.

    Selection timestamps remain exact Fractions. Only window boundaries need
    Decimal values because the existing video timeline and TimeRange APIs use
    Decimal seconds. Rounding boundaries down is conservative for the image
    budget: it can slightly shorten a window, but cannot add an extra selected
    frame to an analysis window.
    """
    scaled = value * 1_000_000_000
    whole_nanoseconds = scaled.numerator // scaled.denominator
    return Decimal(whole_nanoseconds) * _WINDOW_BOUNDARY_QUANTUM


@dataclass(frozen=True)
class Pass1WindowBudget:
    """Initial-request image budget and bounded trailing-context policy."""

    initial_image_budget: int = DEFAULT_INITIAL_IMAGE_BUDGET
    overlap_fraction: Fraction = DEFAULT_OVERLAP_FRACTION
    max_overlap_seconds: Decimal = DEFAULT_MAX_OVERLAP_SECONDS

    def __post_init__(self) -> None:
        if (
            isinstance(self.initial_image_budget, bool)
            or not isinstance(self.initial_image_budget, int)
            or self.initial_image_budget < 1
        ):
            raise ValueError("Initial image budget must be a positive integer.")
        if not isinstance(self.overlap_fraction, Fraction):
            raise TypeError("Overlap fraction must be a Fraction.")
        if self.overlap_fraction < 0 or self.overlap_fraction >= 1:
            raise ValueError("Overlap fraction must be non-negative and less than one.")
        if (
            not isinstance(self.max_overlap_seconds, Decimal)
            or not self.max_overlap_seconds.is_finite()
            or self.max_overlap_seconds < 0
        ):
            raise ValueError("Maximum overlap must be a finite non-negative Decimal.")

    def to_dict(self) -> dict[str, Any]:
        return {
            "policy_version": PASS1_WINDOW_BUDGET_POLICY_VERSION,
            "initial_image_budget": self.initial_image_budget,
            "overlap_fraction": {
                "numerator": self.overlap_fraction.numerator,
                "denominator": self.overlap_fraction.denominator,
            },
            "max_overlap_seconds": str(self.max_overlap_seconds),
            "boundary_precision_seconds": str(_WINDOW_BOUNDARY_QUANTUM),
        }


def derive_pass1_window_plan(
    schedule: SelectionSchedule,
    *,
    budget: Pass1WindowBudget = Pass1WindowBudget(),
) -> SelectionWindowPlan:
    """Build windows whose complete analysis ranges fit the initial image budget.

    The overlap is a fraction of the primary ownership duration, capped at a
    fixed number of seconds. For the default 20% / 3-second policy, the
    maximum primary duration is solved against the image budget and the exact
    selection interval. The global selection cadence is never restarted at a
    window boundary.
    """
    if not isinstance(schedule, SelectionSchedule):
        raise TypeError("schedule must be a SelectionSchedule.")
    if not isinstance(budget, Pass1WindowBudget):
        raise TypeError("budget must be a Pass1WindowBudget.")

    interval = schedule.rate.interval
    budget_duration = interval * budget.initial_image_budget
    cap = Fraction(budget.max_overlap_seconds)
    fraction = budget.overlap_fraction

    # Solve P + min(f * P, cap) <= budget_duration. The result uses the
    # largest primary duration that satisfies the image limit.
    uncapped_primary = budget_duration / (1 + fraction)
    if fraction == 0:
        primary = budget_duration
    elif uncapped_primary * fraction <= cap:
        primary = uncapped_primary
    else:
        primary = budget_duration - cap

    primary_seconds = _floor_fraction_to_decimal(primary)
    overlap = min(Fraction(primary_seconds) * fraction, cap)
    overlap_seconds = _floor_fraction_to_decimal(overlap)
    window_seconds = primary_seconds + overlap_seconds

    if primary_seconds <= 0 or window_seconds <= 0:
        raise ValueError("Selection rate is too dense for the configured window budget.")

    plan = plan_selection_windows(
        schedule,
        window_seconds=window_seconds,
        overlap_seconds=overlap_seconds,
    )

    for window in plan.windows:
        attached_count = len(schedule.indices_in(window.analysis_range))
        if attached_count > budget.initial_image_budget:
            raise ValueError(
                "Derived window exceeds the initial image budget: "
                f"{attached_count} > {budget.initial_image_budget}."
            )

    return plan
