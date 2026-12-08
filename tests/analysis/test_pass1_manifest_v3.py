from dataclasses import replace
from decimal import Decimal
from fractions import Fraction

import numpy as np
import pytest

from aeyes.analysis.pass1_manifest_v3 import (
    FrameIdRegistry,
    ManifestFrameRole,
    Pass1InputManifest,
    SampledFrameIdentity,
    build_pass1_input_manifest,
)
from aeyes.analysis.windows import AnalysisWindow
from aeyes.video.sampler import SampledFrame
from aeyes.video.timestamps import TimeRange


def make_frame(index: int, timestamp: str, *, pts: int | None = None) -> SampledFrame:
    return SampledFrame(
        index=index,
        requested_timestamp=Decimal(timestamp),
        timestamp=Decimal(timestamp),
        pts=index if pts is None else pts,
        time_base=Fraction(1, 1000),
        width=2,
        height=2,
        image=np.full((2, 2, 3), index, dtype=np.uint8),
    )


def make_window(
    frames: tuple[SampledFrame, ...],
    *,
    index: int = 0,
    start: str = "0",
    end: str = "15",
) -> AnalysisWindow[SampledFrame]:
    return AnalysisWindow(
        index=index,
        time_range=TimeRange(Decimal(start), Decimal(end)),
        frames=frames,
    )


def test_manifest_preserves_attachment_order_and_separates_targets_from_context():
    frames = (
        make_frame(0, "0"),
        make_frame(1, "3"),
        make_frame(2, "12"),
        make_frame(3, "14"),
    )
    manifest = build_pass1_input_manifest(
        make_window(frames),
        primary_region_end=Decimal("12"),
        frame_ids=FrameIdRegistry(),
    )

    assert manifest.frames == frames
    assert manifest.target_frames == frames[:2]
    assert manifest.context_frames == frames[2:]
    assert [entry.role for entry in manifest.entries] == [
        ManifestFrameRole.TARGET,
        ManifestFrameRole.TARGET,
        ManifestFrameRole.CONTEXT,
        ManifestFrameRole.CONTEXT,
    ]
    assert manifest.target_frame_ids == ("F001", "F002")
    assert [entry.to_dict() for entry in manifest.entries] == [
        {"role": "target", "frame_id": "F001"},
        {"role": "target", "frame_id": "F002"},
        {"role": "context"},
        {"role": "context"},
    ]


def test_manifest_json_maps_each_entry_to_image_by_shared_attachment_order():
    frames = (make_frame(0, "0"), make_frame(1, "3"), make_frame(2, "12"))
    manifest = build_pass1_input_manifest(
        make_window(frames),
        primary_region_end=Decimal("6"),
        frame_ids=FrameIdRegistry(),
    )

    assert manifest.to_json() == (
        '{"images":[{"role":"target","frame_id":"F001"},'
        '{"role":"target","frame_id":"F002"},{"role":"context"}]}'
    )
    assert manifest.frames == frames


def test_frame_id_resolves_to_exact_target_frame_not_a_position_or_timestamp():
    frames = (make_frame(0, "0"), make_frame(1, "3"), make_frame(2, "12"))
    manifest = build_pass1_input_manifest(
        make_window(frames),
        primary_region_end=Decimal("12"),
        frame_ids=FrameIdRegistry(),
    )

    assert manifest.frame_for_id("F002") is frames[1]
    with pytest.raises(KeyError, match="Unknown assessment-target"):
        manifest.frame_for_id("F003")


def test_frame_ids_remain_stable_when_sample_index_changes_between_turns():
    original = make_frame(7, "4.25", pts=102)
    reindexed = replace(original, index=999)
    registry = FrameIdRegistry()

    first_id = registry.assign(original)
    second_id = registry.assign(reindexed)

    assert first_id == second_id == "F001"
    assert len(registry) == 1
    assert SampledFrameIdentity.from_frame(original) == SampledFrameIdentity.from_frame(
        reindexed
    )


def test_shared_overlap_frame_is_context_then_target_with_the_same_stable_identity():
    shared = make_frame(4, "12", pts=288)
    registry = FrameIdRegistry()
    first_window = make_window(
        (make_frame(0, "0"), make_frame(1, "6"), shared),
        index=0,
        start="0",
        end="15",
    )
    successor_window = make_window(
        (shared, make_frame(5, "18")),
        index=1,
        start="12",
        end="27",
    )

    first_manifest = build_pass1_input_manifest(
        first_window,
        primary_region_end=Decimal("12"),
        frame_ids=registry,
    )
    successor_manifest = build_pass1_input_manifest(
        successor_window,
        primary_region_end=Decimal("24"),
        frame_ids=registry,
    )

    assert first_manifest.entries[-1].role is ManifestFrameRole.CONTEXT
    assert first_manifest.entries[-1].frame_id is None
    assert successor_manifest.entries[0].role is ManifestFrameRole.TARGET
    assert successor_manifest.target_frame_ids[0] == registry.assign(shared)
    assert successor_manifest.frame_for_id(registry.assign(shared)) is shared


def test_same_timestamp_with_distinct_source_pts_receives_distinct_ids():
    frames = (
        make_frame(0, "3", pts=72),
        make_frame(1, "3", pts=73),
    )
    manifest = build_pass1_input_manifest(
        make_window(frames),
        primary_region_end=Decimal("15"),
        frame_ids=FrameIdRegistry(),
    )

    assert manifest.target_frame_ids == ("F001", "F002")


def test_duplicate_source_frame_cannot_be_attached_twice():
    frame = make_frame(0, "3", pts=72)
    duplicate = replace(frame, index=100)
    with pytest.raises(ValueError, match="cannot be attached more than once"):
        build_pass1_input_manifest(
            make_window((frame, duplicate)),
            primary_region_end=Decimal("15"),
            frame_ids=FrameIdRegistry(),
        )


def test_manifest_rejects_out_of_order_frames():
    frames = (make_frame(1, "3"), make_frame(0, "0"))
    with pytest.raises(ValueError, match="ordered by actual movie timestamp"):
        build_pass1_input_manifest(
            make_window(frames),
            primary_region_end=Decimal("15"),
            frame_ids=FrameIdRegistry(),
        )


@pytest.mark.parametrize("primary_end", [Decimal("0"), Decimal("-1"), Decimal("16")])
def test_manifest_rejects_invalid_primary_region_boundary(primary_end):
    with pytest.raises(ValueError, match="Primary-region end"):
        build_pass1_input_manifest(
            make_window((make_frame(0, "0"),)),
            primary_region_end=primary_end,
            frame_ids=FrameIdRegistry(),
        )


def test_manifest_rejects_empty_window():
    with pytest.raises(ValueError, match="no sampled frames"):
        build_pass1_input_manifest(
            make_window(()),
            primary_region_end=Decimal("12"),
            frame_ids=FrameIdRegistry(),
        )


def test_manifest_rejects_window_with_no_assessment_targets():
    with pytest.raises(ValueError, match="Primary-region end"):
        build_pass1_input_manifest(
            make_window((make_frame(0, "0"),)),
            primary_region_end=Decimal("0"),
            frame_ids=FrameIdRegistry(),
        )


def test_manifest_requires_at_least_one_target_entry():
    context = make_frame(0, "12")
    entry = __import__(
        "aeyes.analysis.pass1_manifest_v3", fromlist=["Pass1ManifestEntry"]
    ).Pass1ManifestEntry(ManifestFrameRole.CONTEXT, None, context)
    with pytest.raises(ValueError, match="at least one target"):
        Pass1InputManifest((entry,))
