"""Explicit semantic payload builders for immutable AEyes project records."""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from .hashing import semantic_sha256


def _text(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value or value.strip() != value:
        raise ValueError(f"{field} must be a non-empty trimmed string")
    return value


def _integer(value: Any, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{field} must be an integer")
    return value


def _nonnegative_integer(value: Any, field: str) -> int:
    result = _integer(value, field)
    if result < 0:
        raise ValueError(f"{field} must be non-negative")
    return result


def _ordered(records: Sequence[Mapping[str, Any]], label: str) -> list[dict[str, Any]]:
    copied = [dict(record) for record in records]
    ordinals = [_integer(record.get("ordinal"), f"{label}.ordinal") for record in copied]
    if ordinals != list(range(len(copied))):
        raise ValueError(f"{label} ordinals must be contiguous and start at zero")
    return copied


def frame_set_payload(
    project_id: str,
    source_revision_id: str,
    purpose: str,
    members: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    ordered = _ordered(members, "frame_set_member")
    normalized = []
    for item in ordered:
        normalized.append({
            "ordinal": item["ordinal"],
            "stream_id": _text(item.get("stream_id"), "stream_id"),
            "pts": _integer(item.get("pts"), "pts"),
        })
    return {
        "project_id": _text(project_id, "project_id"),
        "source_revision_id": _text(source_revision_id, "source_revision_id"),
        "purpose": _text(purpose, "purpose"),
        "members": normalized,
    }


def range_selection_payload(
    project_id: str,
    source_revision_id: str,
    selection_semantics_version: str,
    entries: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    ordered = _ordered(entries, "range_entry")
    normalized = []
    for item in ordered:
        normalized.append({
            "ordinal": item["ordinal"],
            "stream_id": _text(item.get("stream_id"), "stream_id"),
            "start_frame_id": _text(item.get("start_frame_id"), "start_frame_id"),
            "end_frame_id": _text(item.get("end_frame_id"), "end_frame_id"),
            "leading_padding": _nonnegative_integer(item.get("leading_padding"), "leading_padding"),
            "trailing_padding": _nonnegative_integer(item.get("trailing_padding"), "trailing_padding"),
        })
    return {
        "project_id": _text(project_id, "project_id"),
        "source_revision_id": _text(source_revision_id, "source_revision_id"),
        "selection_semantics_version": _text(selection_semantics_version, "selection_semantics_version"),
        "entries": normalized,
    }


def handoff_payload(
    project_id: str,
    source_revision_id: str,
    range_selection_hash: str,
    frames: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    ordered = _ordered(frames, "handoff_frame")
    normalized = []
    seen_frames: set[str] = set()
    for item in ordered:
        frame_id = _text(item.get("frame_id"), "frame_id")
        if frame_id in seen_frames:
            raise ValueError("Handoff frame membership must be unique")
        seen_frames.add(frame_id)
        origin_type = _text(item.get("origin_type"), "origin_type")
        if origin_type not in {"analysis", "padding", "gap_fill"}:
            raise ValueError("origin_type must be analysis, padding, or gap_fill")
        associations = item.get("range_entry_ids", [])
        if not isinstance(associations, list) or any(not isinstance(x, str) or not x for x in associations):
            raise ValueError("range_entry_ids must be an ordered list of non-empty strings")
        if len(set(associations)) != len(associations):
            raise ValueError("Handoff range associations must be unique per frame")
        normalized.append({
            "ordinal": item["ordinal"],
            "frame_id": frame_id,
            "stream_id": _text(item.get("stream_id"), "stream_id"),
            "pts": _integer(item.get("pts"), "pts"),
            "origin_type": origin_type,
            "range_entry_ids": associations,
        })
    return {
        "project_id": _text(project_id, "project_id"),
        "source_revision_id": _text(source_revision_id, "source_revision_id"),
        "range_selection_hash": _text(range_selection_hash, "range_selection_hash"),
        "frames": normalized,
    }


def block_builder_payload(
    handoff_hash: str,
    decisions: Sequence[Mapping[str, Any]],
    *,
    vocabulary_version: str = "cut-keep-v1",
) -> dict[str, Any]:
    ordered = _ordered(decisions, "block_builder_decision")
    normalized = []
    seen_frames: set[str] = set()
    for item in ordered:
        frame_id = _text(item.get("frame_id"), "frame_id")
        decision = _text(item.get("decision"), "decision")
        if frame_id in seen_frames:
            raise ValueError("Block Builder must contain one decision per frame")
        if decision not in {"CUT", "KEEP"}:
            raise ValueError("Block Builder decision must be CUT or KEEP")
        seen_frames.add(frame_id)
        normalized.append({"ordinal": item["ordinal"], "frame_id": frame_id, "decision": decision})
    return {
        "handoff_hash": _text(handoff_hash, "handoff_hash"),
        "vocabulary_version": _text(vocabulary_version, "vocabulary_version"),
        "decisions": normalized,
    }


def pass2_config_payload(
    project_id: str,
    source_revision_id: str,
    handoff_hash: str,
    block_builder_hash: str,
    configuration: Mapping[str, Any],
) -> dict[str, Any]:
    return {
        "project_id": _text(project_id, "project_id"),
        "source_revision_id": _text(source_revision_id, "source_revision_id"),
        "handoff_hash": _text(handoff_hash, "handoff_hash"),
        "block_builder_hash": _text(block_builder_hash, "block_builder_hash"),
        "configuration": dict(configuration),
    }


def pass2_result_payload(
    handoff_hash: str,
    block_builder_hash: str,
    boundaries: Sequence[Mapping[str, Any]],
    cut_intervals: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    ordered_boundaries = _ordered(boundaries, "pass2_boundary")
    normalized_boundaries = []
    for item in ordered_boundaries:
        boundary_type = _text(item.get("boundary_type"), "boundary_type")
        method = _text(item.get("method"), "method")
        if boundary_type not in {"start", "end"}:
            raise ValueError("boundary_type must be start or end")
        if method not in {"scdet", "vision", "block_builder_fallback"}:
            raise ValueError("unsupported Pass 2 boundary method")
        invocation_id = item.get("invocation_id")
        if method == "vision":
            invocation_id = _text(invocation_id, "invocation_id")
        elif invocation_id is not None:
            raise ValueError("non-vision Pass 2 boundaries cannot reference an invocation")
        normalized_boundaries.append({
            "ordinal": item["ordinal"],
            "boundary_type": boundary_type,
            "keep_frame_id": _text(item.get("keep_frame_id"), "keep_frame_id"),
            "cut_frame_id": _text(item.get("cut_frame_id"), "cut_frame_id"),
            "selected_frame_id": _text(item.get("selected_frame_id"), "selected_frame_id"),
            "selected_pts": _integer(item.get("selected_pts"), "selected_pts"),
            "method": method,
            "invocation_id": invocation_id,
        })

    ordered_intervals = _ordered(cut_intervals, "pass2_cut_interval")
    normalized_intervals = []
    for item in ordered_intervals:
        start_pts = _integer(item.get("start_pts"), "start_pts")
        end_pts = _integer(item.get("end_pts"), "end_pts")
        time_base_num = _integer(item.get("time_base_num"), "time_base_num")
        time_base_den = _integer(item.get("time_base_den"), "time_base_den")
        if end_pts <= start_pts or time_base_num <= 0 or time_base_den <= 0:
            raise ValueError("cut interval must be positive and use a positive rational time base")
        normalized_intervals.append({
            "ordinal": item["ordinal"],
            "start_pts": start_pts,
            "end_pts": end_pts,
            "time_base_num": time_base_num,
            "time_base_den": time_base_den,
        })
    return {
        "handoff_hash": _text(handoff_hash, "handoff_hash"),
        "block_builder_hash": _text(block_builder_hash, "block_builder_hash"),
        "boundaries": normalized_boundaries,
        "cut_intervals": normalized_intervals,
    }


def frame_set_hash(*args: Any, **kwargs: Any) -> str:
    return semantic_sha256("frame-set:v1", frame_set_payload(*args, **kwargs))


def range_selection_hash(*args: Any, **kwargs: Any) -> str:
    return semantic_sha256("range-selection:v1", range_selection_payload(*args, **kwargs))


def handoff_hash(*args: Any, **kwargs: Any) -> str:
    return semantic_sha256("handoff:v1", handoff_payload(*args, **kwargs))


def block_builder_hash(*args: Any, **kwargs: Any) -> str:
    return semantic_sha256("block-builder:v1", block_builder_payload(*args, **kwargs))


def pass2_config_hash(*args: Any, **kwargs: Any) -> str:
    return semantic_sha256("pass2-config:v1", pass2_config_payload(*args, **kwargs))


def pass2_result_hash(*args: Any, **kwargs: Any) -> str:
    return semantic_sha256("pass2-result:v1", pass2_result_payload(*args, **kwargs))
