from __future__ import annotations

import math
import re
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from fractions import Fraction
from itertools import pairwise


@dataclass(frozen=True)
class ScdetDetection:
    """One raw FFmpeg scdet detection, retaining source-frame identity."""

    frame_number: int
    timestamp: Decimal
    pts: int
    time_base: Fraction
    score: float
    scdet_time: Decimal

    def __post_init__(self) -> None:
        if (
            isinstance(self.frame_number, bool)
            or not isinstance(self.frame_number, int)
            or self.frame_number < 0
        ):
            raise ValueError("Source frame number must be a non-negative integer.")
        if not self.timestamp.is_finite() or self.timestamp < 0:
            raise ValueError("Detection timestamp must be finite and non-negative.")
        if self.time_base <= 0:
            raise ValueError("Detection time base must be positive.")
        if (
            not isinstance(self.score, (int, float))
            or not math.isfinite(self.score)
            or self.score < 0
        ):
            raise ValueError("scdet score must be a non-negative number.")
        if not self.scdet_time.is_finite() or self.scdet_time < 0:
            raise ValueError("scdet event time must be finite and non-negative.")


_LOG_PREFIX = r"(?:\\[[^\\]]+\\]\\s*)?"
_FRAME_HEADER = re.compile(rf"^{_LOG_PREFIX}frame:(\\d+)\\s+pts:(-?\\d+)(?:\\s+pts_time:(\\S+))?$")
_SCORE = re.compile(rf"^{_LOG_PREFIX}lavfi\\.scd\\.score=(\\S+)$")
_EVENT_TIME = re.compile(rf"^{_LOG_PREFIX}lavfi\\.scd\\.time=(\\S+)$")


def parse_scdet_metadata(
    metadata_text: str,
    *,
    time_base: Fraction,
    timeline_origin: Decimal = Decimal(0),
) -> tuple[ScdetDetection, ...]:
    """Parse FFmpeg metadata=mode=print output without using rounded pts_time.

    FFmpeg's frame header supplies the output frame ordinal and integer PTS.
    The exact movie-relative timestamp is reconstructed from PTS multiplied
    by the supplied stream time base, then adjusted by the timeline origin.
    """
    if time_base <= 0:
        raise ValueError("Stream time base must be positive.")
    if not timeline_origin.is_finite():
        raise ValueError("Timeline origin must be finite.")

    detections: list[ScdetDetection] = []
    frame_number: int | None = None
    pts: int | None = None
    score: float | None = None
    event_time: Decimal | None = None

    def append_current() -> None:
        if frame_number is None or pts is None or score is None or event_time is None:
            return
        exact_time = (
            Decimal(pts) * Decimal(time_base.numerator) / Decimal(time_base.denominator)
            - timeline_origin
        )
        detections.append(
            ScdetDetection(
                frame_number=frame_number,
                timestamp=exact_time,
                pts=pts,
                time_base=time_base,
                score=score,
                scdet_time=event_time,
            )
        )

    for raw_line in metadata_text.splitlines():
        line = raw_line.strip()
        header = _FRAME_HEADER.match(line)
        if header:
            append_current()
            frame_number = int(header.group(1))
            pts = int(header.group(2))
            score = None
            event_time = None
            continue
        score_match = _SCORE.match(line)
        if score_match:
            try:
                score = float(score_match.group(1))
            except ValueError:
                raise ValueError("FFmpeg emitted a non-numeric scdet score.") from None
            if not math.isfinite(score) or score < 0:
                raise ValueError("FFmpeg emitted an invalid scdet score.")
            continue
        event_match = _EVENT_TIME.match(line)
        if event_match:
            try:
                event_time = Decimal(event_match.group(1))
            except InvalidOperation:
                raise ValueError("FFmpeg emitted a non-numeric scdet event time.") from None
            if not event_time.is_finite() or event_time < 0:
                raise ValueError("FFmpeg emitted an invalid scdet event time.")

    append_current()
    return tuple(detections)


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
    for previous, current in pairwise(ordered):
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

    return tuple(ScdetCluster(representative=group[0], detections=tuple(group)) for group in groups)
