"""Pass 1 single-window adapter for shared Block Builder and Pass 2 planning."""

import json
from dataclasses import asdict
from decimal import Decimal
from fractions import Fraction
from pathlib import Path

from aeyes.analysis.directed_blocks import block_draft_payload, build_block_draft
from aeyes.analysis.directed_review import DirectedFrame, DirectedReviewSession
from aeyes.analysis.pass2_planner import plan_block_boundaries
from aeyes.video.sampler import _fraction_to_decimal

from .database import read_snapshot
from .hashing import semantic_sha256
from .navigation import _pass1_manifest
from .pass1_v3 import _id
from .reconstruction import _query_all, _query_one


@read_snapshot
def plan_pass1_handoff(db, model_run_id, editorial_overrides):
    """Plan one assessed window with explicit CUT/KEEP for every frame bearing findings."""
    selected = _query_one(db, """
        SELECT r.*,json_extract(r.configuration_json,'$.legacy_run_key') AS run_key,
            json_extract(r.configuration_json,'$.window_index') AS window_index
        FROM model_run r WHERE model_run_id=? AND workflow_type='pass1' AND status='completed'
    """, (model_run_id,))
    if selected is None or not selected["run_key"]:
        raise ValueError("Select one completed, projected Pass 1 window model run")
    run_key = selected["run_key"]
    manifest = _pass1_manifest(db, run_key)
    window, = (w for w in manifest["windows"] if w["index"] == selected["window_index"])
    if window["status"] != "completed":
        raise ValueError("Pass 1 window is incomplete")
    rows = _query_all(db, """
        SELECT f.frame_id,f.pts,s.time_base_num,s.time_base_den,a.acquisition_id,
               a.normalization_json,a.requested_time_num,a.requested_time_den,
               i.invocation_frame_id
        FROM frame_set_member m JOIN canonical_frame f USING(frame_id)
        JOIN video_stream s USING(stream_id)
        JOIN run_frame_coverage c ON c.frame_id=f.frame_id AND c.model_run_id=?
        JOIN invocation_frame i USING(invocation_frame_id)
        JOIN frame_acquisition a USING(acquisition_id)
        WHERE m.frame_set_id=? AND c.status='completed' ORDER BY m.ordinal
    """, (model_run_id, selected["input_frame_set_id"]))
    expected, = db.execute("SELECT member_count FROM frame_set WHERE frame_set_id=?",
                           (selected["input_frame_set_id"],)).fetchone()
    if not rows or len(rows) != expected:
        raise ValueError("Handoff requires full assessed coverage of the selected window")

    frames, observations, unresolved = [], [], []
    for row in rows:
        identity = row["frame_id"]
        meta = json.loads(row["normalization_json"])
        found = _query_all(db, """
            SELECT a.assessment_id,c.name,a.raw_json FROM model_assessment a
            JOIN taxonomy_category c USING(category_id)
            WHERE a.invocation_frame_id=? ORDER BY a.assessment_id
        """, (row["invocation_frame_id"],))
        outcomes = set()
        for finding in found:
            scope = _id("review", run_key, f"v3:{window['index']}:{meta['frame_id']}:{finding['name']}")
            head = _query_one(db, """
                SELECT human_assessment_id,decision,notes FROM human_assessment h
                WHERE review_scope_id=? AND frame_id=? AND NOT EXISTS (
                    SELECT 1 FROM human_assessment child
                    WHERE child.supersedes_assessment_id=h.human_assessment_id
                )
            """, (scope, identity))
            if head and head["decision"] in {"keep", "reject"}:
                outcomes.add(head["decision"])
            observations.append({
                "frame_id": identity, "assessment_id": finding["assessment_id"],
                "finding": json.loads(finding["raw_json"]), "review_scope_id": scope,
                "review_head": dict(head) if head else None,
            })
        if len(outcomes) > 1:
            raise ValueError(f"Opposing observation decisions on {identity} require editorial approval")
        if found and identity not in editorial_overrides:
            unresolved.append(identity)
        frames.append(DirectedFrame(
            meta["frame_id"], identity,
            _fraction_to_decimal(Fraction(row["requested_time_num"], row["requested_time_den"])),
            Decimal(meta["actual_timestamp"]), row["pts"], row["time_base_num"], row["time_base_den"],
            Path(), "flagged" if found else "cleared", "", selected["model_name"],
            window["index"], meta["width"], meta["height"],
        ))
    if unresolved:
        raise ValueError("Supply explicit CUT or KEEP for frames with findings: " + ", ".join(unresolved))
    session = DirectedReviewSession(
        Path(), model_run_id, run_key, manifest["movie"]["source_path"], None,
        selected["pass1_scan_id"], f"Pass 1 window {window['index']}",
        Decimal(window["start_seconds"]), Decimal(window["end_seconds"]),
        selected["model_name"], "", len(frames), tuple(frames),
    )
    draft = build_block_draft(session, {}, editorial_overrides)
    payload = block_draft_payload(draft)
    pin = semantic_sha256("pass1-single-window-handoff:v1", [payload, observations])
    plan = plan_block_boundaries(session, draft, revision=1, revision_sha256=pin)
    return {
        "handoff_plan_id": pin, "source_revision_id": selected["source_revision_id"],
        "model_run_id": model_run_id, "observations": observations, "block_builder": payload,
        "pass2_plan": asdict(plan),
    }
