from __future__ import annotations

import argparse
import importlib.util
import sys
from pathlib import Path

import pytest

from aeyes.analysis.selection_planner import SelectionRate
from aeyes.analysis.window_budget import Pass1ImageBudget

_SCRIPT = Path(__file__).resolve().parents[2] / "tools" / "diagnose_image_bucket_sizes.py"
_SPEC = importlib.util.spec_from_file_location("diagnose_image_bucket_sizes", _SCRIPT)
assert _SPEC is not None and _SPEC.loader is not None
diagnostic = importlib.util.module_from_spec(_SPEC)
sys.modules[_SPEC.name] = diagnostic
_SPEC.loader.exec_module(diagnostic)


def test_selection_rate_parser_normalizes_ratio():
    assert diagnostic.parse_selection_rate("2:2") == SelectionRate(1, 1)
    assert diagnostic.parse_selection_rate("12:15") == SelectionRate(4, 5)


@pytest.mark.parametrize("value", ["1", "1:0", "0:1", "-1:2", "x:2", "1:2:3"])
def test_selection_rate_parser_rejects_invalid_values(value):
    with pytest.raises(argparse.ArgumentTypeError):
        diagnostic.parse_selection_rate(value)


def test_budget_parser_preserves_bucket_and_follow_up_reserve():
    assert diagnostic.parse_budgets("16:4, 12:2") == (
        Pass1ImageBudget(16, 4),
        Pass1ImageBudget(12, 2),
    )


@pytest.mark.parametrize("value", ["", "16", "16:-1", "4:4", "16:4,16:4", "x:2"])
def test_budget_parser_rejects_invalid_configurations(value):
    with pytest.raises(argparse.ArgumentTypeError):
        diagnostic.parse_budgets(value)


def test_default_budgets_compare_baseline_with_larger_buckets():
    assert diagnostic.DEFAULT_BUDGETS == ((16, 4), (20, 4), (24, 4), (28, 4))


def test_resource_peak_reports_deltas_without_inventing_missing_measurements():
    peak = diagnostic.ResourcePeak(
        gpu_memory_before_mb=4000.0,
        gpu_memory_peak_mb=6500.0,
        gpu_utilization_peak_percent=98.0,
        system_memory_before_mb=12000.0,
        system_memory_peak_mb=14500.0,
    )
    assert peak.gpu_memory_delta_mb == 2500.0
    assert peak.system_memory_delta_mb == 2500.0

    unavailable = diagnostic.ResourcePeak()
    assert unavailable.gpu_memory_delta_mb is None
    assert unavailable.system_memory_delta_mb is None


def test_budget_window_planning_uses_initial_capacity_and_no_overlap():
    from decimal import Decimal

    from aeyes.analysis.selection_planner import SelectionSchedule
    from aeyes.analysis.window_budget import derive_non_overlapping_pass1_window_plan
    from aeyes.video.timestamps import TimeRange

    schedule = SelectionSchedule(
        time_range=TimeRange(Decimal(0), Decimal(30)),
        rate=SelectionRate(12, 15),
    )
    budget = Pass1ImageBudget(image_bucket_size=16, follow_up_reserve=4)
    plan = derive_non_overlapping_pass1_window_plan(schedule, budget=budget)

    assert plan.overlap_seconds == Decimal(0)
    assert plan.windows[0].analysis_range.end == Decimal(15)
    assert len(plan.windows[0].selection_indices) == 12
    assert plan.target_count == schedule.selection_count
