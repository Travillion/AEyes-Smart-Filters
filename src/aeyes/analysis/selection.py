from __future__ import annotations

from collections.abc import Callable
from typing import TypeAlias

import numpy as np
from PIL import Image

from aeyes.video.sampler import SampledFrame

FrameSelector: TypeAlias = Callable[[tuple[SampledFrame, ...], int], tuple[SampledFrame, ...]]


def evenly_spaced_frames(
    frames: tuple[SampledFrame, ...], maximum: int
) -> tuple[SampledFrame, ...]:
    """Select evenly spaced frames while preserving the first and last samples."""
    if maximum < 1:
        raise ValueError("Maximum frame count must be positive.")
    if len(frames) <= maximum:
        return tuple(frames)
    if maximum == 1:
        return (frames[len(frames) // 2],)

    last_index = len(frames) - 1
    indices = tuple(index * last_index // (maximum - 1) for index in range(maximum))
    return tuple(frames[index] for index in indices)


def sharpness_aware_frames(
    frames: tuple[SampledFrame, ...], maximum: int
) -> tuple[SampledFrame, ...]:
    """Choose the sharpest candidate in each temporal bin, without rejecting blur."""
    bins = _temporal_bins(frames, maximum)
    return tuple(max(bucket, key=lambda frame: _sharpness_score(frame.image)) for bucket in bins)


def diversity_aware_frames(
    frames: tuple[SampledFrame, ...], maximum: int
) -> tuple[SampledFrame, ...]:
    """Choose temporally distributed frames that add visual information.

    The first bin contributes its middle candidate. Each later bin contributes
    the candidate with the greatest minimum low-resolution RGB distance from
    the frames already selected. This is an inexpensive visual-change heuristic,
    not a semantic understanding of the scene.
    """
    bins = _temporal_bins(frames, maximum)
    selected: list[SampledFrame] = []
    thumbnails: list[np.ndarray] = []

    for bucket in bins:
        if not selected:
            candidate = bucket[len(bucket) // 2]
        else:
            candidate = max(
                bucket,
                key=lambda frame: min(
                    _visual_distance(_thumbnail(frame.image), previous)
                    for previous in thumbnails
                ),
            )
        selected.append(candidate)
        thumbnails.append(_thumbnail(candidate.image))

    return tuple(selected)


def _temporal_bins(
    frames: tuple[SampledFrame, ...], maximum: int
) -> tuple[tuple[SampledFrame, ...], ...]:
    if maximum < 1:
        raise ValueError("Maximum frame count must be positive.")
    if not frames:
        return ()
    count = min(maximum, len(frames))
    return tuple(
        frames[index * len(frames) // count : (index + 1) * len(frames) // count]
        for index in range(count)
    )


def _sharpness_score(image: np.ndarray) -> float:
    """Return variance of a simple 4-neighbor Laplacian on grayscale pixels."""
    gray = image.astype(np.float32).mean(axis=2)
    if min(gray.shape) < 3:
        return 0.0
    center = gray[1:-1, 1:-1]
    laplacian = (
        gray[:-2, 1:-1]
        + gray[2:, 1:-1]
        + gray[1:-1, :-2]
        + gray[1:-1, 2:]
        - 4.0 * center
    )
    return float(np.var(laplacian))


def _thumbnail(image: np.ndarray) -> np.ndarray:
    with Image.fromarray(image) as frame:
        frame.thumbnail((16, 9), Image.Resampling.BILINEAR)
        return np.asarray(frame.convert("RGB"), dtype=np.float32).copy() / 255.0


def _visual_distance(first: np.ndarray, second: np.ndarray) -> float:
    return float(np.mean(np.abs(first - second)))
