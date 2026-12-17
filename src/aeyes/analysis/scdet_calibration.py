from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal


@dataclass(frozen=True)
class CalibrationMatch:
    reference_timestamp: Decimal
    detection_timestamp: Decimal
    delta_seconds: Decimal


@dataclass(frozen=True)
class CalibrationComparison:
    matches: tuple[CalibrationMatch, ...]
    missed_reference_timestamps: tuple[Decimal, ...]
    unmatched_detection_timestamps: tuple[Decimal, ...]


def compare_timestamps_one_to_one(
    reference_timestamps: Sequence[Decimal],
    detection_timestamps: Sequence[Decimal],
    *,
    tolerance: Decimal = Decimal("0.250"),
) -> CalibrationComparison:
    """Match timestamps one-to-one, maximizing matches then minimizing total error.

    A dynamic-programming alignment avoids greedy nearest-neighbor matches
    consuming a candidate that is the only valid match for another reference.
    """
    if not tolerance.is_finite() or tolerance < 0:
        raise ValueError("Matching tolerance must be finite and non-negative.")
    references = tuple(sorted(reference_timestamps))
    detections = tuple(sorted(detection_timestamps))
    if any(not item.is_finite() for item in (*references, *detections)):
        raise ValueError("Calibration timestamps must be finite.")

    # Each cell stores (number of matches, total absolute error, chosen pairs).
    rows = len(references) + 1
    cols = len(detections) + 1
    table: list[list[tuple[int, Decimal, tuple[tuple[int, int], ...]]]] = [
        [(0, Decimal(0), ()) for _ in range(cols)] for _ in range(rows)
    ]

    def better(
        left: tuple[int, Decimal, tuple[tuple[int, int], ...]],
        right: tuple[int, Decimal, tuple[tuple[int, int], ...]],
    ) -> tuple[int, Decimal, tuple[tuple[int, int], ...]]:
        if left[0] != right[0]:
            return left if left[0] > right[0] else right
        if left[1] != right[1]:
            return left if left[1] < right[1] else right
        return left if left[2] <= right[2] else right

    for i in range(1, rows):
        for j in range(1, cols):
            best = better(table[i - 1][j], table[i][j - 1])
            delta = abs(references[i - 1] - detections[j - 1])
            if delta <= tolerance:
                previous = table[i - 1][j - 1]
                matched = (
                    previous[0] + 1,
                    previous[1] + delta,
                    previous[2] + ((i - 1, j - 1),),
                )
                best = better(best, matched)
            table[i][j] = best

    pairs = table[-1][-1][2]
    matched_refs = {i for i, _ in pairs}
    matched_detections = {j for _, j in pairs}
    matches = tuple(
        CalibrationMatch(
            reference_timestamp=references[i],
            detection_timestamp=detections[j],
            delta_seconds=abs(references[i] - detections[j]),
        )
        for i, j in pairs
    )
    return CalibrationComparison(
        matches=matches,
        missed_reference_timestamps=tuple(
            value for index, value in enumerate(references) if index not in matched_refs
        ),
        unmatched_detection_timestamps=tuple(
            value for index, value in enumerate(detections) if index not in matched_detections
        ),
    )
