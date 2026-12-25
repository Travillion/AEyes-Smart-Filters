"""Opt-in scene-local editorial snapshots alongside the authoritative legacy revisions."""

from __future__ import annotations

import json
from dataclasses import asdict, replace
from decimal import Decimal, InvalidOperation
from fractions import Fraction
from itertools import pairwise
from pathlib import Path

from aeyes.analysis.directed_blocks import block_draft_payload, build_block_draft
from aeyes.analysis.directed_review import (
    HumanFrameDecision,
    load_directed_review_session_from_archive,
)

from .database import _statements, read_snapshot
from .dsa_parity import _evidence_file, _object, compare_dsa_run, select_dsa_writer_run
from .dsa_writer import _id
from .editorial import _rows, validate_collection_pin
from .hashing import semantic_sha256
from .pass2_evidence import _require_write_guards
from .semantics import block_builder_hash, handoff_hash, range_selection_hash
from .source import _write_scope

_SCHEMA = """
CREATE TABLE IF NOT EXISTS dsa_editorial_revision (
    block_builder_revision_id TEXT PRIMARY KEY
        REFERENCES block_builder_revision(block_builder_revision_id),
    review_scope_id TEXT NOT NULL REFERENCES review_scope(review_scope_id),
    model_run_id TEXT NOT NULL REFERENCES model_run(model_run_id),
    legacy_revision INTEGER NOT NULL CHECK(legacy_revision > 0),
    snapshot_json TEXT NOT NULL CHECK(json_valid(snapshot_json)),
    snapshot_hash TEXT NOT NULL,
    UNIQUE(review_scope_id, legacy_revision)
);
CREATE TRIGGER IF NOT EXISTS dsa_editorial_revision_update
BEFORE UPDATE ON dsa_editorial_revision
BEGIN SELECT RAISE(ABORT,'DSA editorial revision is immutable'); END;
CREATE TRIGGER IF NOT EXISTS dsa_editorial_revision_delete
BEFORE DELETE ON dsa_editorial_revision
BEGIN SELECT RAISE(ABORT,'DSA editorial revision is append-only'); END;
"""


def _hash(snapshot):
    return semantic_sha256("dsa-editorial-snapshot:v1", snapshot)


def _block_content(block):
    return {key: value for key, value in block.items() if key not in {"revision", "created_at"}}


def dsa_handoff_frames(db, run_id):
    return [dict(row) for row in _rows(db, """
        SELECT f.frame_id, f.project_id, f.source_revision_id, f.stream_id, f.pts,
               s.stream_index, s.time_base_num, s.time_base_den, m.ordinal,
               i.acquisition_id, a.requested_time_num, a.requested_time_den
        FROM model_run r JOIN frame_set_member m ON m.frame_set_id=r.input_frame_set_id
        JOIN canonical_frame f USING(frame_id) JOIN video_stream s USING(stream_id)
        JOIN run_frame_coverage c ON c.model_run_id=r.model_run_id AND c.frame_id=f.frame_id
        JOIN invocation_frame i ON i.invocation_frame_id=c.invocation_frame_id
        JOIN frame_acquisition a USING(acquisition_id)
        WHERE r.model_run_id=? ORDER BY m.ordinal
    """, run_id)]


@read_snapshot
def compare_dsa_editorial(db, archive, run, legacy_block):
    """Project a Handoff and compare a current legacy Block Builder save without writing."""
    session = load_directed_review_session_from_archive(archive, run)
    archive_raw = _evidence_file(session.archive_directory, "archive-manifest.json")
    run_id, _, config = select_dsa_writer_run(db, archive_raw, session.run_id)
    parity = compare_dsa_run(
        db, archive, run, model_run_id=run_id,
        stream_id=config["stream_id"], decode_id=config["decode_id"],
    )
    frames = dsa_handoff_frames(db, run_id)
    decisions = {}
    for row, frame, comparison in zip(frames, session.frames, parity.frames, strict=True):
        if (
            row["frame_id"] != comparison.frame_id
            or row["stream_id"] != config["stream_id"]
            or row["pts"] != frame.pts
            or Fraction(row["requested_time_num"], row["requested_time_den"])
            != Fraction(frame.requested_timestamp)
        ):
            raise ValueError("Database Handoff frame identity differs from legacy")
        row.update(asdict(comparison), origin_type="analysis")
        human = {"FLAG": "flagged", "CLEAR": "cleared"}.get(comparison.review_decision)
        if human:
            decisions[frame.frame_key] = HumanFrameDecision(frame.frame_key, human, "")
    projected_session = replace(session, frames=tuple(
        replace(frame, model_classification=row["model_classification"])
        for frame, row in zip(session.frames, frames, strict=True)
    ))
    draft = build_block_draft(projected_session, decisions, legacy_block["editorial_overrides"])
    projected = json.loads(json.dumps(block_draft_payload(draft)))
    if _block_content(projected) != _block_content(legacy_block):
        raise ValueError("Database Handoff or Block Builder differs from the legacy revision")
    if any(left["pts"] >= right["pts"] for left, right in pairwise(frames)):
        raise ValueError("DSA Handoff frames must have strictly increasing source PTS")
    archive_manifest = _object(archive_raw)
    return {
        "model_run_id": run_id, "review_scope_id": parity.review_scope_id,
        "target_revision_id": parity.target_revision_id, "decode_id": config["decode_id"],
        "scene_start": str(session.scene_start), "scene_end": str(session.scene_end),
        "source_sha256": archive_manifest["database_source_sha256"],
        "movie_timeline_origin_seconds": archive_manifest.get("database_sampling", {}).get(
            "movie_timeline_origin_seconds", "0"
        ),
        "frames": frames,
    }


def _thresholds(block, supplied):
    known = {item["block_id"] for item in block["blocks"]}
    thresholds = {}
    for block_id, value in (supplied or {}).items():
        if block_id not in known or not isinstance(value, (Decimal, str, int)) or isinstance(value, bool):
            raise ValueError("Threshold requires a saved block ID and an exact decimal value")
        try:
            threshold = Decimal(value)
        except InvalidOperation:
            raise ValueError("Threshold must be a decimal") from None
        if not threshold.is_finite() or threshold < 0:
            raise ValueError("Threshold must be finite and non-negative")
        thresholds[block_id] = str(threshold)
    return thresholds


def _persist_handoff(db, handoff_id, handoff):
    frames = handoff["frames"]
    project, source, stream = (frames[0][key] for key in (
        "project_id", "source_revision_id", "stream_id"
    ))
    selection = _id("selection", handoff_id)
    revision = _id("range", handoff_id)
    entry = _id("range-entry", handoff_id)
    bounds = {
        "ordinal": 0, "stream_id": stream, "start_frame_id": frames[0]["frame_id"],
        "end_frame_id": frames[-1]["frame_id"], "leading_padding": 0, "trailing_padding": 0,
    }
    members = [dict(frame, range_entry_ids=[entry]) for frame in frames]
    rh = range_selection_hash(project, source, "inclusive-pts-v1", [bounds])
    hh = handoff_hash(project, source, rh, members)
    db.execute("""
        INSERT INTO range_selection(range_selection_id,project_id,source_revision_id)
        VALUES (?,?,?)
    """, (selection, project, source))
    db.execute("INSERT INTO range_selection_revision VALUES (?,?,1,'inclusive-pts-v1',?)",
               (revision, selection, rh))
    db.execute("INSERT INTO range_selection_entry VALUES (?,?,0,?,?,?,0,0)",
               (entry, revision, stream, bounds["start_frame_id"], bounds["end_frame_id"]))
    db.execute("""
        INSERT INTO handoff(handoff_id,project_id,source_revision_id,range_revision_id)
        VALUES (?,?,?,?)
    """, (handoff_id, project, source, revision))
    db.executemany("INSERT INTO handoff_frame VALUES (?,?,?,'analysis',?)", (
        (handoff_id, frame["frame_id"], frame["acquisition_id"], frame["ordinal"])
        for frame in frames
    ))
    db.executemany("INSERT INTO handoff_frame_range VALUES (?,?,?)", (
        (handoff_id, frame["frame_id"], entry) for frame in frames
    ))
    db.execute("UPDATE handoff SET status='ready',semantic_hash=? WHERE handoff_id=?", (hh, handoff_id))
    return hh


def persist_dsa_editorial(db, archive, run, legacy_revision, *, block_thresholds=None):
    """Mirror a current legacy save after read-only parity and seal the relational revision."""
    _require_write_guards(db)
    archive = Path(archive).resolve(strict=True)
    path = Path(legacy_revision).resolve(strict=True)
    raw = _evidence_file(path.parent, path.name)
    legacy = _object(raw)
    number = legacy["revision"]
    if (
        type(number) is not int or number < 1 or path.name != f"revision-{number:03d}.json"
        or path.parent != archive / "review" / "block-configurations"
    ):
        raise ValueError("Expected the numbered Block Builder revision in the selected archive")

    with _write_scope(db):
        handoff = compare_dsa_editorial(db, archive, run, legacy)
        revision_id = seal_dsa_editorial(db, handoff, legacy, block_thresholds)
        if raw != _evidence_file(path.parent, path.name):
            raise ValueError("Legacy Block Builder revision changed while recording it")
        return revision_id


def seal_dsa_editorial(db, handoff, block, block_thresholds):
    """Persist one immutable Handoff and Block Builder revision inside the caller's transaction."""
    number = block["revision"]
    handoff_id = _id("handoff", handoff)
    revision_id = _id("block-revision", handoff["review_scope_id"], number)
    snapshot = {
        "handoff": handoff, "legacy_block": block,
        "block_thresholds": _thresholds(block, block_thresholds),
    }
    for statement in _statements(_SCHEMA):
        db.execute(statement)
    existing = db.execute("""
        SELECT 1 FROM dsa_editorial_revision WHERE block_builder_revision_id=?
    """, (revision_id,)).fetchone()
    if existing:
        if reopen_dsa_editorial(db, revision_id) != snapshot:
            raise ValueError("Numbered DSA editorial revision already has different evidence")
        return revision_id

    seal_block_collection(db, handoff_id, revision_id, number, handoff, block)
    db.execute("INSERT INTO dsa_editorial_revision VALUES (?,?,?,?,?,?)", (
        revision_id, handoff["review_scope_id"], handoff["model_run_id"], number,
        json.dumps(snapshot, ensure_ascii=False, allow_nan=False), _hash(snapshot),
    ))
    reopen_dsa_editorial(db, revision_id)
    return revision_id


def retired_revision_number(db, owner):
    if not db.execute("SELECT 1 FROM sqlite_schema WHERE name='retired_editorial_revision'").fetchone():
        return 0
    row = db.execute("SELECT revision_number FROM retired_editorial_revision WHERE owner_id=?", (owner,)).fetchone()
    return row[0] if row else 0


def retire_revision_number(db, owner, number):
    db.execute("""
        CREATE TABLE IF NOT EXISTS retired_editorial_revision(
            owner_id TEXT PRIMARY KEY, revision_number INTEGER NOT NULL
        )
    """)
    db.execute("""
        INSERT INTO retired_editorial_revision VALUES (?,?)
        ON CONFLICT(owner_id) DO UPDATE SET revision_number=max(revision_number,excluded.revision_number)
    """, (owner, number))


def seal_block_collection(db, handoff_id, revision_id, number, handoff, block):
    """Write the shared Handoff and finalized ordered CUT/KEEP collection."""
    prior = db.execute(
        "SELECT semantic_hash FROM handoff WHERE handoff_id=?", (handoff_id,)
    ).fetchone()
    hh = prior[0] if prior else _persist_handoff(db, handoff_id, handoff)
    db.execute("INSERT INTO block_builder_revision VALUES (?,?,?,'draft',NULL)",
               (revision_id, handoff_id, number))
    members = [
        dict(frame, decision=editorial["editorial_status"].upper())
        for frame, editorial in zip(handoff["frames"], block["frames"], strict=True)
    ]
    db.executemany("INSERT INTO block_builder_decision VALUES (?,?,?,?)", (
        (_id("editorial-decision", revision_id, frame["frame_id"]),
         revision_id, frame["frame_id"], frame["decision"]) for frame in members
    ))
    db.execute("""
        UPDATE block_builder_revision SET status='finalized',semantic_hash=?
        WHERE block_builder_revision_id=?
    """, (block_builder_hash(hh, members), revision_id))


@read_snapshot
def reopen_dsa_editorial(db, revision_id):
    """Reopen a saved snapshot from SQLite alone, including its exact frame and review pins."""
    rows = _rows(db, """
        SELECT e.*, b.handoff_id, b.revision_number, h.project_id, h.source_revision_id
        FROM dsa_editorial_revision e JOIN block_builder_revision b USING(block_builder_revision_id)
        JOIN handoff h USING(handoff_id)
        WHERE e.block_builder_revision_id=?
    """, revision_id)
    if len(rows) != 1:
        raise ValueError("Saved DSA editorial revision was not found")
    [row] = rows
    validate_collection_pin(db, "block_builder_revision", revision_id, row["project_id"])
    snapshot = _object(row["snapshot_json"].encode())
    handoff, legacy = snapshot["handoff"], snapshot["legacy_block"]
    if (
        _hash(snapshot) != row["snapshot_hash"] or _id("handoff", handoff) != row["handoff_id"]
        or handoff["model_run_id"] != row["model_run_id"]
        or handoff["review_scope_id"] != row["review_scope_id"]
        or legacy["revision"] != row["legacy_revision"] or legacy["revision"] != row["revision_number"]
    ):
        raise ValueError("DSA editorial snapshot pins changed")
    linked = _rows(db, """
        SELECT h.frame_id, h.acquisition_id, h.ordinal, f.pts, f.stream_id, d.decision,
               s.time_base_num, s.time_base_den, s.stream_index,
               fa.requested_time_num, fa.requested_time_den, a.decision AS review_decision,
               ma.visible
        FROM handoff_frame h JOIN canonical_frame f USING(frame_id)
        JOIN video_stream s USING(stream_id) JOIN frame_acquisition fa USING(acquisition_id)
        JOIN block_builder_decision d ON d.frame_id=h.frame_id AND d.block_builder_revision_id=?
        JOIN run_frame_coverage c ON c.frame_id=h.frame_id AND c.model_run_id=?
        JOIN invocation_frame i ON i.invocation_frame_id=c.invocation_frame_id
             AND i.acquisition_id=h.acquisition_id
        JOIN model_assessment ma USING(invocation_frame_id)
        JOIN json_each(?, '$.handoff.frames') j ON j.key=h.ordinal
        LEFT JOIN human_assessment a ON a.human_assessment_id=json_extract(j.value,'$.review_event_id')
             AND a.frame_id=h.frame_id AND a.review_scope_id=?
        WHERE h.handoff_id=? ORDER BY h.ordinal
    """, revision_id, row["model_run_id"], row["snapshot_json"],
        row["review_scope_id"], row["handoff_id"])
    for member, frame, editorial in zip(linked, handoff["frames"], legacy["frames"], strict=True):
        stored = dict(member)
        if (
            any(value != frame[key] for key, value in stored.items()
                if key not in {"decision", "visible"})
            or frame["model_classification"] != ("flagged" if member["visible"] else "cleared")
            or frame["legacy_key"] != editorial["frame_key"]
            or member["decision"] != editorial["editorial_status"].upper()
        ):
            raise ValueError("DSA editorial snapshot differs from its recorded decisions")
    return snapshot


@read_snapshot
def find_dsa_editorial(db, review_scope_id, legacy_revision):
    """Resolve one saved revision within its original archive-local scope."""
    rows = _rows(db, """
        SELECT block_builder_revision_id FROM dsa_editorial_revision
        WHERE review_scope_id=? AND legacy_revision=?
    """, review_scope_id, legacy_revision)
    if len(rows) != 1:
        raise ValueError("No saved DSA editorial revision for this scope and number")
    return rows[0]["block_builder_revision_id"]
