"""Project-backed inputs and compare-and-swap edits for the existing DSA editor."""

from contextlib import closing
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

from aeyes.analysis.directed_review import (
    DirectedFrame,
    DirectedReviewError,
    DirectedReviewSession,
    HumanFrameDecision,
)

from .database import connect_database, read_snapshot
from .dsa_native import _load_run, _load_scene, _now, scene_display_name
from .dsa_parity import _review_heads
from .dsa_writer import _has_ambiguous_members, _id, append_dsa_review_event
from .frame_recovery import regenerate_frame_image
from .hashing import semantic_sha256
from .source import _write_scope

_CLASSIFICATIONS = {"FLAG": "flagged", "CLEAR": "cleared"}


class ReviewConflict(DirectedReviewError):
    """The editor displayed an earlier set of review heads."""


@dataclass(frozen=True)
class NativeReviewState:
    decisions: dict
    version: str
    heads: dict
    frames: dict
    display_name: str


@read_snapshot
def open_native_review(db, database, project_id, run_id):
    """Load one completed native run and leave image acquisition lazy."""
    run, config = _load_run(db, project_id, run_id)
    if run["status"] != "completed":
        raise DirectedReviewError("Select a completed database-native DSA run")
    _, archive, frames = _load_scene(db, project_id, config["review_scope_id"])
    rows = db.execute("""
        SELECT c.frame_id,i.acquisition_id,a.visible,a.description
        FROM run_frame_coverage c JOIN invocation_frame i USING(invocation_frame_id)
        JOIN model_assessment a USING(invocation_frame_id)
        WHERE c.model_run_id=? AND c.status='completed'
    """, (run_id,))
    verdicts = {row["frame_id"]: row for row in rows}
    entries = []
    for ordinal, frame in enumerate(archive["frames"]):
        frame_id, acquisition_id = frames[frame["frame_id"]]
        verdict = verdicts.get(frame_id)
        if verdict is None or verdict["acquisition_id"] != acquisition_id:
            raise DirectedReviewError("DSA review differs from completed run coverage")
        entries.append(DirectedFrame(
            frame_id=frame["frame_id"], frame_key=frame["frame_key"],
            requested_timestamp=Decimal(frame["requested_timestamp"]),
            actual_timestamp=Decimal(frame["actual_timestamp"]), pts=frame["pts"],
            time_base_numerator=frame["time_base_numerator"],
            time_base_denominator=frame["time_base_denominator"], image_path=None,
            model_classification="flagged" if verdict["visible"] else "cleared",
            reason=verdict["description"], model_id=run["model_name"],
            batch_index=ordinal // config["batch_size"], width=frame["width"], height=frame["height"],
        ))
    scene = archive["scene"]
    display_name = scene_display_name(db, project_id, config["review_scope_id"], scene["title"])
    location = db.execute("""
        SELECT path FROM source_media_location WHERE source_revision_id=? AND is_current=1
    """, (run["source_revision_id"],)).fetchone()
    return DirectedReviewSession(
        run_directory=None, run_id=run_id, archive_id=archive["archive_id"],
        movie_path=location[0] if location else archive["movie"]["source_path"],
        movie_fingerprint=archive["movie"]["fingerprint"], scene_id=scene["id"],
        scene_title=display_name, scene_start=Decimal(scene["start_seconds"]),
        scene_end=Decimal(scene["end_seconds"]), model_id=run["model_name"],
        sampling_rate=archive["sampling"]["sampling_rate"], batch_size=config["batch_size"],
        frames=tuple(entries), project_database=Path(database).resolve(strict=True),
        native_project_id=project_id,
    )


@read_snapshot
def native_review_state(db, session):
    run, config = _load_run(db, session.native_project_id, session.run_id)
    scope = config["review_scope_id"]
    scene, archive, frames = _load_scene(db, session.native_project_id, scope)
    if _has_ambiguous_members(db, scene["frame_set_id"]):
        raise DirectedReviewError("The DSA review scope contains ambiguous frame occurrences")
    by_key = {frame["frame_key"]: frames[frame["frame_id"]] for frame in archive["frames"]}
    heads = _review_heads(db, scope, run["target_revision_id"], {item[0] for item in frames.values()})
    version = semantic_sha256("dsa-review-heads:v1", [
        scope, sorted((frame_id, head["human_assessment_id"]) for frame_id, head in heads.items()),
    ])
    decisions = {}
    for key, (frame_id, _) in by_key.items():
        head = heads.get(frame_id)
        if head and head["decision"] in _CLASSIFICATIONS:
            decisions[key] = HumanFrameDecision(key, _CLASSIFICATIONS[head["decision"]], head["created_at"])
    display_name = scene_display_name(db, session.native_project_id, scope, archive["scene"]["title"])
    return NativeReviewState(decisions, version, heads, by_key, display_name)


def load_native_review_state(session):
    with closing(connect_database(session.project_database)) as db:
        return native_review_state(db, session)


def apply_native_review(session, changes, expected_version, *, skip_unchanged=False):
    """Apply explicit flag, clear or withdrawal only against the displayed review state."""
    with closing(connect_database(session.project_database)) as db, _write_scope(db):
        snapshot = native_review_state(db, session)
        if expected_version != snapshot.version:
            raise ReviewConflict("Review decisions changed. Refresh the editor before saving.")
        if not changes.keys() <= snapshot.frames.keys():
            raise DirectedReviewError("Unknown directed frame key.")
        _, config = _load_run(db, session.native_project_id, session.run_id)
        scope = config["review_scope_id"]
        now = _now()
        applied = {}
        for key, decision in sorted(changes.items()):
            if decision not in {"FLAG", "CLEAR", "WITHDRAW"}:
                raise DirectedReviewError("Unsupported DSA review decision.")
            frame_id, _ = snapshot.frames[key]
            head = snapshot.heads.get(frame_id)
            previous = head["decision"] if head else "WITHDRAW"
            if skip_unchanged and decision == previous:
                continue
            if decision == previous == "WITHDRAW":
                raise DirectedReviewError(f"Frame {key!r} has no human classification to withdraw.")
            append_dsa_review_event(
                db, f"dsa-native-review:{uuid4()}", scope, frame_id, decision, head,
                notes={"model_run_id": session.run_id}, created_at=now,
            )
            if decision != "WITHDRAW":
                applied[key] = HumanFrameDecision(key, _CLASSIFICATIONS[decision], now)
            elif skip_unchanged:
                applied[key] = None
        return applied


def regenerate_native_review_image(session, frame, review_source):
    with closing(connect_database(session.project_database)) as db:
        _, config = _load_run(db, session.native_project_id, session.run_id)
        acquisition = _id("acquisition", config["review_scope_id"], frame.frame_id)
        return regenerate_frame_image(db, acquisition, review_source=review_source)
