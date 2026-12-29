"""Stable-ID navigation over project records and retained workflow evidence."""

import json
from dataclasses import asdict
from hashlib import sha256
from pathlib import Path

from .database import read_snapshot
from .dsa_evidence import latest_original, original
from .dsa_native import pending_native_scenes, scene_display_names
from .dsa_native_pass2 import native_pass2_runs
from .native_exports import export_destinations
from .native_worker import worker_status
from .pass1_native import native_pass1_scans
from .reconstruction import _artifact_states, _query_all, plan_reconstruction
from .reconstruction_dispatch import TRUSTED_HANDLER_SPECS
from .source import source_snapshot_state, source_verification_policy


def _rows(db, sql, *args):
    return [dict(row) for row in _query_all(db, sql, args)]


def _present(path):
    try:
        return "present (identity unchecked)" if Path(path).is_file() else "missing"
    except OSError:
        return "inaccessible"


def _asset_root_availability(path):
    if path is None:
        return "missing"
    try:
        return "present" if Path(path).is_dir() else "missing"
    except OSError:
        return "inaccessible"


def _pass1_manifest(db, key):
    rows = _rows(db, """
        WITH latest AS (
            SELECT run_key,evidence_json FROM pass1_v3_checkpoint
            WHERE run_key=? ORDER BY sequence DESC LIMIT 1
        )
        SELECT o.sha256,o.payload FROM latest c
        LEFT JOIN pass1_v3_original o ON o.run_key=c.run_key
         AND o.relative_path='run-manifest.json'
         AND o.sha256=json_extract(c.evidence_json,'$."run-manifest.json"')
    """, key)
    if not rows:
        return {}
    row = rows[0]
    if row["payload"] is None or sha256(row["payload"]).hexdigest() != row["sha256"]:
        raise ValueError("Stored Pass 1 manifest hash differs")
    return json.loads(row["payload"])


@read_snapshot
def list_project(db, asset_root, project_id=None):
    """List persisted work, separating selections and live availability from evidence."""
    projects = _rows(db, """
        SELECT project_id,name,status,format_version,active_source_revision_id
        FROM project WHERE ? IS NULL OR project_id=?
    """, project_id, project_id)
    if len(projects) != 1:
        raise ValueError("Select one registered project")
    project = projects[0]
    key = project["project_id"]
    project["source_policy"] = source_verification_policy(db, key)
    tables = {row[0] for row in db.execute("SELECT name FROM sqlite_schema WHERE type='table'")}
    sources = _rows(db, """
        SELECT * FROM source_media_revision WHERE project_id=? ORDER BY revision_number
    """, key)
    for source in sources:
        sid = source["source_revision_id"]
        source["selection"] = "active" if sid == project["active_source_revision_id"] else "historical"
        source["locations"] = _rows(db, """
            SELECT * FROM source_media_location WHERE source_revision_id=?
            ORDER BY is_current DESC,created_at,location_id
        """, sid)
        for location in source["locations"]:
            location["availability"] = _present(location["path"])
            if location["is_current"] and location["availability"] == "present (identity unchecked)":
                try:
                    changed, acceptance = source_snapshot_state(
                        db, location["location_id"], Path(location["path"]).stat(),
                    )
                except OSError:
                    location["availability"] = "inaccessible"
                else:
                    location["snapshot_changed"] = changed
                    if acceptance and not changed:
                        location["source_acceptance"] = {
                            "id": acceptance["acceptance_id"], "at": acceptance["accepted_at"],
                            "full_digest_recorded": bool(acceptance["full_sha256"]),
                        }
        source["streams"] = _rows(db, """
            SELECT * FROM video_stream WHERE source_revision_id=? ORDER BY stream_index
        """, sid)

    scenes = {}
    names = scene_display_names(db, key)
    if "dsa_original_evidence" in tables:
        preparations = {row["scene_id"]: row["operation_id"] for row in _rows(db, """
            SELECT operation_id,json_extract(state_json,'$.scene_id') AS scene_id
            FROM project_operation WHERE project_id=? AND operation_type='dsa_native.prepare'
            AND status='completed'
        """, key)}
        for row in _rows(db, """
            SELECT scope.review_scope_id AS scene_id,v.source_revision_id,v.stream_id,
                   t.target_revision_id,d.name AS target,t.prompt
            FROM dsa_original_evidence e JOIN review_scope scope ON scope.review_scope_id=e.owner_id
            JOIN dsa_target_revision t USING(target_revision_id) JOIN dsa_target d USING(target_id)
            JOIN video_stream v ON v.stream_id=json_extract(CAST(e.payload AS TEXT),'$.stream_id')
            WHERE e.kind='archive' AND e.name='archive-manifest.json'
                  AND json_extract(CAST(e.payload AS TEXT),'$.native_version')=1
                  AND d.project_id=? ORDER BY e.sequence
        """, key):
            archive = json.loads(latest_original(db, row["scene_id"], "archive"))
            preparation_id = preparations.get(row["scene_id"])
            display_name = names.get(preparation_id) or names.get(row["scene_id"])
            raw_definition = original(db, preparation_id, "scene", "preparation-definition") if preparation_id else None
            definition = json.loads(raw_definition) if raw_definition else None
            revision_settings = ({field: definition[field] for field in ("fps", "decoder", "occurrence_decoder")}
                                 if definition else None)
            scenes[row["scene_id"]] = dict(row, scene=archive["scene"], sampling=archive["sampling"],
                                           revision_settings=revision_settings,
                                           preparation_id=preparation_id, display_name=display_name,
                                           decode_id=archive["decode_id"], mode="native", runs=[],
                                           occurrence_decoder=archive.get(
                                               "occurrence_decoder", archive["sampling"]["decoder"],
                                           ))
    runs = _rows(db, """
        SELECT r.model_run_id,r.source_revision_id,r.model_name,r.status,
               r.configuration_json,r.target_revision_id,r.dsa_request_id,
               t.prompt,t.exclusions_json,target.name AS target_name
        FROM model_run r JOIN dsa_target_revision t USING(target_revision_id)
        JOIN dsa_target target USING(target_id)
        WHERE r.project_id=? AND r.workflow_type='dsa'
        ORDER BY r.created_at,r.model_run_id
    """, key)
    for run in runs:
        config = json.loads(run.pop("configuration_json"))
        scene_id = config.get("review_scope_id") or run["dsa_request_id"]
        archive = latest_original(db, scene_id, "archive") if "dsa_original_evidence" in tables else None
        archive = json.loads(archive) if archive else {}
        scene = scenes.setdefault(scene_id, {
            "scene_id": scene_id, "source_revision_id": run["source_revision_id"],
            "stream_id": config.get("stream_id"), "target_revision_id": run["target_revision_id"],
            "target": run["target_name"], "prompt": run["prompt"], "display_name": names.get(scene_id),
            "scene": archive.get("scene"), "sampling": archive.get("sampling"), "runs": [],
        })
        run["legacy_run_id"] = config.get("legacy_run_id")
        if config.get("native_version") == 1:
            run["status"], run["progress"] = worker_status(db, run["model_run_id"], run["status"])
            run["review"] = "database review" if run["status"] == "completed" else "analysis incomplete"
        else:
            run["review"] = "select legacy run directory" if run["legacy_run_id"] else "legacy run unknown"
        run["coverage"] = dict(db.execute("""
            SELECT status,count(*) FROM run_frame_coverage WHERE model_run_id=? GROUP BY status
        """, (run["model_run_id"],)))
        if config.get("native_version") == 1 and not run["coverage"]:
            run["coverage"] = {"pending": sum(len(batch["frame_ids"]) for batch in config["batches"])}
        run["attempts"] = dict(db.execute("""
            SELECT status,count(*) FROM model_invocation WHERE model_run_id=? GROUP BY status
        """, (run["model_run_id"],)))
        scene["runs"].append(run)

    scans = []
    if {"pass1_v3_run", "pass1_v3_checkpoint", "pass1_v3_original"} <= tables:
        scans = _rows(db, """
            SELECT p.*,s.source_revision_id FROM pass1_v3_run p JOIN video_stream s USING(stream_id)
            JOIN source_media_revision r USING(source_revision_id)
            WHERE r.project_id=? ORDER BY p.run_key
        """, key)
        for scan in scans:
            manifest = _pass1_manifest(db, scan["run_key"])
            scan["plan"] = json.loads(scan.pop("plan_json"))
            scan["status"] = manifest.get("status", "checkpoint unavailable")
            scan["windows"] = manifest.get("windows", [])
            scan["review"] = "select legacy run directory"
    native_scans = native_pass1_scans(db, key)
    pass1_windows = _rows(db, """
        SELECT s.pass1_scan_id,s.source_revision_id,s.status,r.model_run_id,r.model_name,
            json_extract(r.configuration_json,'$.legacy_run_key') AS run_key,
            json_extract(r.configuration_json,'$.window_index') AS window_index,
            (SELECT count(*) FROM run_frame_coverage c
                WHERE c.model_run_id=r.model_run_id AND c.status='completed') AS assessed_frames,
            (SELECT count(*) FROM model_invocation i
                WHERE i.model_run_id=r.model_run_id) AS projected_attempts
        FROM pass1_scan s LEFT JOIN model_run r USING(pass1_scan_id)
        WHERE s.project_id=? ORDER BY window_index,s.pass1_scan_id
    """, key)
    findings = {}
    for item in _rows(db, """
        SELECT i.model_run_id,a.assessment_id,f.frame_id,f.acquisition_id,c.name AS category,
               sub.name AS subcategory,a.description
        FROM model_assessment a JOIN invocation_frame f USING(invocation_frame_id)
        JOIN model_invocation i USING(invocation_id) JOIN model_run r USING(model_run_id)
        LEFT JOIN taxonomy_category c USING(category_id)
        LEFT JOIN taxonomy_subcategory sub USING(subcategory_id)
        WHERE r.project_id=? AND a.assessment_type='pass1'
        ORDER BY i.model_run_id,f.frame_id,a.assessment_id
    """, key):
        findings.setdefault(item.pop("model_run_id"), []).append(item)
    scan_map = {scan["run_key"]: scan for scan in scans}
    scan_map.update({scan["scan_id"]: scan for scan in native_scans})
    ungrouped = []
    for window in pass1_windows:
        window["findings"] = findings.get(window["model_run_id"], [])
        window["assessed_clear_frames"] = window["assessed_frames"] - len({
            item["frame_id"] for item in window["findings"]
        })
        scan = scan_map.get(window["run_key"])
        (scan.setdefault("projected_windows", []) if scan else ungrouped).append(window)

    for scan in native_scans:
        projected = scan.get("projected_windows", [])
        scan["completed_windows"] = len(projected)
        scan["assessed_frames"] = sum(window["assessed_frames"] for window in projected)
        scan["unassessed_frames"] = scan["planned_frames"] - scan["assessed_frames"]

    handoffs = _rows(db, "SELECT * FROM handoff WHERE project_id=? ORDER BY created_at,handoff_id", key)
    revisions = _rows(db, """
        SELECT b.*,h.source_revision_id FROM block_builder_revision b JOIN handoff h USING(handoff_id)
        WHERE h.project_id=? ORDER BY h.created_at,b.revision_number,b.block_builder_revision_id
    """, key)
    if "dsa_editorial_revision" in tables:
        pins = {row["block_builder_revision_id"]: row for row in _rows(db, """
            SELECT block_builder_revision_id,review_scope_id,legacy_revision,snapshot_json
            FROM dsa_editorial_revision
        """)}
        newest = {}
        for row in pins.values():
            scope = row["review_scope_id"]
            newest[scope] = max(newest.get(scope, 0), row["legacy_revision"])
        heads = {}
        for row in _rows(db, """
            SELECT review_scope_id,frame_id,human_assessment_id FROM human_assessment h
            WHERE NOT EXISTS (SELECT 1 FROM human_assessment child
                              WHERE child.supersedes_assessment_id=h.human_assessment_id)
        """):
            heads[row["review_scope_id"], row["frame_id"]] = row["human_assessment_id"]
        for revision in revisions:
            pin = pins.get(revision["block_builder_revision_id"])
            if pin:
                snapshot = json.loads(pin["snapshot_json"])["handoff"]
                revision.update({"review_scope_id": pin["review_scope_id"],
                                 "legacy_revision": pin["legacy_revision"],
                                 "model_run_id": snapshot["model_run_id"],
                                 "review_event_ids": [frame["review_event_id"] for frame in snapshot["frames"]
                                                      if frame.get("review_event_id")],
                                 "review_is_current": all(heads.get((pin["review_scope_id"], frame["frame_id"]))
                                                          == frame.get("review_event_id")
                                                          for frame in snapshot["frames"]),
                                 "selection": "latest saved" if
                                 newest[pin["review_scope_id"]] == pin["legacy_revision"]
                                 else "historical"})
    if "dsa_original_evidence" in tables:
        pass1_revisions = {
            row["owner_id"]: json.loads(row["payload"])
            for row in _rows(db, """
                SELECT owner_id,payload FROM dsa_original_evidence
                JOIN block_builder_revision b ON b.block_builder_revision_id=owner_id
                JOIN handoff h USING(handoff_id)
                WHERE kind='run' AND name='pass1-editorial' AND h.project_id=?
            """, key)
        }
        for revision in revisions:
            if snapshot := pass1_revisions.get(revision["block_builder_revision_id"]):
                revision.update(
                    pass1_window=snapshot["handoff"]["model_run_id"],
                    workflow="pass1", scan_id=snapshot["handoff"]["scan_id"],
                    cut_blocks=len(snapshot["block"]["blocks"]),
                )
    results = _rows(db, """
        SELECT r.pass2_run_id,r.source_revision_id,r.handoff_id,r.block_builder_revision_id,r.status
        FROM pass2_run r WHERE r.project_id=? ORDER BY r.created_at,r.pass2_run_id
    """, key)
    qualified = []
    if "pass2_editorial_result" in tables:
        qualified = _rows(db, """
            SELECT e.result_id,e.block_builder_revision_id,h.source_revision_id,
                   COALESCE((SELECT completed_at FROM project_operation WHERE operation_id=
                     json_extract(e.result_json,'$.workflow.manifest.run_id')),h.created_at) AS created,
                   json_extract(e.result_json,'$.schema_version') AS schema_version,
                   json_extract(e.result_json,'$.intervals') AS intervals,
                   json_extract(e.result_json,'$.time_base') AS time_base
            FROM pass2_editorial_result e JOIN block_builder_revision b USING(block_builder_revision_id)
            JOIN handoff h USING(handoff_id) WHERE h.project_id=? ORDER BY e.result_id
        """, key)
        for result in qualified:
            intervals = json.loads(result["intervals"])
            for interval in intervals:
                # The JSON export retains integers; the browser should display 64-bit ticks exactly.
                for field in ("start_pts", "end_pts"):
                    interval[field] = str(interval[field])
            result.update(intervals=intervals, time_base=json.loads(result["time_base"]))
    source_paths = {item["source_revision_id"]: location["path"] for item in sources
                    for location in item["locations"] if location["is_current"]}
    scene_titles = {
        scene_id: scene.get("display_name") or (scene.get("scene") or {}).get("title")
        for scene_id, scene in scenes.items()
    }
    revision_scopes = {item["block_builder_revision_id"]: item.get("review_scope_id") for item in revisions}
    for result in qualified:
        title = scene_titles.get(revision_scopes[result["block_builder_revision_id"]]) or "Pass 1"
        result["destinations"] = export_destinations(source_paths.get(result["source_revision_id"]),
                                                     asset_root, title)
    exports = []
    if "dashboard_export" in tables:
        exports = _rows(db, "SELECT * FROM dashboard_export ORDER BY created_at DESC")
        for item in exports:
            if item.pop("asset_relative"):
                item["path"] = str(Path(asset_root) / item["path"])
            item["availability"] = _present(item["path"])
    for table, kind in (("movie_product", "Movie EDL"), ("ass_product", "Movie ASS")):
        if table in tables:
            for item in _rows(db, f"SELECT * FROM {table} ORDER BY rowid DESC"):
                if item.pop("relative"):
                    item["path"] = str(Path(asset_root) / item["path"])
                item.update(kind=f"{kind} · revision {item['revision']}",
                            availability=_present(item["path"]))
                exports.append(item)
    states = _artifact_states(db, key, asset_root, False, None)
    artifacts = _rows(db, """
        SELECT a.*,f.acquisition_id FROM artifact a LEFT JOIN frame_acquisition f USING(artifact_id)
        WHERE a.project_id=? ORDER BY a.role,a.artifact_id
    """, key)
    for artifact in artifacts:
        artifact["observed_status"], artifact["availability_reason"] = states[artifact["artifact_id"]]
    recipes = []
    if db.execute("""
        SELECT 1 FROM reconstruction_recipe r JOIN artifact a ON a.artifact_id=r.output_artifact_id
        WHERE a.project_id=? LIMIT 1
    """, (key,)).fetchone():
        plan = plan_reconstruction(db, key, asset_root=asset_root, handlers=TRUSTED_HANDLER_SPECS)
        recipes = [asdict(item) for item in plan.items]
    indexes = []
    if "pass2_decode_evidence" in tables:
        indexes = _rows(db, """
            SELECT d.decode_id,s.source_revision_id,s.stream_index,
                   json_extract(d.evidence_json,'$.decoder') AS decoder,
                   json_extract(d.evidence_json,'$.census.status') AS status,
                   json_extract(d.evidence_json,'$.pyav_version') AS pyav_version,
                   json_array_length(d.evidence_json,'$.pts') AS occurrences,
                   json_extract(d.evidence_json,'$.source_full_sha256') IS r.full_sha256
                   AND json_extract(d.evidence_json,'$.source_sampled_sha256')=r.sampled_fingerprint
                   AND r.verification_status='verified' AS registered_source_matches
            FROM pass2_decode_evidence d JOIN video_stream s USING(stream_id)
            JOIN source_media_revision r USING(source_revision_id)
            WHERE r.project_id=? ORDER BY s.stream_index,d.rowid
        """, key)
    operations = _rows(db, """
        SELECT operation_id,operation_type,status,attempt_number FROM project_operation
        WHERE project_id=? ORDER BY created_at,operation_id
    """, key)
    for operation in operations:
        if operation["operation_type"].startswith(("dsa_native.", "pass1_native.")):
            stored = operation["status"]
            operation["status"], _ = worker_status(db, operation["operation_id"], stored)
            if stored != operation["status"]:
                operation["checkpoint_status"] = stored
    return {
        "project": project, "asset_root": str(asset_root),
        "asset_root_availability": _asset_root_availability(asset_root), "sources": sources,
        "native_pass2": native_pass2_runs(db, key),
        "native_pass1": native_scans, "occurrence_indexes": indexes,
        "directed_scenes": list(scenes.values()),
        "scene_preparations": pending_native_scenes(db, key), "pass1_scans": scans,
        "ungrouped_pass1_windows": ungrouped, "handoffs": handoffs,
        "block_builder_revisions": revisions, "pass2_runs": results, "pass2_results": qualified,
        "artifacts": artifacts, "exports": exports, "reconstruction": recipes,
        "operations": operations,
    }


@read_snapshot
def native_activity(db):
    """Poll small native checkpoints without walking artifacts or rebuilding the catalog."""
    project_id = db.execute("SELECT project_id FROM project").fetchone()[0]
    runs = _rows(db, """
        SELECT r.model_run_id,r.status,r.model_name,s.member_count AS total,
               COUNT(c.frame_id) AS assessed
        FROM model_run r JOIN frame_set s ON s.frame_set_id=r.input_frame_set_id
        LEFT JOIN run_frame_coverage c ON c.model_run_id=r.model_run_id AND c.status='completed'
        WHERE r.project_id=? AND r.workflow_type='dsa'
        AND json_extract(r.configuration_json,'$.native_version')=1 GROUP BY r.model_run_id
    """, project_id)
    for row in runs:
        row["status"], row["progress"] = worker_status(db, row["model_run_id"], row["status"])
        row["coverage"] = {"completed": row.pop("assessed")}
        row["coverage"]["pending"] = row.pop("total") - row["coverage"]["completed"]
    scans = _rows(db, """
        SELECT operation_id AS scan_id,status FROM project_operation
        WHERE project_id=? AND operation_type='pass1_native.scan'
    """, project_id)
    for scan in scans:
        scan["status"], scan["progress"] = worker_status(db, scan["scan_id"], scan["status"])
        windows, assessed = db.execute("""
            SELECT COUNT(DISTINCT r.model_run_id),COUNT(c.frame_id)
            FROM model_run r JOIN run_frame_coverage c USING(model_run_id)
            WHERE r.workflow_type='pass1' AND json_extract(r.configuration_json,'$.legacy_run_key')=?
            AND c.status='completed'
        """, (scan["scan_id"],)).fetchone()
        scan.update(completed_windows=windows, assessed_frames=assessed)
    return runs + scans + native_pass2_runs(db, project_id) + pending_native_scenes(db, project_id)


@read_snapshot
def open_block_revision(db, revision_id):
    """Read a historical Block Builder revision and its sealed scope, when available."""
    from .dsa_editorial import reopen_dsa_editorial
    from .editorial import validate_collection_pin

    revisions = _rows(db, """
        SELECT b.*,h.project_id,h.source_revision_id,h.range_revision_id
        FROM block_builder_revision b JOIN handoff h USING(handoff_id)
        WHERE block_builder_revision_id=?
    """, revision_id)
    if not revisions:
        raise ValueError("Unknown Block Builder revision")
    [revision] = revisions
    if revision["status"] == "finalized":
        validate_collection_pin(db, "block_builder_revision", revision_id, revision["project_id"])
    revision["frames"] = _rows(db, """
        SELECT f.ordinal,f.frame_id,f.acquisition_id,CAST(c.pts AS TEXT) AS pts,
               s.time_base_num,s.time_base_den,d.decision
        FROM handoff_frame f JOIN canonical_frame c USING(frame_id) JOIN video_stream s USING(stream_id)
        LEFT JOIN block_builder_decision d ON d.frame_id=f.frame_id AND d.block_builder_revision_id=?
        WHERE f.handoff_id=? ORDER BY f.ordinal
    """, revision_id, revision["handoff_id"])
    if (
        db.execute("SELECT 1 FROM sqlite_schema WHERE name='dsa_editorial_revision'").fetchone()
        and db.execute("SELECT 1 FROM dsa_editorial_revision WHERE block_builder_revision_id=?",
                       (revision_id,)).fetchone()
    ):
        revision["sealed_editorial"] = reopen_dsa_editorial(db, revision_id)
    elif db.execute("SELECT 1 FROM sqlite_schema WHERE name='dsa_original_evidence'").fetchone():
        raw = original(db, revision_id, "run", "pass1-editorial")
        if raw is not None:
            revision["sealed_editorial"] = json.loads(raw)
    return revision
