from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from fractions import Fraction
from typing import Any

from aeyes.analysis.selection_planner import (
    PlannedSelectionWindow,
    SelectionRate,
    SelectionSchedule,
    SelectionWindowPlan,
    WindowPlanConfig,
    plan_selection_windows,
)
from aeyes.video.timestamps import TimeRange

PASS1_WINDOW_BUDGET_POLICY_VERSION = 1
DEFAULT_INITIAL_IMAGE_BUDGET = 12
DEFAULT_OVERLAP_FRACTION = Fraction(1, 5)
DEFAULT_MAX_OVERLAP_SECONDS = Decimal(3)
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


def _serialized_decimal(value: Any, name: str) -> Decimal:
    if not isinstance(value, str):
        raise TypeError(f"Serialized {name} must be a decimal string.")
    try:
        result = Decimal(value)
    except InvalidOperation as exc:
        raise ValueError(f"Serialized {name} is invalid.") from exc
    if not result.is_finite():
        raise ValueError(f"Serialized {name} must be finite.")
    return result


def _serialized_fraction(value: Any, name: str) -> Fraction:
    if (
        not isinstance(value, dict)
        or set(value) != {"numerator", "denominator"}
        or any(isinstance(part, bool) or not isinstance(part, int) for part in value.values())
    ):
        raise ValueError(f"Serialized {name} must contain integer numerator/denominator.")
    try:
        return Fraction(value["numerator"], value["denominator"])
    except (ValueError, ZeroDivisionError) as exc:
        raise ValueError(f"Serialized {name} is invalid.") from exc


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

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> Pass1WindowBudget:
        expected = {
            "policy_version",
            "initial_image_budget",
            "overlap_fraction",
            "max_overlap_seconds",
            "boundary_precision_seconds",
        }
        if not isinstance(value, dict) or set(value) != expected:
            raise ValueError("Serialized Pass 1 window budget is invalid.")
        version = value["policy_version"]
        if (
            isinstance(version, bool)
            or not isinstance(version, int)
            or version != PASS1_WINDOW_BUDGET_POLICY_VERSION
        ):
            raise ValueError("Unsupported Pass 1 window budget policy version.")
        if value["boundary_precision_seconds"] != str(_WINDOW_BOUNDARY_QUANTUM):
            raise ValueError("Unsupported Pass 1 window boundary precision.")
        return cls(
            initial_image_budget=value["initial_image_budget"],
            overlap_fraction=_serialized_fraction(value["overlap_fraction"], "overlap fraction"),
            max_overlap_seconds=_serialized_decimal(
                value["max_overlap_seconds"], "maximum overlap"
            ),
        )


def derive_pass1_window_plan(
    schedule: SelectionSchedule,
    *,
    budget: Pass1WindowBudget = Pass1WindowBudget(),
) -> SelectionWindowPlan:
    """Build windows whose complete analysis ranges fit the initial image budget.

    The overlap is a fraction of the primary ownership duration, capped at a
    fixed number of seconds. The maximum primary duration is solved against
    the image budget and the exact selection interval. The global selection
    cadence is never restarted at a window boundary.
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


def serialize_pass1_window_plan(
    plan: SelectionWindowPlan,
    *,
    budget: Pass1WindowBudget = Pass1WindowBudget(),
) -> dict[str, Any]:
    """Persist both compact planning inputs and the explicit immutable windows."""
    if not isinstance(plan, SelectionWindowPlan):
        raise TypeError("plan must be a SelectionWindowPlan.")
    expected = derive_pass1_window_plan(plan.schedule, budget=budget)
    if plan != expected:
        raise ValueError("Window plan does not match its declared budget policy.")

    return {
        "schema_version": 1,
        "budget": budget.to_dict(),
        "plan": plan.to_dict(),
        "windows": [
            {
                "index": window.index,
                "analysis_range": {
                    "start_seconds": str(window.analysis_range.start),
                    "end_seconds": str(window.analysis_range.end),
                },
                "primary_range": {
                    "start_seconds": str(window.primary_range.start),
                    "end_seconds": str(window.primary_range.end),
                },
                "selection_indices": list(window.selection_indices),
                "target_timestamps": [
                    {
                        "numerator": timestamp.numerator,
                        "denominator": timestamp.denominator,
                    }
                    for timestamp in window.target_timestamps
                ],
            }
            for window in plan.windows
        ],
    }


def restore_pass1_window_plan(value: dict[str, Any]) -> SelectionWindowPlan:
    """Restore saved window records without scanning or replanning the movie."""
    expected_keys = {"schema_version", "budget", "plan", "windows"}
    if not isinstance(value, dict) or set(value) != expected_keys:
        raise ValueError("Serialized Pass 1 window plan is invalid.")
    version = value["schema_version"]
    if isinstance(version, bool) or not isinstance(version, int) or version != 1:
        raise ValueError("Unsupported serialized Pass 1 window plan version.")

    budget = Pass1WindowBudget.from_dict(value["budget"])
    plan_data = value["plan"]
    if not isinstance(plan_data, dict):
        raise TypeError("Serialized selection plan must be an object.")
    schedule = SelectionSchedule.from_dict(plan_data["schedule"])
    config = WindowPlanConfig.from_dict(plan_data["config"])
    algorithm_version = plan_data.get("algorithm_version")
    if (
        isinstance(algorithm_version, bool)
        or not isinstance(algorithm_version, int)
        or algorithm_version != 1
    ):
        raise ValueError("Unsupported selection window plan algorithm version.")

    raw_windows = value["windows"]
    if not isinstance(raw_windows, list) or not raw_windows:
        raise ValueError("Serialized Pass 1 window list must be non-empty.")

    windows = []
    for expected_index, raw in enumerate(raw_windows):
        if not isinstance(raw, dict) or set(raw) != {
            "index",
            "analysis_range",
            "primary_range",
            "selection_indices",
            "target_timestamps",
        }:
            raise ValueError("Serialized Pass 1 window record is invalid.")
        if (
            isinstance(raw["index"], bool)
            or not isinstance(raw["index"], int)
            or raw["index"] != expected_index
        ):
            raise ValueError("Serialized Pass 1 window indexes must be contiguous.")
        ranges = []
        for range_name in ("analysis_range", "primary_range"):
            bounds = raw[range_name]
            if not isinstance(bounds, dict) or set(bounds) != {
                "start_seconds",
                "end_seconds",
            }:
                raise ValueError(f"Serialized {range_name} is invalid.")
            ranges.append(
                TimeRange(
                    _serialized_decimal(bounds["start_seconds"], f"{range_name} start"),
                    _serialized_decimal(bounds["end_seconds"], f"{range_name} end"),
                )
            )
        indices = raw["selection_indices"]
        if not isinstance(indices, list) or any(
            isinstance(index, bool) or not isinstance(index, int) for index in indices
        ):
            raise ValueError("Serialized window selection indexes are invalid.")
        timestamps = raw["target_timestamps"]
        if not isinstance(timestamps, list):
            raise TypeError("Serialized window target timestamps must be a list.")
        windows.append(
            PlannedSelectionWindow(
                index=expected_index,
                analysis_range=ranges[0],
                primary_range=ranges[1],
                selection_indices=tuple(indices),
                target_timestamps=tuple(
                    _serialized_fraction(timestamp, "target timestamp") for timestamp in timestamps
                ),
            )
        )

    restored = SelectionWindowPlan(
        schedule=schedule,
        config=config,
        windows=tuple(windows),
    )
    if restored != derive_pass1_window_plan(schedule, budget=budget):
        raise ValueError("Persisted Pass 1 windows do not match their budget policy.")
    return restored


@dataclass(frozen=True)
class Pass1ImageBudget:
    """Total per-window image allowance, including optional follow-up images."""

    image_bucket_size: int = 16
    follow_up_reserve: int = 4

    def __post_init__(self) -> None:
        for name, value in (
            ("image_bucket_size", self.image_bucket_size),
            ("follow_up_reserve", self.follow_up_reserve),
        ):
            if isinstance(value, bool) or not isinstance(value, int):
                raise TypeError(f"{name} must be an integer.")
        if self.image_bucket_size < 1:
            raise ValueError("Image bucket size must be positive.")
        if self.follow_up_reserve < 0 or self.follow_up_reserve >= self.image_bucket_size:
            raise ValueError(
                "Follow-up reserve must be non-negative and smaller than the image bucket."
            )

    @property
    def initial_assessment_capacity(self) -> int:
        """Images available to the initial assessment before follow-up reserve."""
        return self.image_bucket_size - self.follow_up_reserve

    def window_span(self, rate: SelectionRate) -> Decimal:
        """Derive initial window coverage from the selection rate and image capacity."""
        if not isinstance(rate, SelectionRate):
            raise TypeError("rate must be a SelectionRate.")
        span = rate.interval * self.initial_assessment_capacity
        return _floor_fraction_to_decimal(span)

    def to_dict(self) -> dict[str, int]:
        return {
            "policy_version": 2,
            "image_bucket_size": self.image_bucket_size,
            "follow_up_reserve": self.follow_up_reserve,
            "initial_assessment_capacity": self.initial_assessment_capacity,
        }

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> Pass1ImageBudget:
        if not isinstance(value, dict) or set(value) != {
            "policy_version",
            "image_bucket_size",
            "follow_up_reserve",
            "initial_assessment_capacity",
        }:
            raise ValueError("Serialized Pass 1 image budget is invalid.")
        if value["policy_version"] != 2:
            raise ValueError("Unsupported Pass 1 image budget policy version.")
        budget = cls(
            image_bucket_size=value["image_bucket_size"],
            follow_up_reserve=value["follow_up_reserve"],
        )
        if value["initial_assessment_capacity"] != budget.initial_assessment_capacity:
            raise ValueError(
                "Serialized initial assessment capacity does not match its image budget."
            )
        return budget


def derive_non_overlapping_pass1_window_plan(
    schedule: SelectionSchedule,
    *,
    budget: Pass1ImageBudget = Pass1ImageBudget(),
) -> SelectionWindowPlan:
    """Plan contiguous windows with no overlap and a span derived from the image budget."""
    if not isinstance(schedule, SelectionSchedule):
        raise TypeError("schedule must be a SelectionSchedule.")
    if not isinstance(budget, Pass1ImageBudget):
        raise TypeError("budget must be a Pass1ImageBudget.")

    window_seconds = budget.window_span(schedule.rate)
    if window_seconds <= 0:
        raise ValueError("Selection rate and image budget produce an invalid window span.")

    plan = plan_selection_windows(
        schedule,
        window_seconds=window_seconds,
        overlap_seconds=Decimal(0),
    )
    for window in plan.windows:
        selected_count = len(window.selection_indices)
        if selected_count > budget.initial_assessment_capacity:
            raise ValueError(
                "Derived non-overlapping window exceeds initial assessment capacity: "
                f"{selected_count} > {budget.initial_assessment_capacity}."
            )
    return plan


def serialize_non_overlapping_pass1_window_plan(
    plan: SelectionWindowPlan,
    *,
    budget: Pass1ImageBudget = Pass1ImageBudget(),
) -> dict[str, Any]:
    """Persist the new all-target, non-overlapping plan under its own schema version."""
    if not isinstance(plan, SelectionWindowPlan):
        raise TypeError("plan must be a SelectionWindowPlan.")
    if not isinstance(budget, Pass1ImageBudget):
        raise TypeError("budget must be a Pass1ImageBudget.")
    expected = derive_non_overlapping_pass1_window_plan(plan.schedule, budget=budget)
    if plan != expected:
        raise ValueError("Window plan does not match its declared image-budget policy.")
    return {
        "schema_version": 2,
        "image_budget": budget.to_dict(),
        "plan": plan.to_dict(),
    }


def restore_non_overlapping_pass1_window_plan(
    value: dict[str, Any],
) -> tuple[SelectionWindowPlan, Pass1ImageBudget]:
    """Restore and validate a new-policy plan without reinterpreting legacy plans."""
    if not isinstance(value, dict):
        raise TypeError("Serialized non-overlapping Pass 1 window plan must be an object.")
    if "schema_version" in value:
        version = value["schema_version"]
        if isinstance(version, bool) or not isinstance(version, int) or version != 2:
            raise ValueError("Unsupported non-overlapping Pass 1 window plan schema version.")
    if set(value) != {"schema_version", "image_budget", "plan"}:
        raise ValueError("Serialized non-overlapping Pass 1 window plan is invalid.")
    budget = Pass1ImageBudget.from_dict(value["image_budget"])
    plan_data = value["plan"]
    if not isinstance(plan_data, dict):
        raise TypeError("Serialized selection plan must be an object.")
    plan = SelectionWindowPlan.from_dict(plan_data)
    expected = derive_non_overlapping_pass1_window_plan(plan.schedule, budget=budget)
    if plan != expected:
        raise ValueError("Persisted windows do not match the non-overlapping image-budget policy.")
    if plan.overlap_seconds != Decimal(0):
        raise ValueError("Non-overlapping Pass 1 plans cannot contain overlap.")
    for window in plan.windows:
        if window.analysis_range != window.primary_range:
            raise ValueError("Non-overlapping Pass 1 windows must have identical ranges.")
        if len(window.selection_indices) > budget.initial_assessment_capacity:
            raise ValueError("Persisted window exceeds its initial assessment capacity.")
    return plan, budget
