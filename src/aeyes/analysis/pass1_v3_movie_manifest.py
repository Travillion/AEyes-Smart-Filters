from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

from aeyes.analysis.artifacts import MovieIdentity, ProcessingMetadata
from aeyes.analysis.movie_run_manifest import (
    create_movie_run_manifest,
    read_movie_run_manifest,
)
from aeyes.analysis.selection_planner import (
    PlannedSelectionWindow,
    SelectionWindowPlan,
)
from aeyes.analysis.window_budget import (
    Pass1ImageBudget,
    restore_non_overlapping_pass1_window_plan,
    serialize_non_overlapping_pass1_window_plan,
)


@dataclass(frozen=True)
class Pass1V3MovieWindowPlan:
    """Restored immutable plan plus its manifest-index mapping for one revision."""

    revision: int
    plan: SelectionWindowPlan
    manifest_window_indices: tuple[int, ...]
    planned_windows: tuple[PlannedSelectionWindow, ...]

    def __post_init__(self) -> None:
        if len(self.manifest_window_indices) != len(self.planned_windows):
            raise ValueError("Manifest window indexes must align with planned windows.")
        if any(
            isinstance(index, bool) or not isinstance(index, int) or index < 0
            for index in self.manifest_window_indices
        ):
            raise ValueError("Manifest window indexes must be non-negative integers.")
        if any(window not in self.plan.windows for window in self.planned_windows):
            raise ValueError("Mapped windows must belong to the restored selection plan.")


def create_pass1_v3_movie_run_manifest(
    path: str | Path,
    *,
    run_id: str,
    movie: MovieIdentity,
    processing: ProcessingMetadata,
    plan: SelectionWindowPlan,
    configuration: dict[str, Any],
    budget: Pass1ImageBudget | None = None,
) -> Path:
    """Create a movie manifest containing the exact v3 plan and active window map."""
    if not isinstance(plan, SelectionWindowPlan):
        raise TypeError("plan must be a SelectionWindowPlan.")
    if budget is None:
        budget = Pass1ImageBudget()
    elif not isinstance(budget, Pass1ImageBudget):
        raise TypeError("budget must be a Pass1ImageBudget.")
    if not isinstance(configuration, dict):
        raise TypeError("configuration must be a dictionary.")
    if "selection_window_plan" in configuration or "manifest_window_plan_indices" in configuration:
        raise ValueError("Configuration contains reserved Pass 1 v3 plan fields.")

    active_windows = tuple(window for window in plan.windows if window.selection_indices)
    if not active_windows:
        raise ValueError("Pass 1 v3 plan contains no windows with target selections.")

    manifest_configuration = dict(configuration)
    manifest_configuration["selection_window_plan"] = serialize_non_overlapping_pass1_window_plan(
        plan,
        budget=budget,
    )
    manifest_configuration["manifest_window_plan_indices"] = [
        window.index for window in active_windows
    ]
    expected_windows = [
        (window.analysis_range.start, window.analysis_range.end) for window in active_windows
    ]
    return create_movie_run_manifest(
        path,
        run_id=run_id,
        movie=movie,
        processing=processing,
        analysis_range=plan.schedule.time_range,
        expected_windows=expected_windows,
        configuration=manifest_configuration,
    )


def read_pass1_v3_movie_window_plan(
    path: str | Path,
    *,
    revision: int | None = None,
) -> Pass1V3MovieWindowPlan:
    """Restore a revision's saved plan and map it to durable manifest window IDs."""
    manifest = read_movie_run_manifest(path)
    revisions = manifest.get("configuration_revisions")
    if not isinstance(revisions, list) or not revisions:
        raise ValueError("Movie manifest has no configuration revision history.")

    selected_revision = (
        manifest.get("active_configuration_revision", revisions[-1]["revision"])
        if revision is None
        else revision
    )
    if (
        isinstance(selected_revision, bool)
        or not isinstance(selected_revision, int)
        or selected_revision < 1
    ):
        raise ValueError("Configuration revision must be a positive integer.")

    record = next(
        (
            item
            for item in revisions
            if isinstance(item, dict) and item.get("revision") == selected_revision
        ),
        None,
    )
    if record is None or not isinstance(record.get("configuration"), dict):
        raise ValueError(f"Unknown or malformed configuration revision: {selected_revision}.")
    configuration = record["configuration"]
    plan_record = configuration.get("selection_window_plan")
    plan, _budget = restore_non_overlapping_pass1_window_plan(plan_record)
    planned_indexes = configuration.get("manifest_window_plan_indices")
    if not isinstance(planned_indexes, list) or any(
        isinstance(index, bool) or not isinstance(index, int) for index in planned_indexes
    ):
        raise ValueError("Manifest configuration has an invalid plan-window index mapping.")

    manifest_windows = manifest.get("windows")
    if not isinstance(manifest_windows, list):
        raise TypeError("Movie manifest windows must be a list.")
    revision_windows = [
        window
        for window in manifest_windows
        if isinstance(window, dict) and window.get("configuration_revision", 1) == selected_revision
    ]
    if len(revision_windows) != len(planned_indexes):
        raise ValueError("Manifest windows do not align with the saved plan-window mapping.")

    by_plan_index = {window.index: window for window in plan.windows}
    try:
        planned_windows = tuple(by_plan_index[index] for index in planned_indexes)
    except KeyError as exc:
        raise ValueError(
            f"Manifest references unknown planned window index: {exc.args[0]}."
        ) from exc

    for manifest_window, planned_window in zip(
        revision_windows,
        planned_windows,
        strict=True,
    ):
        if (
            Decimal(manifest_window["start_seconds"]) != planned_window.analysis_range.start
            or Decimal(manifest_window["end_seconds"]) != planned_window.analysis_range.end
        ):
            raise ValueError("Manifest window bounds differ from the saved immutable plan.")

    return Pass1V3MovieWindowPlan(
        revision=selected_revision,
        plan=plan,
        manifest_window_indices=tuple(window["index"] for window in revision_windows),
        planned_windows=planned_windows,
    )
