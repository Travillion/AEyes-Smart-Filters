from decimal import Decimal
from fractions import Fraction

import numpy as np
import pytest

from aeyes.analysis.shot_detection import (
    ShotDetectionConfig,
    ShotDetectionStatus,
    assess_shot_boundary,
    compare_frames,
)
from aeyes.video.sampler import SampledFrame


def make_frame(index: int, timestamp: str, image: np.ndarray) -> SampledFrame:
    return SampledFrame(
        index=index,
        requested_timestamp=Decimal(timestamp),
        timestamp=Decimal(timestamp),
        pts=index,
        time_base=Fraction(1, 24),
        width=image.shape[1],
        height=image.shape[0],
        image=image.astype(np.uint8),
    )


def stable_image(value: int, seed: int) -> np.ndarray:
    rng = np.random.default_rng(seed)
    noise = rng.integers(-2, 3, size=(32, 48, 3))
    return np.clip(value + noise, 0, 255).astype(np.uint8)


def test_hard_cut_is_detected_with_stable_context_on_both_sides():
    frames = [
        make_frame(0, "0.0", stable_image(25, 1)),
        make_frame(1, "0.1", stable_image(27, 2)),
        make_frame(2, "0.2", stable_image(24, 3)),
        make_frame(3, "0.3", stable_image(220, 4)),
        make_frame(4, "0.4", stable_image(218, 5)),
        make_frame(5, "0.5", stable_image(221, 6)),
    ]

    result = assess_shot_boundary(frames, Decimal("0.3"))

    assert result.status == ShotDetectionStatus.TRANSITION
    assert result.transition_timestamp == Decimal("0.3")
    assert result.candidate_metrics is not None
    assert result.candidate_metrics.change_score > 0.42


def test_continuous_camera_motion_is_not_accepted_as_a_shot_cut():
    frames = []
    for index in range(8):
        image = np.zeros((32, 48, 3), dtype=np.uint8)
        image[:, :, :] = 30 + index * 20
        frames.append(make_frame(index, str(index / 10), image))

    result = assess_shot_boundary(frames, Decimal("0.4"))

    assert result.status != ShotDetectionStatus.TRANSITION
    assert result.transition_timestamp is None


def test_single_frame_flash_is_ambiguous_not_a_shot_cut():
    dark = np.full((32, 48, 3), 35, dtype=np.uint8)
    flash = np.full((32, 48, 3), 250, dtype=np.uint8)
    frames = [
        make_frame(0, "0.0", dark),
        make_frame(1, "0.1", dark.copy()),
        make_frame(2, "0.2", dark.copy()),
        make_frame(3, "0.3", flash),
        make_frame(4, "0.4", dark.copy()),
        make_frame(5, "0.5", dark.copy()),
    ]

    result = assess_shot_boundary(frames, Decimal("0.3"))

    assert result.status == ShotDetectionStatus.AMBIGUOUS
    assert result.transition_timestamp is None


def test_low_change_is_not_a_transition():
    frames = [
        make_frame(index, str(index / 10), stable_image(100 + index, index))
        for index in range(6)
    ]

    result = assess_shot_boundary(frames, Decimal("0.3"))

    assert result.status == ShotDetectionStatus.NO_TRANSITION
    assert result.transition_timestamp is None


def test_candidate_without_two_sided_context_is_ambiguous():
    frames = [
        make_frame(0, "0.0", stable_image(20, 1)),
        make_frame(1, "0.1", stable_image(22, 2)),
        make_frame(2, "0.2", stable_image(220, 3)),
    ]

    result = assess_shot_boundary(frames, Decimal("0.2"))

    assert result.status == ShotDetectionStatus.AMBIGUOUS
    assert result.transition_timestamp is None


def test_frames_must_be_chronological():
    frames = [
        make_frame(0, "0.0", stable_image(20, 1)),
        make_frame(1, "0.2", stable_image(22, 2)),
        make_frame(2, "0.1", stable_image(220, 3)),
        make_frame(3, "0.3", stable_image(220, 4)),
    ]

    with pytest.raises(ValueError, match="strictly increasing"):
        assess_shot_boundary(frames, Decimal("0.2"))


def test_pair_metrics_include_three_independent_signals():
    left = make_frame(0, "0.0", stable_image(15, 1))
    right = make_frame(1, "0.1", stable_image(230, 2))

    metrics = compare_frames(left, right)

    assert metrics.pixel_difference > 0
    assert metrics.histogram_distance > 0
    assert metrics.structural_change > 0
    assert 0 <= metrics.change_score <= 1


def test_config_rejects_weak_consistency_ratio():
    with pytest.raises(ValueError, match="greater than one"):
        ShotDetectionConfig(minimum_consistency_ratio=1)
