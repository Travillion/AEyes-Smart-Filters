from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from fractions import Fraction


@dataclass(frozen=True)
class ScdetDetection:
    """One raw FFmpeg scdet detection, retaining source-frame identity."""

    frame_number: int
    timestamp: Decimal
    pts: int
    time_base: Fraction
    score: float

    def __post_init__(self) -> None:
        if isinstance(self.frame_number, bool) or not isinstance(self.frame_number, int) or self.frame_number < 0:
            raise ValueError("Source frame number must be a non-negative integer.")
        if not self.timestamp.is_finite() or self.timestamp < 0:
            raise ValueError("Detection timestamp must be finite and non-negative.")
        if self.time_base <= 0:
            raise ValueError("Detection time base must be positive.")
        if not isinstance(self.score, (int, float)) or self.score < 0:
            raise ValueError("scdet score must be a non-negative number.")


@dataclass(frozen=True)
class ScdetCluster:
    """A consolidated transition and every raw detection supporting it."""

    representative: ScdetDetection
    detections: tuple[ScdetDetection, ...]


def consolidate_scdet_detections(
    detections: Sequence[ScdetDetection],
    *,
    max_frame_gap: int = 2,
) -> tuple[ScdetCluster, ...]:
    """Collapse duplicate scdet hits while retaining the earliest source frame.

    Detections are grouped transitively when each successive detection is no
    more than max_frame_gap source frames after the previous detection.
    The representative is always the earliest detection, never the strongest
    score. All original detections and scores remain attached for diagnostics.
    """
    if isinstance(max_frame_gap, bool) or not isinstance(max_frame_gap, int) or max_frame_gap < 0:
        raise ValueError("Maximum source-frame gap must be a non-negative integer.")
    ordered = tuple(sorted(detections, key=lambda item: (item.frame_number, item.timestamp)))
    for previous, current in zip(ordered, ordered[1:]):
        if current.frame_number == previous.frame_number:
            raise ValueError("At most one scdet detection per source frame is supported.")
        if current.timestamp <= previous.timestamp:
            raise ValueError("Detection timestamps must increase with source-frame order.")

    if not ordered:
        return ()

    groups: list[list[ScdetDetection]] = [[ordered[0]]]
    for detection in ordered[1:]:
        if detection.frame_number - groups[-1][-1].frame_number <= max_frame_gap:
            groups[-1].append(detection)
        else:
            groups.append([detection])

    return tuple(
        ScdetCluster(representative=group[0], detections=tuple(group))
        for group in groups
    )
