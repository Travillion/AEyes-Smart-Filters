"""Database-native adapter for the existing scene-local Block Builder."""

from contextlib import closing
from itertools import pairwise

from aeyes.analysis.directed_blocks import block_draft_payload, build_block_draft

from .database import connect_database, read_snapshot
from .dsa_editorial import (
    dsa_handoff_frames,
    reopen_dsa_editorial,
    retired_revision_number,
    seal_dsa_editorial,
)
from .dsa_evidence import latest_original
from .dsa_native import _load_run, _load_scene, _object
from .dsa_native_review import ReviewConflict, native_review_state
from .source import _write_scope


def _native_handoff(db, session, snapshot):
    run, config = _load_run(db, session.native_project_id, session.run_id)
    scope = config["review_scope_id"]
    archive = _object(latest_original(db, scope, "archive"))
    frames = dsa_handoff_frames(db, session.run_id)
    for row, frame in zip(frames, session.frames, strict=True):
        frame_id, acquisition = snapshot.frames[frame.frame_key]
        if (row["frame_id"], row["acquisition_id"], row["pts"]) != (frame_id, acquisition, frame.pts):
            raise ValueError("DSA Handoff frame differs from the pinned review frame")
        head = snapshot.heads.get(frame_id)
        human = snapshot.decisions.get(frame.frame_key)
        row.update(
            legacy_key=frame.frame_key, origin_type="analysis",
            model_classification=frame.model_classification,
            review_event_id=head["human_assessment_id"] if head else None,
            review_decision=head["decision"] if head else None,
            effective_classification=human.classification if human else frame.model_classification,
        )
    if not frames or any(left["pts"] >= right["pts"] for left, right in pairwise(frames)):
        raise ValueError("DSA Handoff frames must have strictly increasing source PTS")
    return {
        "model_run_id": session.run_id, "review_scope_id": scope,
        "target_revision_id": run["target_revision_id"], "decode_id": config["decode_id"],
        "scene_start": str(session.scene_start), "scene_end": str(session.scene_end),
        "source_sha256": archive["database_source_sha256"],
        "movie_timeline_origin_seconds": archive["database_sampling"]["movie_timeline_origin_seconds"],
        "review_version": snapshot.version, "frames": frames,
    }


def native_block_draft(session, overrides=None):
    with closing(connect_database(session.project_database)) as db:
        snapshot = native_review_state(db, session)
        draft = block_draft_payload(build_block_draft(session, snapshot.decisions, overrides))
        return {"draft": draft, "review_version": snapshot.version}


def save_native_block_revision(session, overrides, block_thresholds, expected_version):
    """Freeze decision heads, inherited intent and explicit overrides in one transaction."""
    with closing(connect_database(session.project_database)) as db, _write_scope(db):
        snapshot = native_review_state(db, session)
        if expected_version != snapshot.version:
            raise ReviewConflict("Review decisions changed. Refresh the Block Builder before saving.")
        handoff = _native_handoff(db, session, snapshot)
        draft = block_draft_payload(build_block_draft(session, snapshot.decisions, overrides))
        revisions = _native_revisions(db, handoff["review_scope_id"])
        draft["revision"] = max(max((item["revision"] for item in revisions), default=0),
                                retired_revision_number(db, handoff["review_scope_id"])) + 1
        revision_id = seal_dsa_editorial(db, handoff, draft, block_thresholds)
        return {"draft": draft, "revision_id": revision_id, "review_version": snapshot.version,
                "block_thresholds": reopen_dsa_editorial(db, revision_id)["block_thresholds"]}


def _native_revisions(db, scope):
    if not db.execute("""
        SELECT 1 FROM sqlite_schema WHERE type='table' AND name='dsa_editorial_revision'
    """).fetchone():
        return []
    return [dict(row) for row in db.execute("""
        SELECT legacy_revision AS revision,block_builder_revision_id AS revision_id,model_run_id,
               json_extract(snapshot_json,'$.legacy_block.created_at') AS created_at,
               json_array_length(snapshot_json,'$.legacy_block.cut_frame_keys') AS cut_count
        FROM dsa_editorial_revision WHERE review_scope_id=? ORDER BY legacy_revision
    """, (scope,))]


@read_snapshot
def native_block_revisions(db, session):
    _, config = _load_run(db, session.native_project_id, session.run_id)
    _load_scene(db, session.native_project_id, config["review_scope_id"])
    return _native_revisions(db, config["review_scope_id"])


def load_native_block_revision(session, revision):
    with closing(connect_database(session.project_database)) as db, db:
        db.execute("BEGIN")
        rows = native_block_revisions(db, session)
        row = next((entry for entry in rows if entry["revision"] == revision), None)
        if row is None:
            raise ValueError("Saved Block Builder revision was not found.")
        snapshot = reopen_dsa_editorial(db, row["revision_id"])
        current = native_review_state(db, session)
        handoff = snapshot["handoff"]
        return {
            "draft": snapshot["legacy_block"], "revision": revision, "revision_id": row["revision_id"],
            "block_thresholds": snapshot["block_thresholds"],
            "historical": (handoff["model_run_id"] != session.run_id
                           or handoff["review_version"] != current.version),
        }
