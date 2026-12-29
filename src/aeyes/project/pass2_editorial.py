"""Resolve and export exact database-native Pass 2 editorial intervals."""
from __future__ import annotations

import json
import sqlite3
from bisect import bisect_left
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from fractions import Fraction
from itertools import groupby, pairwise
from typing import Literal

from .database import read_snapshot
from .editorial import _rows, _validate_collection
from .hashing import canonical_json_bytes, semantic_sha256, unique_object
from .pass2_evidence import (
    _decode_pts,
    _end_of_stream,
    _read_decode,
    _require_extension,
    _require_write_guards,
    _stream,
    _tick,
)
from .source import _write_scope


class AmbiguousPass2Error(ValueError):
    """The supplied evidence cannot distinguish decoded occurrences at a PTS."""


@dataclass(frozen=True)
class ResolvedBoundary:
    """An independently established shot or vision boundary in stream ticks."""

    method: Literal["scdet", "vision"]
    pts: int
    evidence: str


def _source_frames(db, builder_id):
    builder, = _rows(db, """
        SELECT h.project_id, h.source_revision_id, h.range_revision_id, h.handoff_id,
               h.semantic_hash AS hh, b.semantic_hash AS bh, b.block_builder_revision_id,
               r.selection_semantics_version, r.semantic_hash AS rh
        FROM block_builder_revision b JOIN handoff h USING(handoff_id)
        JOIN range_selection_revision r USING(range_revision_id)
        JOIN range_selection s USING(range_selection_id,project_id,source_revision_id)
        WHERE b.block_builder_revision_id=? AND b.status='finalized' AND h.status='ready'
    """, builder_id)
    frames = _validate_collection(db, dict(builder))
    if not frames or any(a["pts"] >= b["pts"] for a, b in pairwise(frames)):
        raise ValueError("Pass 2 requires nonempty, chronological finalized frames")
    return builder, frames


def _blocks(frames):
    offset = 0
    for decision, group in groupby(frames, key=lambda frame: frame["decision"]):
        end = offset + sum(1 for _ in group)
        if decision == "CUT":
            yield (frames[offset - 1] if offset else None, frames[offset],
                   frames[end - 1], frames[end] if end < len(frames) else None)
        offset = end


def _frame_index(decoded, pts):
    index = bisect_left(decoded, pts)
    if index == len(decoded) or decoded[index] != pts:
        raise ValueError(f"PTS {pts} is absent from the sequential decode")
    if index + 1 < len(decoded) and decoded[index + 1] == pts:
        raise AmbiguousPass2Error(f"distinct decoded occurrences share PTS {pts}")
    return index


def _boundary(decoded, eos, side, keep, cut, selection):
    reference = keep or cut
    selected = reference["pts"]
    if selection is not None:
        if (keep is None or selection.method not in ("scdet", "vision")
                or not isinstance(selection.evidence, str) or not selection.evidence):
            raise ValueError("resolved boundary requires a KEEP bracket and original evidence")
        selected = _tick(selection.pts)
        lower, upper = (keep, cut) if side == "start" else (cut, keep)
        if not lower["pts"] < selected <= upper["pts"]:
            raise ValueError("selected boundary crosses the finalized CUT/KEEP bracket")
        occurrence = _frame_index(decoded, selected)
        method = selection.method
    else:
        occurrence = _frame_index(decoded, selected)
        if (side == "start" and keep is not None) or (side == "end" and keep is None):
            occurrence += 1
        method = "block_builder_fallback"
    if occurrence < len(decoded):
        executable_pts = decoded[occurrence]
        _frame_index(decoded, executable_pts)
        executable_occurrence = occurrence
    elif side == "end" and eos is not None:
        executable_pts = eos
        executable_occurrence = None
    else:
        raise ValueError("no following decoded frame or verified end-of-stream boundary")
    return {
        "method": method,
        "keep_frame_id": keep["frame_id"] if keep else None,
        "cut_frame_id": cut["frame_id"],
        "fallback_reference_frame_id": reference["frame_id"] if selection is None else None,
        "selected_pts": selected,
        "executable_pts": executable_pts,
        "executable_occurrence": executable_occurrence,
        "executable_kind": "end_of_stream" if executable_occurrence is None else "decoded_frame",
    }


def _range(request):
    start, end = request
    if any(not isinstance(x, Fraction) for x in request) or start >= end:
        raise ValueError("requested scene range must be an increasing pair of exact rationals")
    return [[x.numerator, x.denominator] for x in request]


def _result(db, builder_id, decode_id, requested_range, selections, *, check_known_ambiguity=True):
    builder, frames = _source_frames(db, builder_id)
    stream_id, evidence = _read_decode(db, decode_id)
    stream = _stream(db, stream_id)
    base = Fraction(stream["time_base_num"], stream["time_base_den"])
    if (any(f["stream_id"] != stream_id for f in frames)
            or stream["source_revision_id"] != builder["source_revision_id"]
            or evidence["time_base"] != [base.numerator, base.denominator]
            or evidence["source_sampled_sha256"] != stream["sampled_fingerprint"]
            or evidence["source_full_sha256"] != stream["full_sha256"]):
        raise ValueError("Pass 2 decode does not match the editorial source stream")
    decoded = _decode_pts(evidence)
    eos = _end_of_stream(evidence)
    for frame in frames:
        _frame_index(decoded, frame["pts"])
    blocks = list(_blocks(frames))
    if selections is None:
        selections = [(None, None)] * len(blocks)
    if len(selections) != len(blocks):
        raise ValueError("one boundary selection pair is required per CUT block")
    # Equal adjacent ticks prove distinct occurrences even when their pixels match.
    duplicates = {a for a, b in pairwise(decoded) if a == b}
    if check_known_ambiguity:
        duplicates.update(row[0] for row in _rows(
            db, "SELECT pts FROM pass2_ambiguous_pts WHERE stream_id=?", stream_id
        ))
    if any(frame["pts"] in duplicates for frame in frames):
        raise AmbiguousPass2Error("finalized frame refers to ambiguous decoded PTS")
    ordered_duplicates = sorted(duplicates)
    intervals = []
    for ordinal, (block, pair) in enumerate(zip(blocks, selections, strict=True)):
        keep_before, first_cut, last_cut, keep_after = block
        start_selection, end_selection = pair
        start = _boundary(decoded, eos, "start", keep_before, first_cut, start_selection)
        end = _boundary(decoded, eos, "end", keep_after, last_cut, end_selection)
        lo, hi = start["executable_pts"], end["executable_pts"]
        if not lo <= first_cut["pts"] <= last_cut["pts"] < hi:
            raise ValueError("executable interval excludes a finalized CUT frame")
        if ((keep_before and keep_before["pts"] >= lo) or (keep_after and keep_after["pts"] < hi)
                or (intervals and intervals[-1]["end_pts"] >= lo)):
            raise ValueError("executable interval crosses a protected KEEP frame")
        duplicate_index = bisect_left(ordered_duplicates, lo)
        if duplicate_index != len(ordered_duplicates) and ordered_duplicates[duplicate_index] <= hi:
            raise AmbiguousPass2Error("executable interval touches ambiguous decoded PTS")
        intervals.append({"ordinal": ordinal, "start_pts": lo, "end_pts": hi,
                          "start_boundary": start, "end_boundary": end})
    return {
        "schema": "aeyes.pass2-editorial-intervals",
        "schema_version": 1,
        "project_id": builder["project_id"],
        "source_revision_id": builder["source_revision_id"],
        "stream_id": stream_id,
        "time_base": [base.numerator, base.denominator],
        "block_builder_revision_id": builder_id,
        "block_builder_hash": builder["bh"],
        "handoff_hash": builder["hh"],
        "decode_id": decode_id,
        "requested_scene_range": _range(requested_range),
        "selections": [[asdict(item) if item is not None else None for item in pair]
                       for pair in selections],
        "intervals": intervals,
    }


def record_pass2_editorial_result(
    db: sqlite3.Connection,
    block_builder_revision_id: str,
    decode_id: str,
    requested_scene_range: tuple[Fraction, Fraction],
    *,
    selections: Sequence[tuple[ResolvedBoundary | None, ResolvedBoundary | None]] | None = None,
) -> str:
    """Persist a new result atomically, with a content pin distinct from historical v1."""
    _require_write_guards(db)
    with _write_scope(db):
        _require_extension(db)
        result = _result(db, block_builder_revision_id, decode_id, requested_scene_range, selections)
        identity = semantic_sha256("pass2-editorial-result:v1", result)
        db.execute("""
            INSERT INTO pass2_editorial_result VALUES (?,?,?,?)
            ON CONFLICT(result_id) DO NOTHING
        """, (identity, block_builder_revision_id, decode_id, canonical_json_bytes(result).decode()))
        return identity


def _validate_stored_result(db, identity, *, check_known_ambiguity=True):
    row, = _rows(db, "SELECT * FROM pass2_editorial_result WHERE result_id=?", identity)
    stored = json.loads(row["result_json"], object_pairs_hook=unique_object)
    if stored.get("schema_version") == 2:
        from .pass2_workflow import _result_id, rebuild_qualified_result

        actual = rebuild_qualified_result(
            db, row["block_builder_revision_id"], stored["workflow"],
            check_known_ambiguity=check_known_ambiguity,
        )
        if (actual["decode_id"] != row["decode_id"]
                or canonical_json_bytes(actual) != canonical_json_bytes(stored)
                or _result_id(actual) != identity):
            raise ValueError("Qualified Pass 2 result differs from its evidence or content pin")
        return actual
    requested = tuple(Fraction(*value) for value in stored["requested_scene_range"])
    selections = [tuple(ResolvedBoundary(**item) if item is not None else None for item in pair)
                  for pair in stored["selections"]]
    actual = _result(db, row["block_builder_revision_id"], row["decode_id"], requested, selections,
                     check_known_ambiguity=check_known_ambiguity)
    if (canonical_json_bytes(actual) != canonical_json_bytes(stored)
            or semantic_sha256("pass2-editorial-result:v1", actual) != identity):
        raise ValueError("Pass 2 editorial result differs from its evidence or content pin")
    return actual


@read_snapshot
def export_pass2_editorial_result(
    db: sqlite3.Connection, result_id: str, *, check_known_ambiguity=True,
) -> bytes:
    """Export exact half-open PTS intervals and provenance. Never quantize to consumer units."""
    _require_extension(db)
    return canonical_json_bytes({
        **_validate_stored_result(db, result_id, check_known_ambiguity=check_known_ambiguity),
        "result_id": result_id,
    }) + b"\n"
