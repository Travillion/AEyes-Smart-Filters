"""Routing helpers for the isolated selective-transfer prototype.

This module deliberately does not alter the production movie-analysis path.
"""
from __future__ import annotations

from collections.abc import Iterable
from dataclasses import replace

from aeyes.analysis.sampling_plan import FrameKey, SelectiveTransferPlan
from aeyes.analysis.windows import AnalysisWindow
from aeyes.video.sampler import SampledFrame


def frame_key(frame: SampledFrame) -> FrameKey:
    """Return the stable source identity carried through the NUT transport."""
    return FrameKey(frame.pts, frame.time_base)


def route_planned_frames(
    plan: SelectiveTransferPlan,
    metadata_windows: tuple[AnalysisWindow, ...],
    frames: Iterable[SampledFrame],
) -> tuple[AnalysisWindow[SampledFrame], ...]:
    """Validate a selective image pass and route frames back to their windows.

    The image pass must return exactly the planned source-frame identities.
    Each unique image is decoded once, then shared by every window that selected
    that source frame. Per-window indices are reset to match the existing
    iterative-pipeline input convention.
    """
    if len(metadata_windows) != len(plan.windows):
        raise ValueError("Metadata windows do not match the transfer plan.")
    expected = {item.key: item for item in plan.frames}
    by_key: dict[FrameKey, SampledFrame] = {}

    for frame in frames:
        key = frame_key(frame)
        if key not in expected:
            raise ValueError(f"Selective image pass returned an unplanned frame: {key}.")
        if key in by_key:
            raise ValueError(f"Selective image pass returned a duplicate frame: {key}.")
        planned = expected[key]
        if (frame.width, frame.height) != (planned.width, planned.height):
            raise ValueError(f"Frame dimensions changed for source frame {key}.")
        if frame.timestamp != planned.timestamp:
            raise ValueError(f"Frame timestamp changed for source frame {key}.")
        by_key[key] = frame

    missing = set(expected).difference(by_key)
    if missing:
        raise ValueError(
            f"Selective image pass omitted {len(missing)} planned source frame(s)."
        )

    routed = []
    for selection, metadata_window in zip(plan.windows, metadata_windows):
        if selection.window_index != metadata_window.index:
            raise ValueError("Metadata window order does not match the transfer plan.")
        routed_frames = tuple(
            replace(by_key[key], index=index)
            for index, key in enumerate(selection.frame_keys)
        )
        routed.append(
            AnalysisWindow(
                index=selection.window_index,
                time_range=metadata_window.time_range,
                frames=routed_frames,
            )
        )
    return tuple(routed)
