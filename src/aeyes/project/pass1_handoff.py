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
from .dsa_editorial import retired_revision_number, seal_block_collection
from .dsa_evidence import original, preserve
from .dsa_parity import _object
from .hashing import canonical_json_bytes, semantic_sha256
from .navigation import _pass1_manifest
from .pass1_native import load_native_pass1_scan
from .pass1_v3 import _id
from .reconstruction import _query_all, _query_one
from .source import _write_scope


@read_snapshot
def plan_pass1_handoff(db, model_run_id, editorial_overrides, *, include_frames=False):
    """Plan one assessed window with explicit CUT/KEEP for every frame bearing findings."""
    selected = _query_one(db, """
        SELECT r.*,json_extract(r.configuration_json,'$.legacy_run_key') AS run_key,
            json_extract(r.configuration_json,'$.window_index') AS window_index
        FROM model_run r WHERE model_run_id=? AND workflow_type='pass1' AND status='completed'
    """, (model_run_id,))
    if selected is None or not selected["run_key"]:
        raise ValueError("Select one completed, projected Pass 1 window model run")
    run_key = selected["run_key"]
    index = selected["window_index"]
    if run_key.startswith("pass1-native:"):
        _, config, _, _ = load_native_pass1_scan(db, selected["project_id"], run_key)
        raw = original(db, run_key, "attempt", f"pass1/window-{index}/completed")
        if raw is None:
            raise ValueError("Pass 1 window is incomplete")
        artifact = _object(raw)
        window = {"index": index, "start_seconds": artifact["window"]["start_seconds"],
                  "end_seconds": artifact["window"]["end_seconds"]}
        location = _query_one(db, """
            SELECT path FROM source_media_location WHERE source_revision_id=? AND is_current=1
        """, (config["source_revision_id"],))
        source_path = location["path"] if location else artifact["movie"]["source_path"]
    else:
        manifest = _pass1_manifest(db, run_key)
        window, = (w for w in manifest["windows"] if w["index"] == index)
        if window["status"] != "completed":
            raise ValueError("Pass 1 window is incomplete")
        source_path = manifest["movie"]["source_path"]
    rows = _query_all(db, """
        SELECT f.frame_id,f.pts,s.time_base_num,s.time_base_den,a.acquisition_id,
               f.project_id,f.source_revision_id,f.stream_id,m.ordinal,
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
        Path(), model_run_id, run_key, source_path, None,
        selected["pass1_scan_id"], f"Pass 1 window {window['index']}",
        Decimal(window["start_seconds"]), Decimal(window["end_seconds"]),
        selected["model_name"], "", len(frames), tuple(frames),
    )
    draft = build_block_draft(session, {}, editorial_overrides)
    payload = block_draft_payload(draft)
    pin = semantic_sha256("pass1-single-window-handoff:v1", [payload, observations])
    plan = plan_block_boundaries(session, draft, revision=1, revision_sha256=pin)
    result = {
        "handoff_plan_id": pin, "source_revision_id": selected["source_revision_id"],
        "model_run_id": model_run_id, "observations": observations, "block_builder": payload,
        "pass2_plan": asdict(plan),
    }

    if include_frames:
        result["frames"] = [
            {key: row[key] for key in (
                "frame_id", "pts", "acquisition_id", "project_id", "source_revision_id", "stream_id", "ordinal",
            )} | {"origin_type": "analysis"} for row in rows
        ]
    return result


def pass1_plan_version(plan):
    return semantic_sha256("pass1-window-editorial-selection:v1", [
        plan["model_run_id"], plan["observations"], plan["block_builder"]["decision_fingerprint"],
        plan["block_builder"]["editorial_overrides"],
    ])


def save_native_pass1_revision(db, project_id, scan_id, model_run_id, overrides, expected_version):
    """Seal a single assessed window without merging its observations or review scopes."""
    with _write_scope(db):
        load_native_pass1_scan(db, project_id, scan_id)
        run = _query_one(db, """
            SELECT source_revision_id FROM model_run WHERE project_id=? AND model_run_id=?
            AND workflow_type='pass1' AND status='completed'
            AND json_extract(configuration_json,'$.legacy_run_key')=?
        """, (project_id, model_run_id, scan_id))
        if run is None:
            raise ValueError("Select a completed window from this Pass 1 scan")
        plan = plan_pass1_handoff(db, model_run_id, overrides, include_frames=True)
        if expected_version != pass1_plan_version(plan):
            raise ValueError("Pass 1 review or frame choices changed. Check the boundary plan again.")
        block = plan["block_builder"]
        handoff = {
            "authority": "pass1-native", "model_run_id": model_run_id,
            "scan_id": scan_id, "frames": plan["frames"],
            "observations": plan["observations"],
        }
        handoff_id = _id("handoff", handoff)
        number = db.execute("""
            SELECT COALESCE(MAX(b.revision_number),0)+1 FROM block_builder_revision b
            JOIN dsa_original_evidence e ON e.owner_id=b.block_builder_revision_id
            WHERE e.kind='run' AND e.name='pass1-editorial'
            AND json_extract(CAST(e.payload AS TEXT),'$.handoff.model_run_id')=?
        """, (model_run_id,)).fetchone()[0]
        number = max(number, retired_revision_number(db, model_run_id) + 1)
        revision_id = _id("block-revision", handoff_id, number)
        block["revision"] = number
        seal_block_collection(db, handoff_id, revision_id, number, handoff, block)
        preserve(db, revision_id, "run", "pass1-editorial", canonical_json_bytes({
            "handoff": handoff, "block": block,
            "plan_version": expected_version,
        }))
        return revision_id
