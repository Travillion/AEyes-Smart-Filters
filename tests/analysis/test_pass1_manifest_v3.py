from decimal import Decimal
from fractions import Fraction

import numpy as np
import pytest

from aeyes.analysis.pass1_manifest_v3 import (
    ManifestFrameRole,
    Pass1InputManifest,
    Pass1ManifestEntry,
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
        primary_region_end=Decimal(12),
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
        primary_region_end=Decimal(6),
    )

    assert manifest.to_json() == (
        '{"images":[{"role":"target","frame_id":"F001"},'
        '{"role":"target","frame_id":"F002"},{"role":"context"}]}'
    )
    assert manifest.frames == frames


def test_frame_id_resolves_to_exact_target_frame_in_its_request_manifest():
    frames = (make_frame(0, "0"), make_frame(1, "3"), make_frame(2, "12"))
    manifest = build_pass1_input_manifest(
        make_window(frames),
        primary_region_end=Decimal("12"),
    )

    assert manifest.frame_for_id("F002") is frames[1]
    with pytest.raises(KeyError, match="Unknown assessment-target"):
        manifest.frame_for_id("F003")


def test_each_request_assigns_ids_independently_of_other_sampling_results():
    original_samples = (make_frame(0, "0"), make_frame(1, "3"))
    changed_samples = (make_frame(20, "1.5"), make_frame(21, "7.5"))

    original_manifest = build_pass1_input_manifest(
        make_window(original_samples),
        primary_region_end=Decimal(15),
    )
    resumed_manifest = build_pass1_input_manifest(
        make_window(changed_samples),
        primary_region_end=Decimal("15"),
    )

    assert original_manifest.target_frame_ids == ("F001", "F002")
    assert resumed_manifest.target_frame_ids == ("F001", "F002")
    assert original_manifest.frame_for_id("F001") is original_samples[0]
    assert resumed_manifest.frame_for_id("F001") is changed_samples[0]
    assert original_manifest.frame_for_id("F001") is not resumed_manifest.frame_for_id("F001")


def test_context_frames_do_not_consume_request_local_target_ids():
    frames = (
        make_frame(0, "12"),
        make_frame(1, "13"),
        make_frame(2, "14"),
    )
    manifest = build_pass1_input_manifest(
        make_window(frames),
        primary_region_end=Decimal(14),
    )

    assert manifest.target_frame_ids == ("F001", "F002")
    assert manifest.entries[0].frame_id == "F001"
    assert manifest.entries[1].frame_id == "F002"
    assert manifest.entries[2].frame_id is None
    assert manifest.frame_for_id("F001") is frames[0]
    assert manifest.frame_for_id("F002") is frames[1]
    assert manifest.context_frames == (frames[2],)


def test_frames_with_same_timing_metadata_are_distinct_request_attachments():
    frames = (
        make_frame(0, "3", pts=72),
        make_frame(1, "3", pts=72),
    )
    manifest = build_pass1_input_manifest(
        make_window(frames),
        primary_region_end=Decimal("15"),
    )

    assert manifest.target_frame_ids == ("F001", "F002")
    assert manifest.frame_for_id("F001") is frames[0]
    assert manifest.frame_for_id("F002") is frames[1]


def test_same_frame_object_cannot_be_attached_twice():
    frame = make_frame(0, "3", pts=72)
    with pytest.raises(ValueError, match="same sampled frame object"):
        build_pass1_input_manifest(
            make_window((frame, frame)),
            primary_region_end=Decimal("15"),
        )


def test_manifest_rejects_out_of_order_frames():
    frames = (make_frame(1, "3"), make_frame(0, "0"))
    with pytest.raises(ValueError, match="ordered by actual movie timestamp"):
        build_pass1_input_manifest(
            make_window(frames),
            primary_region_end=Decimal("15"),
        )


@pytest.mark.parametrize("primary_end", [Decimal(0), Decimal(-1), Decimal(16)])
def test_manifest_rejects_invalid_primary_region_boundary(primary_end):
    with pytest.raises(ValueError, match="Primary-region end"):
        build_pass1_input_manifest(
            make_window((make_frame(0, "0"),)),
            primary_region_end=primary_end,
        )


def test_manifest_rejects_empty_window():
    with pytest.raises(ValueError, match="no sampled frames"):
        build_pass1_input_manifest(
            make_window(()),
            primary_region_end=Decimal("12"),
        )


def test_manifest_rejects_window_with_no_assessment_targets():
    with pytest.raises(ValueError, match="Primary-region end"):
        build_pass1_input_manifest(
            make_window((make_frame(0, "0"),)),
            primary_region_end=Decimal("0"),
        )


def test_manifest_requires_at_least_one_target_entry():
    context = make_frame(0, "12")
    entry = Pass1ManifestEntry(ManifestFrameRole.CONTEXT, None, context)
    with pytest.raises(ValueError, match="at least one target"):
        Pass1InputManifest((entry,))
