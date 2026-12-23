"""Read-only qualification and explicit persistence for new legacy Pass 2 runs."""

from __future__ import annotations

import sqlite3
from decimal import Decimal
from fractions import Fraction
from hashlib import sha256
from pathlib import Path

from aeyes.analysis.directed_blocks import block_draft_payload
from aeyes.analysis.directed_review import HumanFrameDecision
from aeyes.analysis.pass2_handoff import load_pass2_input
from aeyes.video.sampler import movie_relative_timestamp

from .database import read_snapshot
from .dsa_editorial import _block_content, reopen_dsa_editorial
from .dsa_evidence import latest_original, original, verify_original
from .dsa_parity import _evidence_file, _object
from .hashing import canonical_json_bytes, semantic_sha256
from .pass1_pass2_input import read_pass1_pass2_editorial
from .pass2_editorial import ResolvedBoundary, _blocks, _frame_index, _result, _source_frames
from .pass2_evidence import _read_decode, _require_extension, _require_write_guards
from .pass2_outputs import verify_pass2_source
from .source import _write_scope


def open_pass2_readonly(path):
    db = sqlite3.connect(Path(path).resolve(strict=True).as_uri() + "?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    return db


@read_snapshot
def _editorial(db, revision_id):
    _require_extension(db)
    builder, frames = _source_frames(db, revision_id)
    pass1_raw = None
    if revision_id.startswith("pass1-v3-block-revision:") and db.execute(
        "SELECT 1 FROM sqlite_schema WHERE name='dsa_original_evidence'"
    ).fetchone():
        pass1_raw = original(db, revision_id, "run", "pass1-editorial")
    if pass1_raw is not None:
        handoff, legacy, snapshot = read_pass1_pass2_editorial(db, revision_id, builder, frames, pass1_raw)
        review = {
            "pass1_scan_id": handoff["scan_id"],
            "review_event_ids": [
                item["review_head"]["human_assessment_id"] if item["review_head"] else None
                for item in handoff["observations"]
            ],
        }
        snapshot_type = "pass1-editorial-snapshot:v1"
    else:
        snapshot = reopen_dsa_editorial(db, revision_id)
        handoff, legacy = snapshot["handoff"], snapshot["legacy_block"]
        review = {
            "review_scope_id": handoff["review_scope_id"],
            "review_event_ids": [item["review_event_id"] for item in handoff["frames"]],
        }
        snapshot_type = "dsa-editorial-snapshot:v1"
    return handoff, legacy, frames, {
        "project_id": builder["project_id"],
        "source_revision_id": builder["source_revision_id"],
        "stream_id": frames[0]["stream_id"],
        "decode_id": handoff["decode_id"],
        "handoff_id": builder["handoff_id"],
        "handoff_hash": builder["hh"],
        "block_builder_revision_id": revision_id,
        "block_builder_hash": builder["bh"],
        "editorial_snapshot_hash": semantic_sha256(snapshot_type, snapshot),
        "analysis_run_id": handoff["model_run_id"],
        "movie_timeline_origin": handoff["movie_timeline_origin_seconds"],
        **review,
    }


@read_snapshot
def load_qualified_pass2_input(db, revision_id, archive_directory, revision, *, manifest_path):
    """Load Pass 2 from the review decisions sealed with the finalized database revision."""
    handoff, legacy, _, pins = _editorial(db, revision_id)
    if "pass1_scan_id" in pins:
        raise ValueError("Open this native Pass 1 revision in the project dashboard")
    if legacy["revision"] != revision:
        raise ValueError("Requested Block Builder number differs from the pinned database revision")
    decisions = {}
    for frame in handoff["frames"]:
        classification = {"FLAG": "flagged", "CLEAR": "cleared"}.get(frame["review_decision"])
        if classification is not None:
            key = frame["legacy_key"]
            decisions[key] = HumanFrameDecision(key, classification, "")
    legacy_input = load_pass2_input(
        archive_directory, revision, manifest_path=manifest_path,
        allow_keep_only=True, pinned_review=decisions,
    )
    draft = block_draft_payload(legacy_input.draft)
    raw = legacy_input.revision_path.read_bytes()
    if (
        sha256(raw).hexdigest() != legacy_input.revision_sha256
        or _object(raw) != legacy
        or canonical_json_bytes(_block_content(draft))
        != canonical_json_bytes(_block_content(legacy))
        or Fraction(legacy_input.session.scene_start) != Fraction(handoff["scene_start"])
        or Fraction(legacy_input.session.scene_end) != Fraction(handoff["scene_end"])
    ):
        raise ValueError("Legacy Pass 2 input differs from the pinned database editorial revision")
    archive = latest_original(db, pins["review_scope_id"], "archive")
    if archive is None or archive != _evidence_file(
        legacy_input.archive_directory, "archive-manifest.json"
    ):
        raise ValueError("Legacy archive differs from the database acquisition evidence")
    original_frames = _object(archive)["frames"]
    for entry, frame in zip(original_frames, legacy_input.session.frames, strict=True):
        if sha256(frame.image_path.read_bytes()).hexdigest() != entry["image_sha256"]:
            raise ValueError("Legacy reference image differs from the database acquisition evidence")
    _, source_stat = verify_pass2_source(db, pins["stream_id"], legacy_input.movie.source_path)
    qualification = {
        "schema_version": 1, "pins": pins, "legacy_revision_sha256": legacy_input.revision_sha256,
    }
    return legacy_input, qualification, source_stat


def _boundary_selection(boundary, side, keep, cut, decoded, base, stream_index, origin, edge):
    method = boundary["method"]
    legacy_time = Fraction(boundary["boundary_timestamp"])
    if method in {"defaulted_to_keep", "defaulted_to_range_limit"}:
        if method != ("defaulted_to_keep" if keep else "defaulted_to_range_limit"):
            raise ValueError("Legacy fallback contradicts the database KEEP reference")
        expected = boundary["keep_reference"]["timestamp"] if keep else edge
        if legacy_time != Fraction(expected):
            raise ValueError("Legacy fallback timestamp differs from its reference")
        return None, "fallback"
    if method == "shot_aligned":
        detector = boundary["scdet_evidence"]
        timing = detector["stream"]
        if timing["index"] != stream_index or Fraction(timing["timeline_origin"]) != origin:
            raise ValueError("Shot evidence uses a different stream or movie timeline")
        cluster = detector["clusters"][detector["selected_cluster_index"]]
        [position] = [item for item in detector["raw_detections"]
                      if item["frame_number_local"] == cluster["representative_frame_number_local"]]
        if position["pts"] != cluster["representative_pts"]:
            raise ValueError("Selected shot frame differs from the detector evidence")
        selected_method = "scdet"
    elif method == "content_refined":
        bracket = boundary["vision"]["resolved_bracket"]
        if bracket["side"] != side:
            raise ValueError("Vision bracket side differs from the task")
        positions = [bracket[key] for key in (("keep", "cut") if side == "start" else ("cut", "keep"))]
        indexes = [_frame_index(decoded, item["pts"]) for item in positions]
        if (
            indexes[1] != indexes[0] + 1
            or any(Fraction(item["time_base_numerator"], item["time_base_denominator"]) != base
                   for item in positions)
            or keep is None
            or not min(keep["pts"], cut["pts"]) <= positions[0]["pts"]
            <= positions[1]["pts"] <= max(keep["pts"], cut["pts"])
        ):
            raise ValueError("Vision bracket is not adjacent within the database task")
        position = positions[1]
        selected_method = "vision"
    else:
        raise ValueError("Unknown Pass 2 resolution method")

    pts = position["pts"]
    if (
        Fraction(position["time_base_numerator"], position["time_base_denominator"]) != base
        or Fraction(position["timestamp"]) != legacy_time
    ):
        raise ValueError("Selected Pass 2 frame and legacy timestamp disagree")
    _frame_index(decoded, pts)
    if keep is None or (side == "end" and pts == cut["pts"]):
        return None, "legacy_candidate_disallowed_by_exact_contract"
    return ResolvedBoundary(selected_method, pts, canonical_json_bytes(boundary).decode()), "candidate"


def _selection_pairs(handoff, legacy, frames, blocks, decoded, base, stream_index, origin):
    legacy_keys = {item["frame_id"]: item["legacy_key"] for item in handoff["frames"]}
    selections = []
    for payload, saved, block in zip(blocks, legacy["blocks"], _blocks(frames), strict=True):
        if (
            payload["block_id"] != saved["block_id"]
            or payload["source_cut"]["frame_keys"] != saved["frame_keys"]
        ):
            raise ValueError("Pass 2 CUT membership differs from the database editorial revision")
        before, first, last, after = block
        pair = []
        for side, keep, cut in (("start", before, first), ("end", after, last)):
            boundary = payload["boundaries"][side]
            vision = boundary["vision"]
            if (
                boundary["task_id"] != f'{saved["block_id"]}:{side}'
                or boundary["side"] != side
                or boundary["keep_reference"]["frame_key"] != (legacy_keys[keep["frame_id"]] if keep else None)
                or boundary["cut_reference"]["frame_key"] != legacy_keys[cut["frame_id"]]
                or len(vision["attempts"]) != vision["model_requests_attempted"]
                or len(vision["candidate_evaluations"]) > len(vision["attempts"])
            ):
                raise ValueError("Pass 2 task or model evidence does not match the pinned input")
            for attempt in vision["attempts"]:
                position = attempt["candidate"]
                pts = position["pts"]
                _frame_index(decoded, pts)
                if (
                    Fraction(*position["time_base"]) != base
                    or keep is None
                    or not min(keep["pts"], cut["pts"]) < pts < max(keep["pts"], cut["pts"])
                ):
                    raise ValueError("Vision candidate does not belong to the exact boundary task")
            edge = handoff["scene_start" if side == "start" else "scene_end"]
            pair.append(_boundary_selection(
                boundary, side, keep, cut, decoded, base, stream_index, origin, edge,
            ))
        selections.append(pair)
    return selections


def validate_hardware_boundary_evidence(block, ticks, base, origin, stream_index, ambiguous):
    """Check software observations against their qualified hardware stream before checkpointing."""
    def validate(pts, time_base):
        if time_base != base or pts in ambiguous:
            raise ValueError("Software boundary evidence differs from the qualified D3D11VA stream")
        _frame_index(ticks, pts)

    for boundary in block["boundaries"].values():
        detector = boundary["scdet_evidence"]
        if detector is not None:
            timing = detector["stream"]
            if (
                timing["index"] != stream_index or Decimal(timing["timeline_origin"]) != origin
                or Fraction(timing["time_base_numerator"], timing["time_base_denominator"]) != base
            ):
                raise ValueError("Software scdet differs from the qualified D3D11VA stream timing")
            for detection in detector["raw_detections"]:
                validate(detection["pts"], Fraction(
                    detection["time_base_numerator"], detection["time_base_denominator"],
                ))
        for attempt in boundary["vision"]["attempts"]:
            position = attempt["candidate"]
            validate(position["pts"], Fraction(*position["time_base"]))


def _verify_hardware_checkpoints(db, handoff, pins, manifest, blocks, observation, base, origin):
    processing = manifest.get("boundary_processing")
    if "pass1_config" in handoff:
        acquisition_decoder = handoff["pass1_config"]["decoder"]
    else:
        archive = _object(latest_original(db, pins["review_scope_id"], "archive"))
        acquisition_decoder = archive["sampling"]["decoder"]
    if (processing is None or processing["acquisition_decoder"] != acquisition_decoder
            or processing["occurrence_decode_id"] != pins["decode_id"]
            or processing["software_scdet_ffmpeg_build"] != observation["census"]["ffmpeg_build"]):
        raise ValueError("Missing qualified D3D11VA Pass 2 provenance")
    verify_boundary_references(db, handoff, pins, blocks)
    index = handoff["frames"][0]["stream_index"]
    for block in blocks:
        validate_hardware_boundary_evidence(block, observation["pts"], base, origin, index, ())


def verify_boundary_references(db, handoff, pins, blocks):
    images = handoff.get("pass1_images")
    if images is None:
        archive = _object(latest_original(db, pins["review_scope_id"], "archive"))
        images = {frame["frame_key"]: frame["image_sha256"] for frame in archive["frames"]}
    original_refs = {
        frame["legacy_key"]: {
            "acquisition_id": frame["acquisition_id"], "frame_id": frame["frame_id"],
            "original_sha256": images[frame["legacy_key"]],
            "regenerated_sha256": images[frame["legacy_key"]],
        }
        for frame in handoff["frames"]
    }
    for block in blocks:
        references = block["regenerated_references"]
        if any(original_refs.get(key) != value for key, value in references.items()):
            raise ValueError("Pass 2 reference differs from the sealed acquisition")
        for boundary in block["boundaries"].values():
            if boundary["vision"]["attempts"] and any(
                boundary[key]["frame_key"] not in references
                for key in ("keep_reference", "cut_reference")
            ):
                raise ValueError("Pass 2 model evidence lacks qualified references")


def rebuild_qualified_result(db, revision_id, workflow, *, check_known_ambiguity=True):
    """Recompute exact intent and the parity report solely from sealed database evidence."""
    handoff, legacy, frames, pins = _editorial(db, revision_id)
    manifest, blocks = workflow["manifest"], workflow["blocks"]
    qualification = manifest["database_editorial"]
    identity = manifest["input"]
    native = manifest.get("authority") == "database"
    revision_pin = "revision_sha256" if native else "legacy_revision_sha256"
    if (
        ("pass1_scan_id" in pins and not native)
        or qualification["schema_version"] != 1
        or qualification["pins"] != pins
        or manifest["status"] != "completed"
        or manifest["configuration"]["decoder"] != "software"
        or identity["revision_sha256"] != qualification[revision_pin]
        or any(identity[key] != legacy[key] for key in (
            "archive_id", "scene_id", "source_run_id", "revision", "decision_fingerprint",
        ))
        or sorted(manifest["blocks"]) != sorted(item["block_id"] for item in blocks)
    ):
        raise ValueError("Completed Pass 2 manifest does not match the pinned editorial input")
    if native:
        _verify_native_checkpoints(db, legacy, manifest, blocks)
    for payload in blocks:
        record = manifest["blocks"][payload["block_id"]]
        if (
            record["status"] != "completed"
            or payload["database_editorial"] != qualification
            or payload["qualification_run_id"] != manifest["run_id"]
            or record["final_cut_interval"] != payload["final_cut_interval"]
            or any(payload["input"][key] != value for key, value in identity.items() if key != "movie_fingerprint")
            or payload["input"]["movie"]["fingerprint"] != identity["movie_fingerprint"]
        ):
            raise ValueError("Pass 2 block artifacts do not match the completed manifest")
    _, observation = _read_decode(db, pins["decode_id"])
    base = Fraction(*observation["time_base"])
    origin = Fraction(pins["movie_timeline_origin"])
    if native and observation["decoder"] == "ffmpeg-d3d11va":
        _verify_hardware_checkpoints(db, handoff, pins, manifest, blocks, observation, base, Decimal(
            pins["movie_timeline_origin"],
        ))
    elif native and "pass1_scan_id" in pins:
        verify_boundary_references(db, handoff, pins, blocks)
    pairs = _selection_pairs(handoff, legacy, frames, blocks, observation["pts"], base,
                             handoff["frames"][0]["stream_index"], origin)
    exact = _result(
        db, revision_id, pins["decode_id"],
        (Fraction(handoff["scene_start"]), Fraction(handoff["scene_end"])),
        [[item[0] for item in pair] for pair in pairs],
        check_known_ambiguity=check_known_ambiguity,
    )
    parity = []
    origin_decimal = Decimal(pins["movie_timeline_origin"])
    for payload, interval, pair in zip(blocks, exact["intervals"], pairs, strict=True):
        for (side, field), (_, reason) in zip(
            (("start", "start_seconds"), ("end", "end_seconds_exclusive")), pair, strict=True,
        ):
            boundary = payload["boundaries"][side]
            legacy_time = Fraction(payload["final_cut_interval"][field])
            if Fraction(boundary["boundary_timestamp"]) != legacy_time:
                raise ValueError("Legacy interval and boundary evidence disagree")
            pts = interval[f"{side}_pts"]
            exact_time = pts * base - origin
            display_time = (
                Decimal(pts) * Decimal(base.numerator) / Decimal(base.denominator) - origin_decimal
                if boundary["method"] == "shot_aligned" else
                movie_relative_timestamp(pts, base, origin_decimal)
            )
            if legacy_time == exact_time:
                status = "matched"
            elif legacy_time == Fraction(display_time):
                status = "decimal_representation"
            elif reason != "candidate":
                status = "exact_contract_adjustment"
            else:
                raise ValueError("Eligible Pass 2 candidate differs from the legacy timestamp")
            parity.append({
                "block_id": payload["block_id"], "side": side, "status": status,
                "legacy_method": boundary["method"], "basis": reason,
                "legacy_seconds": boundary["boundary_timestamp"],
                "exact_seconds": [exact_time.numerator, exact_time.denominator],
                "exact_method": interval[f"{side}_boundary"]["method"],
            })
    return {**exact, "schema_version": 2, "workflow": workflow, "parity": parity}


def _verify_native_checkpoints(db, revision, manifest, blocks):
    run_id = manifest["run_id"]
    plan = {key: value for key, value in manifest.items() if key not in {"blocks", "status"}}
    plan["block_ids"] = [payload["block_id"] for payload in blocks]
    verify_original(db, run_id, "run", "pass2-plan", canonical_json_bytes(plan))
    if manifest["input"]["revision_sha256"] != sha256(canonical_json_bytes(revision)).hexdigest():
        raise ValueError("Database Pass 2 revision differs from its sealed intent")
    for block in blocks:
        block_id = block["block_id"]
        raw = original(db, run_id, "attempt", f"pass2/{block_id}")
        if (raw != canonical_json_bytes(block)
                or sha256(raw).hexdigest() != manifest["blocks"][block_id]["sha256"]):
            raise ValueError("Database Pass 2 block differs from its committed checkpoint")


@read_snapshot
def compare_pass2_workflow(db, run_directory):
    """Compare a newly qualified legacy run with its pinned database input, without writes."""
    root = Path(run_directory).resolve(strict=True)
    raw = _evidence_file(root, "pass2-manifest.json")
    manifest = _object(raw)
    if not manifest.get("database_editorial"):
        raise ValueError("Pass 2 run was not started with database qualification")
    blocks = []
    for record in manifest["blocks"].values():
        artifact = _evidence_file(root, record["artifact"])
        if sha256(artifact).hexdigest() != record.get("sha256"):
            raise ValueError("Legacy Pass 2 block artifact changed")
        blocks.append(_object(artifact))
    if raw != _evidence_file(root, "pass2-manifest.json"):
        raise ValueError("Legacy Pass 2 manifest changed during comparison")
    revision_id = manifest["database_editorial"]["pins"]["block_builder_revision_id"]
    result = rebuild_qualified_result(db, revision_id, {
        "manifest": manifest, "blocks": blocks, "legacy_manifest_sha256": sha256(raw).hexdigest(),
    })
    return _result_id(result), result


def _result_id(result):
    return semantic_sha256("pass2-editorial-result:v2", result)


def persist_pass2_workflow(db, run_directory, expected_comparison_id):
    """Repeat the read-only comparison under the writer lock, then append its exact result."""
    _require_write_guards(db)
    with _write_scope(db):
        identity, result = compare_pass2_workflow(db, run_directory)
        if identity != expected_comparison_id:
            raise ValueError("Pass 2 comparison changed. Review the new read-only report first.")
        db.execute("""
            INSERT INTO pass2_editorial_result VALUES (?,?,?,?)
            ON CONFLICT(result_id) DO NOTHING
        """, (identity, result["block_builder_revision_id"], result["decode_id"],
              canonical_json_bytes(result).decode()))
        return identity
