from __future__ import annotations

import pytest

from aeyes.project.semantics import (
    block_builder_hash,
    frame_set_hash,
    handoff_hash,
    range_selection_hash,
)


def test_frame_set_hash_uses_ordered_stream_pts_membership():
    members = [
        {"ordinal": 0, "stream_id": "v", "pts": -10},
        {"ordinal": 1, "stream_id": "v", "pts": 20},
    ]
    first = frame_set_hash("p", "s", "dsa_input", members)
    second = frame_set_hash("p", "s", "dsa_input", list(reversed(members)))
    assert first != second


def test_range_selection_hash_includes_padding_and_endpoints():
    entries = [{
        "ordinal": 0,
        "stream_id": "v",
        "start_frame_id": "f1",
        "end_frame_id": "f9",
        "leading_padding": 12,
        "trailing_padding": 18,
    }]
    first = range_selection_hash("p", "s", "inclusive-pts-v1", entries)
    entries[0]["trailing_padding"] = 19
    assert first != range_selection_hash("p", "s", "inclusive-pts-v1", entries)


def test_handoff_hash_includes_actual_frame_origins_and_range_associations():
    frames = [{
        "ordinal": 0,
        "frame_id": "f1",
        "stream_id": "v",
        "pts": 10,
        "origin_type": "analysis",
        "range_entry_ids": ["r1"],
    }]
    first = handoff_hash("p", "s", "range-hash", frames)
    frames[0]["origin_type"] = "padding"
    assert first != handoff_hash("p", "s", "range-hash", frames)


def test_handoff_rejects_duplicate_frame_membership():
    frame = {
        "ordinal": 0,
        "frame_id": "f1",
        "stream_id": "v",
        "pts": 10,
        "origin_type": "analysis",
        "range_entry_ids": ["r1"],
    }
    duplicate = dict(frame, ordinal=1)
    with pytest.raises(ValueError, match="unique"):
        handoff_hash("p", "s", "range-hash", [frame, duplicate])


def test_block_builder_hash_requires_unique_cut_keep_decisions():
    decisions = [
        {"ordinal": 0, "frame_id": "f1", "decision": "KEEP"},
        {"ordinal": 1, "frame_id": "f2", "decision": "CUT"},
    ]
    first = block_builder_hash("handoff-hash", decisions)
    decisions[0]["decision"] = "CUT"
    assert first != block_builder_hash("handoff-hash", decisions)


def test_block_builder_rejects_unknown_decision():
    with pytest.raises(ValueError, match="CUT or KEEP"):
        block_builder_hash("handoff-hash", [
            {"ordinal": 0, "frame_id": "f1", "decision": "maybe"}
        ])


def test_hash_payloads_require_contiguous_ordinals():
    with pytest.raises(ValueError, match="contiguous"):
        frame_set_hash("p", "s", "dsa_input", [
            {"ordinal": 1, "stream_id": "v", "pts": 0}
        ])
