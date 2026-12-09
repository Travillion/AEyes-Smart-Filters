from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from decimal import Decimal
from fractions import Fraction

from aeyes.analysis.windows import AnalysisWindow
from aeyes.video.sampler import SampledFrameMetadata
from aeyes.video.sampling import SamplingSchedule
from aeyes.video.timestamps import TimeRange


@dataclass(frozen=True)
class FrameKey:
    """Stable source-frame identity, independent of its normalized image."""

    pts: int
    time_base: Fraction

    def __post_init__(self) -> None:
        if isinstance(self.pts, bool) or not isinstance(self.pts, int):
            raise TypeError("Frame PTS must be an integer.")
        time_base = Fraction(self.time_base)
        if time_base <= 0:
            raise ValueError("Frame time base must be positive.")
        object.__setattr__(self, "time_base", time_base)


@dataclass(frozen=True)
class PlannedFrame:
    """Metadata for one unique source frame required by at least one window."""

    key: FrameKey
    requested_timestamp: Decimal
    timestamp: Decimal
    width: int
    height: int


@dataclass(frozen=True)
class WindowFrameSelection:
    """The exact ordered source frames selected for one analysis window."""

    window_index: int
    frame_keys: tuple[FrameKey, ...]


@dataclass(frozen=True)
class SelectiveTransferPlan:
    """Deduplicated decoder schedule plus per-window evidence routing."""

    schedule: SamplingSchedule
    frames: tuple[PlannedFrame, ...]
    windows: tuple[WindowFrameSelection, ...]
    image_budget: int


def select_evenly_spaced_indices(frame_count: int, budget: int) -> tuple[int, ...]:
    """Return the existing endpoint-preserving initial-evidence index selection."""
    if isinstance(frame_count, bool) or not isinstance(frame_count, int) or frame_count < 0:
        raise ValueError("Frame count must be a non-negative integer.")
    if isinstance(budget, bool) or not isinstance(budget, int) or budget < 2:
        raise ValueError("Initial image budget must be an integer of at least two.")
    if frame_count <= budget:
        return tuple(range(frame_count))

    last_index = frame_count - 1
    return tuple(
        index * last_index // (budget - 1)
        for index in range(budget)
    )


def _frame_key(frame: SampledFrameMetadata) -> FrameKey:
    if (
        not isinstance(frame.requested_timestamp, Decimal)
        or not frame.requested_timestamp.is_finite()
    ):
        raise ValueError("Selected frame requested timestamps must be finite Decimals.")
    if not isinstance(frame.timestamp, Decimal) or not frame.timestamp.is_finite():
        raise ValueError("Selected frame timestamps must be finite Decimals.")
    if isinstance(frame.width, bool) or not isinstance(frame.width, int) or frame.width <= 0:
        raise ValueError("Selected frame width must be a positive integer.")
    if isinstance(frame.height, bool) or not isinstance(frame.height, int) or frame.height <= 0:
        raise ValueError("Selected frame height must be a positive integer.")
    return FrameKey(frame.pts, Fraction(frame.time_base))


def plan_initial_frame_transfer(
    windows: Iterable[AnalysisWindow[SampledFrameMetadata]],
    *,
    image_budget: int,
) -> SelectiveTransferPlan:
    """Plan the union of current per-window initial selections from frame metadata.

    The input windows contain only frame metadata. The planner consumes actual
    timestamped candidate membership already assigned to each window; it does
    not approximate membership from nominal FPS or generate evenly spaced
    timestamps from window bounds.
    """
    if isinstance(image_budget, bool) or not isinstance(image_budget, int) or image_budget < 2:
        raise ValueError("Initial image budget must be an integer of at least two.")

    window_items = tuple(windows)
    if not window_items:
        raise ValueError("At least one analysis window is required.")

    seen_window_indices: set[int] = set()
    selected_by_key: dict[FrameKey, PlannedFrame] = {}
    window_selections: list[WindowFrameSelection] = []

    for window in window_items:
        if isinstance(window.index, bool) or not isinstance(window.index, int):
            raise ValueError("Analysis window indices must be integers.")
        if window.index in seen_window_indices:
            raise ValueError(f"Duplicate analysis window index: {window.index}.")
        seen_window_indices.add(window.index)

        ordered_frames = tuple(sorted(window.frames, key=lambda frame: frame.timestamp))
        selected_indices = select_evenly_spaced_indices(
            len(ordered_frames), image_budget
        )
        selected_keys: list[FrameKey] = []

        for selected_index in selected_indices:
            frame = ordered_frames[selected_index]
            if not window.start <= frame.timestamp < window.end:
                raise ValueError(
                    f"Selected frame at {frame.timestamp}s falls outside "
                    f"analysis window {window.index}."
                )
            key = _frame_key(frame)
            planned = PlannedFrame(
                key=key,
                requested_timestamp=frame.requested_timestamp,
                timestamp=frame.timestamp,
                width=frame.width,
                height=frame.height,
            )
            previous = selected_by_key.get(key)
            if previous is not None and previous != planned:
                raise ValueError(
                    "The same source-frame PTS/time-base identity has conflicting metadata."
                )
            selected_by_key[key] = planned
            selected_keys.append(key)

        window_selections.append(
            WindowFrameSelection(window.index, tuple(selected_keys))
        )

    if not selected_by_key:
        raise ValueError("No initial frames were selected from the supplied windows.")

    ordered_planned_frames = tuple(sorted(
        selected_by_key.values(),
        key=lambda frame: (
            frame.timestamp,
            frame.key.pts,
            frame.key.time_base,
        ),
    ))

    for previous, current in zip(
        ordered_planned_frames, ordered_planned_frames[1:]
    ):
        if previous.timestamp == current.timestamp and previous.key != current.key:
            raise ValueError(
                "Distinct selected source frames share a timestamp; "
                "the timestamp-based transfer schedule cannot represent them safely."
            )

    schedule_range = TimeRange(
        min(window.time_range.start for window in window_items),
        max(window.time_range.end for window in window_items),
    )
    schedule = SamplingSchedule(
        time_range=schedule_range,
        targets=tuple(Fraction(frame.timestamp) for frame in ordered_planned_frames),
        strategy="selective_window_initial",
    )
    return SelectiveTransferPlan(
        schedule=schedule,
        frames=ordered_planned_frames,
        windows=tuple(window_selections),
        image_budget=image_budget,
    )
