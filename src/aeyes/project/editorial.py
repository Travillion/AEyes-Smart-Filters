"""Recompute editorial evidence from rows, including the exact protected KEEP limits."""
from __future__ import annotations

import itertools
import json
import sqlite3

from .hashing import unique_object
from .semantics import (
    block_builder_hash,
    handoff_hash,
    pass2_config_hash,
    range_selection_hash,
)


def _rows(db, sql, *args):
    cursor = db.cursor()
    cursor.row_factory = sqlite3.Row
    return cursor.execute(sql, args).fetchall()


def validate_editorial_chain(db: sqlite3.Connection, run_id: str) -> None:
    """Reject stale ancestors and any export that changes a protected decision."""
    runs = _rows(db, """
        SELECT p.*, h.range_revision_id, h.semantic_hash AS hh, b.semantic_hash AS bh,
               rr.selection_semantics_version, rr.semantic_hash AS rh
        FROM pass2_run p JOIN handoff h USING(handoff_id,project_id,source_revision_id)
        JOIN block_builder_revision b USING(handoff_id,block_builder_revision_id)
        JOIN range_selection_revision rr USING(range_revision_id)
        JOIN range_selection s USING(range_selection_id,project_id,source_revision_id)
        WHERE p.pass2_run_id=? AND h.status='ready' AND b.status='finalized'
    """, run_id)
    if len(runs) != 1:
        raise ValueError("invalid Pass 2 editorial ownership or lifecycle")
    p = runs[0]
    frames = _validate_collection(db, dict(p))
    if p["hh"] != p["handoff_hash"] or p["bh"] != p["block_builder_hash"]:
        raise ValueError("Pass 2 hashes differ from editorial revisions")
    config = json.loads(p["configuration_json"], object_pairs_hook=unique_object)
    if not isinstance(config, dict) or pass2_config_hash(
        p["project_id"], p["source_revision_id"], p["hh"], p["bh"], config
    ) != p["configuration_hash"]:
        raise ValueError("Pass 2 configuration hash changed")
    _validate_blocks(db, run_id, frames)


def validate_collection_pin(db, kind, identity, project):
    """Validate immutable collection contents even when no export exists yet."""
    fields = joins = ""
    if kind == "range_selection_revision":
        condition = "rr.range_revision_id=?"
    else:
        fields = ", h.handoff_id, h.semantic_hash AS hh"
        joins = " JOIN handoff h USING(range_revision_id,project_id,source_revision_id)"
        condition = "h.handoff_id=? AND h.status='ready'"
        if kind == "block_builder_revision":
            fields += ", b.block_builder_revision_id, b.semantic_hash AS bh"
            joins += " JOIN block_builder_revision b USING(handoff_id)"
            condition = "b.block_builder_revision_id=? AND h.status='ready' AND b.status='finalized'"
    rows = _rows(db, f"""
        SELECT s.project_id, s.source_revision_id, rr.range_revision_id,
               rr.selection_semantics_version, rr.semantic_hash AS rh {fields}
        FROM range_selection_revision rr JOIN range_selection s USING(range_selection_id)
        JOIN source_media_revision m USING(project_id,source_revision_id) {joins}
        WHERE {condition} AND s.project_id=?
    """, identity, project)
    if len(rows) != 1:
        raise ValueError("invalid editorial relationship")
    _validate_collection(db, dict(rows[0]))


def _validate_collection(db, p):
    project, source = p["project_id"], p["source_revision_id"]
    ranges = _rows(db, """
        SELECT e.*, a.pts AS first, b.pts AS last,
               a.stream_id AS start_stream, b.stream_id AS end_stream, a.source_revision_id AS src
        FROM range_selection_entry e JOIN canonical_frame a ON a.frame_id=e.start_frame_id
        JOIN canonical_frame b ON b.frame_id=e.end_frame_id
        WHERE e.range_revision_id=? ORDER BY e.ordinal
    """, p["range_revision_id"])
    if len(ranges) != db.execute(
        "SELECT count(*) FROM range_selection_entry WHERE range_revision_id=?", (p["range_revision_id"],)
    ).fetchone()[0]:
        raise ValueError("missing selection endpoints")
    if any(r["first"] > r["last"] or r["src"] != source
           or not r["start_stream"] == r["stream_id"] == r["end_stream"] for r in ranges):
        raise ValueError("invalid selection endpoints")
    rh = range_selection_hash(project, source, p["selection_semantics_version"],
                              [dict(r) for r in ranges])
    if rh != p["rh"]:
        raise ValueError("range selection semantic hash changed")
    if p.get("handoff_id") is None:
        return []
    frames = [dict(r) for r in _rows(db, """
        SELECT h.*, c.stream_id, c.pts, c.project_id, c.source_revision_id, d.decision
        FROM handoff_frame h JOIN canonical_frame c USING(frame_id)
        LEFT JOIN block_builder_decision d ON d.block_builder_revision_id=? AND d.frame_id=h.frame_id
        WHERE h.handoff_id=? ORDER BY h.ordinal
    """, p.get("block_builder_revision_id"), p["handoff_id"])]
    by_id = {f["frame_id"]: f for f in frames}
    by_range = {r["range_entry_id"]: r for r in ranges}
    seen = set()
    for link in _rows(db, """
        SELECT l.* FROM handoff_frame_range l JOIN range_selection_entry r USING(range_entry_id)
        WHERE l.handoff_id=? ORDER BY r.ordinal
    """, p["handoff_id"]):
        f = by_id.get(link["frame_id"])
        r = by_range.get(link["range_entry_id"])
        if (not f or not r or f["stream_id"] != r["stream_id"]
                or not r["first"] <= f["pts"] <= r["last"]):
            raise ValueError("foreign or out-of-range Handoff association")
        f.setdefault("range_entry_ids", []).append(r["range_entry_id"])
        seen.add(r["range_entry_id"])
    if seen != set(by_range) or any(
        f["source_revision_id"] != source or f["project_id"] != project
        or (f["origin_type"] == "analysis" and not f.get("range_entry_ids"))
        for f in frames
    ):
        raise ValueError("invalid Handoff provenance")
    hh = handoff_hash(project, source, rh, frames)
    if hh != p["hh"]:
        raise ValueError("Handoff semantic hash changed")
    if p.get("block_builder_revision_id") is None:
        return frames
    bh = block_builder_hash(hh, frames)
    if bh != p["bh"]:
        raise ValueError("Handoff or Block Builder semantic hash changed")
    if len(frames) != db.execute(
        "SELECT count(*) FROM block_builder_decision WHERE block_builder_revision_id=?",
        (p["block_builder_revision_id"],),
    ).fetchone()[0]:
        raise ValueError("unexpected Block Builder decisions")
    return frames


def _validate_blocks(db, run_id, frames):
    # V1 has no explicit range-limit reference. Never synthesize one or include
    # a KEEP as the first frame of a half-open cut.
    if not frames or frames[0]["decision"] != "KEEP" or frames[-1]["decision"] != "KEEP":
        raise ValueError("unproven outer KEEP limits")
    transitions = []
    for left, right in itertools.pairwise(frames):
        if left["stream_id"] != right["stream_id"] or left["pts"] >= right["pts"]:
            raise ValueError("editorial frames must be chronological on one stream")
        if left["decision"] != right["decision"]:
            transitions.append((left, right))
    tasks = _rows(db, """
        SELECT t.*, r.boundary_result_id, r.method, x.pts, x.stream_id
        FROM pass2_boundary_task t LEFT JOIN pass2_boundary_result r USING(boundary_task_id)
        LEFT JOIN canonical_frame x ON x.frame_id=r.selected_frame_id
        WHERE t.pass2_run_id=? ORDER BY t.ordinal
    """, run_id)
    if len(tasks) != len(transitions):
        raise ValueError("Pass 2 task count conflicts with CUT blocks")
    for i, (task, (a, b)) in enumerate(zip(tasks, transitions, strict=True)):
        keep, cut = (a, b) if i % 2 == 0 else (b, a)
        if (task["ordinal"] != i or task["boundary_type"] != ("start" if i % 2 == 0 else "end")
                or task["keep_frame_id"] != keep["frame_id"] or task["cut_frame_id"] != cut["frame_id"]
                or task["stream_id"] != keep["stream_id"] or not a["pts"] < task["pts"] <= b["pts"]
                or (task["method"] == "block_builder_fallback" and task["pts"] != keep["pts"])):
            raise ValueError("Pass 2 boundary conflicts with editorial limits")
    intervals = _rows(db, """
        SELECT * FROM pass2_cut_interval WHERE pass2_run_id=? ORDER BY ordinal
    """, run_id)
    if len(intervals) * 2 != len(tasks):
        raise ValueError("Pass 2 interval count conflicts with CUT blocks")
    for i, interval in enumerate(intervals):
        start, end = tasks[2*i:2*i+2]
        if (interval["ordinal"] != i or interval["start_result_id"] != start["boundary_result_id"]
                or interval["end_result_id"] != end["boundary_result_id"]
                or interval["start_time_num"] != start["pts"] or interval["end_time_num"] != end["pts"]):
            raise ValueError("interval timestamps must match ordered boundary pairs")
