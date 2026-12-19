from __future__ import annotations

import pytest

from aeyes.project.semantics import (
    block_builder_hash,
    frame_set_hash,
    handoff_hash,
    pass2_result_hash,
    range_selection_hash,
)


def test_frame_set_hash_uses_ordered_stream_pts_membership():
    members = [
        {"ordinal": 0, "stream_id": "v", "pts": -10},
        {"ordinal": 1, "stream_id": "v", "pts": 20},
    ]
    first = frame_set_hash("p", "s", "dsa_input", members)
    reordered = [
        {"ordinal": 0, "stream_id": "v", "pts": 20},
        {"ordinal": 1, "stream_id": "v", "pts": -10},
    ]
    second = frame_set_hash("p", "s", "dsa_input", reordered)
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


def test_pass2_result_hash_tracks_selected_boundary_and_method():
    boundaries = [{
        "ordinal": 0,
        "boundary_type": "start",
        "keep_frame_id": "keep",
        "cut_frame_id": "cut",
        "selected_frame_id": "keep",
        "selected_pts": 100,
        "method": "block_builder_fallback",
        "invocation_id": None,
    }]
    first = pass2_result_hash("handoff", "blocks", boundaries, [])
    boundaries[0]["selected_pts"] = 101
    assert first != pass2_result_hash("handoff", "blocks", boundaries, [])


def test_pass2_result_rejects_non_positive_cut_interval():
    with pytest.raises(ValueError, match="positive"):
        pass2_result_hash("handoff", "blocks", [], [{
            "ordinal": 0,
            "start_pts": 10,
            "end_pts": 10,
            "time_base_num": 1,
            "time_base_den": 1000,
        }])


def test_semantic_integer_fields_reject_boolean_values_as_type_errors():
    with pytest.raises(TypeError, match="must be an integer"):
        frame_set_hash("p", "s", "dsa_input", [
            {"ordinal": 0, "stream_id": "v", "pts": True}
        ])


def test_pass2_result_hash_requires_invocation_only_for_vision_boundaries():
    base = {
        "ordinal": 0,
        "boundary_type": "start",
        "keep_frame_id": "keep",
        "cut_frame_id": "cut",
        "selected_frame_id": "keep",
        "selected_pts": 100,
        "method": "vision",
        "invocation_id": None,
    }
    with pytest.raises(ValueError, match="invocation_id"):
        pass2_result_hash("handoff", "blocks", [base], [])
    base["invocation_id"] = "inv-1"
    assert pass2_result_hash("handoff", "blocks", [base], [])
    base["method"] = "scdet"
    with pytest.raises(ValueError, match="cannot reference an invocation"):
        pass2_result_hash("handoff", "blocks", [base], [])
