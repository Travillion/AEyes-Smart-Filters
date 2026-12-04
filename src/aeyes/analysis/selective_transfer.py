"""Plan, decode, and route bounded initial-image batches for Pass 1."""
from __future__ import annotations

from collections.abc import Iterable, Iterator
from dataclasses import replace
from pathlib import Path

from aeyes.analysis.sampling_plan import (
    FrameKey,
    SelectiveTransferPlan,
    plan_initial_frame_transfer,
)
from aeyes.analysis.windows import AnalysisWindow
from aeyes.video.sampler import (
    SampledFrame,
    SampledFrameMetadata,
    iter_scheduled_frames,
)


def frame_key(frame: SampledFrame) -> FrameKey:
    """Return the stable source identity carried through the NUT transport."""
    return FrameKey(frame.pts, frame.time_base)


def route_planned_frames(
    plan: SelectiveTransferPlan,
    metadata_windows: tuple[AnalysisWindow[SampledFrameMetadata], ...],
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
            replace(
                by_key[key],
                index=index,
                requested_timestamp=expected[key].requested_timestamp,
            )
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



DEFAULT_MAX_INITIAL_IMAGES_PER_BATCH = 32


def iter_selective_analysis_windows(
    media_path: str | Path,
    metadata_windows: Iterable[AnalysisWindow[SampledFrameMetadata]],
    *,
    decoder: str,
    image_budget: int,
    max_images_per_batch: int = DEFAULT_MAX_INITIAL_IMAGES_PER_BATCH,
) -> Iterator[AnalysisWindow[SampledFrame]]:
    """Yield image-bearing windows from bounded, chronological transfer batches.

    Metadata for the full analysis range is inexpensive to retain. Pixel data
    is not: each batch plans the exact existing per-window initial selections,
    transfers their deduplicated source frames once, routes them back to their
    windows, and releases the batch before loading the next one.

    The limit is intentionally lower than the D3D11VA expression limit. It
    bounds temporary NUT output and resident RGB image memory for long movies.
    """
    if (
        isinstance(max_images_per_batch, bool)
        or not isinstance(max_images_per_batch, int)
        or max_images_per_batch < 1
    ):
        raise ValueError("Maximum initial images per batch must be a positive integer.")

    batch = []
    batch_plan = None

    def load_batch(
        windows: tuple[AnalysisWindow[SampledFrameMetadata], ...],
        plan: SelectiveTransferPlan,
    ) -> tuple[AnalysisWindow[SampledFrame], ...]:
        images = tuple(iter_scheduled_frames(media_path, plan.schedule, decoder=decoder))
        return route_planned_frames(plan, windows, images)

    for window in metadata_windows:
        candidate = (*batch, window)
        candidate_plan = plan_initial_frame_transfer(
            candidate, image_budget=image_budget
        )
        if len(candidate_plan.frames) > max_images_per_batch:
            if not batch or batch_plan is None:
                raise ValueError(
                    f"One analysis window requires more than {max_images_per_batch} "
                    "initial images; increase the batch limit."
                )
            routed = load_batch(tuple(batch), batch_plan)
            for routed_window in routed:
                yield routed_window
            del routed
            batch = [window]
            batch_plan = plan_initial_frame_transfer(
                batch, image_budget=image_budget
            )
            if len(batch_plan.frames) > max_images_per_batch:
                raise ValueError(
                    f"One analysis window requires {len(batch_plan.frames)} initial "
                    f"images, exceeding the batch limit of {max_images_per_batch}."
                )
        else:
            batch.append(window)
            batch_plan = candidate_plan

    if batch and batch_plan is not None:
        routed = load_batch(tuple(batch), batch_plan)
        for routed_window in routed:
            yield routed_window
        del routed
