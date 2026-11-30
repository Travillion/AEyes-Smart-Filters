from __future__ import annotations

from decimal import Decimal
from fractions import Fraction

import numpy as np

from aeyes.analysis.selection import (
    diversity_aware_frames,
    evenly_spaced_frames,
    sharpness_aware_frames,
)
from aeyes.video.sampler import SampledFrame


def make_frame(index: int, image: np.ndarray | None = None) -> SampledFrame:
    pixels = image if image is not None else np.full((24, 32, 3), index, dtype=np.uint8)
    return SampledFrame(
        index=index,
        requested_timestamp=Decimal(index) / Decimal(6),
        timestamp=Decimal(index) / Decimal(6),
        pts=index,
        time_base=Fraction(1, 24),
        width=pixels.shape[1],
        height=pixels.shape[0],
        image=pixels,
    )


def test_evenly_spaced_selection_preserves_endpoints() -> None:
    frames = tuple(make_frame(index) for index in range(30))
    selected = evenly_spaced_frames(frames, 4)
    assert [frame.index for frame in selected] == [0, 9, 19, 29]


def test_sharpness_selection_chooses_sharp_candidate_in_each_bin() -> None:
    blurred = np.full((24, 32, 3), 100, dtype=np.uint8)
    sharp = blurred.copy()
    sharp[::2, ::2] = 255
    frames = tuple(
        make_frame(index, sharp if index in (2, 7, 12, 17) else blurred)
        for index in range(20)
    )

    selected = sharpness_aware_frames(frames, 4)
    assert [frame.index for frame in selected] == [2, 7, 12, 17]


def test_sharpness_selection_does_not_drop_dark_or_blurry_only_bins() -> None:
    frames = tuple(
        make_frame(index, np.zeros((24, 32, 3), dtype=np.uint8))
        for index in range(8)
    )
    selected = sharpness_aware_frames(frames, 4)
    assert len(selected) == 4
    assert [frame.index for frame in selected] == [0, 2, 4, 6]


def test_diversity_selection_returns_temporally_ordered_unique_frames() -> None:
    images = []
    for index in range(24):
        image = np.zeros((24, 32, 3), dtype=np.uint8)
        image[:, : index + 1] = 255
        images.append(image)
    frames = tuple(make_frame(index, image) for index, image in enumerate(images))

    selected = diversity_aware_frames(frames, 6)
    assert len(selected) == 6
    assert [frame.timestamp for frame in selected] == sorted(frame.timestamp for frame in selected)
    assert len({frame.index for frame in selected}) == 6


def test_all_selectors_handle_empty_and_under_limit_inputs() -> None:
    for selector in (evenly_spaced_frames, sharpness_aware_frames, diversity_aware_frames):
        assert selector((), 12) == ()
        frames = tuple(make_frame(index) for index in range(5))
        assert selector(frames, 12) == frames
