"""Read a sealed native Pass 1 window for the shared Pass 2 workflow."""

from decimal import Decimal
from fractions import Fraction
from itertools import pairwise

from aeyes.analysis.directed_review import DirectedFrame, DirectedReviewSession
from aeyes.analysis.directed_scene import validate_scene_specification
from aeyes.video.sampler import _fraction_to_decimal, movie_relative_timestamp

from .dsa_evidence import original
from .dsa_parity import _object
from .pass1_native import load_native_pass1_scan
from .pass1_v3 import _id


def read_pass1_pass2_editorial(db, revision_id, builder, frames, raw):
    """Bind the saved intent to the completed window and its ordered submissions."""
    snapshot = _object(raw)
    handoff, block = snapshot["handoff"], snapshot["block"]
    if (
        handoff["authority"] != "pass1-native"
        or _id("handoff", handoff) != builder["handoff_id"]
        or _id("block-revision", builder["handoff_id"], block["revision"]) != revision_id
        or block["source_run_id"] != handoff["model_run_id"]
    ):
        raise ValueError("Pass 1 editorial snapshot differs from the finalized revision")
    scan, model = handoff["scan_id"], handoff["model_run_id"]
    _, config, _, _ = load_native_pass1_scan(db, builder["project_id"], scan)
    run = db.execute("""
        SELECT r.pass1_scan_id,r.model_name,
               json_extract(r.configuration_json,'$.window_index') AS window_index
        FROM model_run r WHERE r.model_run_id=? AND r.project_id=? AND r.source_revision_id=?
          AND r.workflow_type='pass1' AND r.status='completed'
          AND json_extract(r.configuration_json,'$.legacy_run_key')=?
    """, (model, builder["project_id"], builder["source_revision_id"], scan)).fetchone()
    if (
        run is None or config["source_revision_id"] != builder["source_revision_id"]
        or block["archive_id"] != scan or block["scene_id"] != run["pass1_scan_id"]
    ):
        raise ValueError("Pass 1 revision does not identify its completed window")
    index = run["window_index"]
    artifact = _object(original(db, scan, "attempt", f"pass1/window-{index}/completed"))
    attempt = _object(original(db, scan, "attempt", f"pass1/window-{index}/attempt-{artifact['attempt_number']}/passed"))
    occurrence = _object(original(db, scan, "run", "pass1/occurrences"))
    base = Fraction(*config["time_base"])
    origin = Decimal(config["origin_seconds"])
    targets = artifact["submitted_frames"]
    if (
        artifact["run_id"] != scan or artifact["window"]["index"] != index
        or artifact["processing"]["model_id"] != run["model_name"]
        or artifact["movie"]["fingerprint"] != config["source_full_sha256"]
        or targets != attempt["submitted_frames"]
        or len(targets) != len(frames)
        or any(a["pts"] >= b["pts"] for a, b in pairwise(frames))
    ):
        raise ValueError("Saved Pass 1 revision did not retain its original assessed window")

    assessments = artifact["frame_assessments"]
    coverage = db.execute("""
        SELECT c.frame_id,i.acquisition_id,a.decoder,a.normalization_json,
               a.requested_time_num,a.requested_time_den
        FROM run_frame_coverage c JOIN invocation_frame i USING(invocation_frame_id)
        JOIN frame_acquisition a USING(acquisition_id)
        WHERE c.model_run_id=? AND c.status='completed'
    """, (model,)).fetchall()
    by_id = {row["frame_id"]: row for row in coverage}
    adapted, session_frames, images = [], [], {}
    for saved, frame, editorial, target, assessment, digest in zip(
        handoff["frames"], frames, block["frames"], targets, assessments,
        attempt["submission"]["image_sha256"], strict=True,
    ):
        key = frame["frame_id"]
        acquisition = by_id.get(key)
        if acquisition is None:
            raise ValueError("Saved Pass 1 reference is outside its assessed coverage")
        metadata = _object(acquisition["normalization_json"].encode())
        if (
            any(frame[k] != value for k, value in saved.items())
            or key != editorial["frame_key"]
            or frame["decision"] != editorial["editorial_status"].upper()
            or acquisition["acquisition_id"] != frame["acquisition_id"]
            or acquisition["decoder"] != config["decoder"]
            or metadata["decode_id"] != occurrence["decode_id"]
            or frame["stream_id"] != config["stream_id"]
            or target["role"] != "target"
            or target["frame_id"] != assessment["frame_id"]
            or any(metadata[k] != value for k, value in target.items())
            or target["pts"] != frame["pts"]
            or Fraction(target["time_base_numerator"], target["time_base_denominator"]) != base
            or Decimal(target["actual_timestamp"]) != movie_relative_timestamp(frame["pts"], base, origin)
        ):
            raise ValueError("Pass 1 acquisition differs from its finalized editorial reference")
        requested = Fraction(acquisition["requested_time_num"], acquisition["requested_time_den"])
        if _fraction_to_decimal(requested) != Decimal(target["requested_timestamp"]):
            raise ValueError("Pass 1 editorial reference differs from its requested timestamp")
        adapted.append(dict(saved, legacy_key=key, stream_index=config["stream_index"]))
        session_frames.append(DirectedFrame(
            target["frame_id"], key, Decimal(target["requested_timestamp"]),
            Decimal(target["actual_timestamp"]), frame["pts"], base.numerator, base.denominator,
            None, "flagged" if assessment["category_assessments"] else "cleared", "",
            run["model_name"], index, target["width"], target["height"],
        ))
        images[key] = digest

    return {
        **handoff, "frames": adapted, "decode_id": occurrence["decode_id"],
        "scene_start": artifact["window"]["start_seconds"], "scene_end": artifact["window"]["end_seconds"],
        "movie_timeline_origin_seconds": str(origin), "source_sha256": config["source_full_sha256"],
        "pass1_config": config, "pass1_session_frames": tuple(session_frames),
        "pass1_model": run["model_name"], "pass1_images": images,
    }, block, snapshot


def pass1_review_session(handoff, block, source):
    """Project the single window into the shared boundary planner's input shape."""
    frames = handoff["pass1_session_frames"]
    return DirectedReviewSession(
        None, handoff["model_run_id"], handoff["scan_id"], str(source), handoff["source_sha256"],
        block["scene_id"], "Pass 1 window", Decimal(handoff["scene_start"]), Decimal(handoff["scene_end"]),
        handoff["pass1_model"], "", len(frames), frames,
    )


def pass1_vision_scene(handoff, block, target):
    """Use one explicit target for this window without aggregating observations."""
    if not block["blocks"] and target is None:
        return None
    if not isinstance(target, dict):
        raise TypeError("Supply a vision target category and instructions for this Pass 1 run")
    category = target.get("category")
    instructions = target.get("instructions")
    exclusions = target.get("exclusions", [])
    scene = validate_scene_specification({
        "schema_version": "1.0.0",
        "scene": {
            "id": block["scene_id"], "title": "Pass 1 window",
            "description": "A saved Pass 1 window with explicit CUT and KEEP frames.",
            "start_seconds": handoff["scene_start"], "end_seconds": handoff["scene_end"],
            "filters": [{"category": category, "instructions": instructions, "exclusions": exclusions}],
        },
    })["scene"]
    return scene
