from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum
from statistics import median

import numpy as np
from numpy.typing import NDArray

from aeyes.video.sampler import SampledFrame


class ShotDetectionStatus(StrEnum):
    """Deterministic outcome of local shot-boundary analysis."""

    TRANSITION = "transition"
    NO_TRANSITION = "no_transition"
    AMBIGUOUS = "ambiguous"


@dataclass(frozen=True)
class ShotDetectionConfig:
    """Versioned, deliberately conservative thresholds for the prototype."""

    min_context_frames_per_side: int = 2
    histogram_bins: int = 32
    minimum_change_score: float = 0.42
    maximum_side_change_score: float = 0.14
    minimum_consistency_ratio: float = 3.0
    algorithm_version: str = "pass2-shot-analysis-0.1.0"

    def __post_init__(self) -> None:
        if (
            isinstance(self.min_context_frames_per_side, bool)
            or not isinstance(self.min_context_frames_per_side, int)
            or self.min_context_frames_per_side < 2
        ):
            raise ValueError("At least two context frames per side are required.")
        if (
            isinstance(self.histogram_bins, bool)
            or not isinstance(self.histogram_bins, int)
            or self.histogram_bins < 2
        ):
            raise ValueError("At least two integer histogram bins are required.")
        if not isinstance(self.algorithm_version, str) or not self.algorithm_version.strip():
            raise ValueError("An algorithm version is required.")
        if not 0 <= self.minimum_change_score <= 1:
            raise ValueError("Minimum change score must be between zero and one.")
        if not 0 <= self.maximum_side_change_score <= 1:
            raise ValueError("Maximum side change score must be between zero and one.")
        if self.minimum_consistency_ratio <= 1:
            raise ValueError("Minimum consistency ratio must be greater than one.")


@dataclass(frozen=True)
class ShotPairMetrics:
    left_timestamp: Decimal
    right_timestamp: Decimal
    pixel_difference: float
    histogram_distance: float
    structural_change: float
    change_score: float


@dataclass(frozen=True)
class ShotBoundaryAssessment:
    status: ShotDetectionStatus
    candidate_timestamp: Decimal
    transition_timestamp: Decimal | None
    candidate_metrics: ShotPairMetrics | None
    left_consistency: float | None
    right_consistency: float | None
    consistency_ratio: float | None
    algorithm_version: str
    reason: str


def _grayscale(image: NDArray[np.uint8]) -> NDArray[np.float64]:
    pixels = image.astype(np.float64)
    if pixels.ndim != 3 or pixels.shape[2] != 3:
        raise ValueError("Shot analysis expects RGB frames with three channels.")
    return pixels[:, :, 0] * 0.2126 + pixels[:, :, 1] * 0.7152 + pixels[:, :, 2] * 0.0722


def _histogram_distance(
    left: NDArray[np.uint8],
    right: NDArray[np.uint8],
    bins: int,
) -> float:
    distances = []
    for channel in range(3):
        left_hist = np.histogram(left[:, :, channel], bins=bins, range=(0, 256))[0]
        right_hist = np.histogram(right[:, :, channel], bins=bins, range=(0, 256))[0]
        left_hist = left_hist.astype(np.float64) / left_hist.sum()
        right_hist = right_hist.astype(np.float64) / right_hist.sum()
        denominator = left_hist + right_hist
        valid = denominator > 0
        distance = 0.5 * np.sum(((left_hist[valid] - right_hist[valid]) ** 2) / denominator[valid])
        distances.append(float(distance))
    return float(np.mean(distances))


def _structural_change(
    left: NDArray[np.uint8],
    right: NDArray[np.uint8],
) -> float:
    left_gray = _grayscale(left)
    right_gray = _grayscale(right)
    if left_gray.shape != right_gray.shape:
        return 1.0

    c1 = 6.5025
    c2 = 58.5225
    left_mean = float(left_gray.mean())
    right_mean = float(right_gray.mean())
    left_variance = float(left_gray.var())
    right_variance = float(right_gray.var())
    covariance = float(((left_gray - left_mean) * (right_gray - right_mean)).mean())
    numerator = (2 * left_mean * right_mean + c1) * (2 * covariance + c2)
    denominator = (left_mean**2 + right_mean**2 + c1) * (left_variance + right_variance + c2)
    similarity = numerator / denominator if denominator else 1.0
    return float(np.clip(1.0 - similarity, 0.0, 1.0))


def compare_frames(
    left: SampledFrame,
    right: SampledFrame,
    *,
    histogram_bins: int = 32,
) -> ShotPairMetrics:
    """Measure three complementary visual changes between adjacent source frames."""
    if right.timestamp <= left.timestamp:
        raise ValueError("Shot-analysis frames must be in strictly increasing timestamp order.")
    if left.image.shape != right.image.shape:
        pixel_difference = 1.0
    else:
        pixel_difference = float(
            np.abs(left.image.astype(np.int16) - right.image.astype(np.int16)).mean() / 255.0
        )
    histogram_distance = _histogram_distance(left.image, right.image, histogram_bins)
    structural_change = _structural_change(left.image, right.image)
    change_score = float(
        np.clip(
            0.40 * pixel_difference + 0.35 * histogram_distance + 0.25 * structural_change,
            0.0,
            1.0,
        )
    )
    return ShotPairMetrics(
        left_timestamp=left.timestamp,
        right_timestamp=right.timestamp,
        pixel_difference=pixel_difference,
        histogram_distance=histogram_distance,
        structural_change=structural_change,
        change_score=change_score,
    )


def assess_shot_boundary(
    frames: Sequence[SampledFrame],
    candidate_timestamp: Decimal,
    config: ShotDetectionConfig | None = None,
) -> ShotBoundaryAssessment:
    """Assess one candidate transition using context on both sides.

    The candidate is the first frame timestamp at or after the requested
    boundary. A transition is accepted only when the cross-boundary change is
    strong and both adjacent shots are internally stable. This is boundary
    evidence only; it does not classify objectionable content or set cut policy.
    """
    settings = config or ShotDetectionConfig()
    ordered = tuple(frames)
    if not candidate_timestamp.is_finite():
        raise ValueError("Candidate timestamp must be finite.")
    if len(ordered) < settings.min_context_frames_per_side * 2:
        return ShotBoundaryAssessment(
            status=ShotDetectionStatus.AMBIGUOUS,
            candidate_timestamp=candidate_timestamp,
            transition_timestamp=None,
            candidate_metrics=None,
            left_consistency=None,
            right_consistency=None,
            consistency_ratio=None,
            algorithm_version=settings.algorithm_version,
            reason="Insufficient frames to establish temporal consistency on both sides.",
        )
    if any(
        ordered[index].timestamp >= ordered[index + 1].timestamp
        for index in range(len(ordered) - 1)
    ):
        raise ValueError("Shot-analysis frames must be in strictly increasing timestamp order.")

    right_index = next(
        (index for index, frame in enumerate(ordered) if frame.timestamp >= candidate_timestamp),
        None,
    )
    context = settings.min_context_frames_per_side
    if right_index is None or right_index < context or len(ordered) - right_index < context:
        return ShotBoundaryAssessment(
            status=ShotDetectionStatus.AMBIGUOUS,
            candidate_timestamp=candidate_timestamp,
            transition_timestamp=None,
            candidate_metrics=None,
            left_consistency=None,
            right_consistency=None,
            consistency_ratio=None,
            algorithm_version=settings.algorithm_version,
            reason="Candidate lacks the required number of frames on both sides.",
        )

    pair_metrics = tuple(
        compare_frames(
            ordered[index],
            ordered[index + 1],
            histogram_bins=settings.histogram_bins,
        )
        for index in range(len(ordered) - 1)
    )
    candidate_pair = pair_metrics[right_index - 1]
    left_scores = [
        pair.change_score for pair in pair_metrics[max(0, right_index - context) : right_index - 1]
    ]
    right_scores = [
        pair.change_score for pair in pair_metrics[right_index : right_index + context - 1]
    ]
    if len(left_scores) < context - 1 or len(right_scores) < context - 1:
        return ShotBoundaryAssessment(
            status=ShotDetectionStatus.AMBIGUOUS,
            candidate_timestamp=candidate_timestamp,
            transition_timestamp=None,
            candidate_metrics=candidate_pair,
            left_consistency=None,
            right_consistency=None,
            consistency_ratio=None,
            algorithm_version=settings.algorithm_version,
            reason="Insufficient within-shot comparisons for consistency checks.",
        )

    left_consistency = float(median(left_scores))
    right_consistency = float(median(right_scores))
    side_consistency = max(left_consistency, right_consistency)
    ratio = candidate_pair.change_score / max(side_consistency, 0.01)

    if candidate_pair.change_score < settings.minimum_change_score:
        status = ShotDetectionStatus.NO_TRANSITION
        reason = "Cross-boundary visual change is below the transition threshold."
    elif (
        side_consistency <= settings.maximum_side_change_score
        and ratio >= settings.minimum_consistency_ratio
    ):
        status = ShotDetectionStatus.TRANSITION
        reason = "Strong cross-boundary change with stable multi-frame context on both sides."
    else:
        status = ShotDetectionStatus.AMBIGUOUS
        reason = (
            "Visual change is not sufficiently isolated from motion, a flash, "
            "or instability within either adjacent shot."
        )

    return ShotBoundaryAssessment(
        status=status,
        candidate_timestamp=candidate_timestamp,
        transition_timestamp=(
            ordered[right_index].timestamp if status == ShotDetectionStatus.TRANSITION else None
        ),
        candidate_metrics=candidate_pair,
        left_consistency=left_consistency,
        right_consistency=right_consistency,
        consistency_ratio=ratio,
        algorithm_version=settings.algorithm_version,
        reason=reason,
    )



def assess_shot_boundaries(
    frames: Sequence[SampledFrame],
    config: ShotDetectionConfig | None = None,
) -> tuple[ShotBoundaryAssessment, ...]:
    """Assess every archive frame as a possible first frame of a new shot.

    Adjacent-frame metrics are computed once and reused across all candidate
    boundaries. The first and last context-limited frames are omitted because
    they cannot provide the configured context on both sides.
    """
    settings = config or ShotDetectionConfig()
    ordered = tuple(frames)
    context = settings.min_context_frames_per_side
    if any(
        ordered[index].timestamp >= ordered[index + 1].timestamp
        for index in range(len(ordered) - 1)
    ):
        raise ValueError("Shot-analysis frames must be in strictly increasing timestamp order.")
    if len(ordered) < context * 2:
        return ()

    pairs = tuple(
        compare_frames(ordered[index], ordered[index + 1], histogram_bins=settings.histogram_bins)
        for index in range(len(ordered) - 1)
    )
    results = []
    for right_index in range(context, len(ordered) - context + 1):
        candidate_pair = pairs[right_index - 1]
        left_scores = [
            pair.change_score for pair in pairs[right_index - context : right_index - 1]
        ]
        right_scores = [
            pair.change_score for pair in pairs[right_index : right_index + context - 1]
        ]
        if len(left_scores) < context - 1 or len(right_scores) < context - 1:
            continue
        left_consistency = float(median(left_scores))
        right_consistency = float(median(right_scores))
        side_consistency = max(left_consistency, right_consistency)
        ratio = candidate_pair.change_score / max(side_consistency, 0.01)

        if candidate_pair.change_score < settings.minimum_change_score:
            status = ShotDetectionStatus.NO_TRANSITION
            reason = "Cross-boundary visual change is below the transition threshold."
        elif (
            side_consistency <= settings.maximum_side_change_score
            and ratio >= settings.minimum_consistency_ratio
        ):
            status = ShotDetectionStatus.TRANSITION
            reason = "Strong cross-boundary change with stable multi-frame context on both sides."
        else:
            status = ShotDetectionStatus.AMBIGUOUS
            reason = (
                "Visual change is not sufficiently isolated from motion, a flash, "
                "or instability within either adjacent shot."
            )
        results.append(
            ShotBoundaryAssessment(
                status=status,
                candidate_timestamp=ordered[right_index].timestamp,
                transition_timestamp=(
                    ordered[right_index].timestamp
                    if status == ShotDetectionStatus.TRANSITION
                    else None
                ),
                candidate_metrics=candidate_pair,
                left_consistency=left_consistency,
                right_consistency=right_consistency,
                consistency_ratio=ratio,
                algorithm_version=settings.algorithm_version,
                reason=reason,
            )
        )
    return tuple(results)
