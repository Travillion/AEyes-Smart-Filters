"""Local project dashboard and explicit bridges to the existing review servers."""

import json
import secrets
import sqlite3
import threading
import webbrowser
from contextlib import closing
from dataclasses import replace
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import files
from pathlib import Path
from subprocess import SubprocessError
from tempfile import TemporaryDirectory
from time import monotonic
from urllib.parse import parse_qs, urlsplit
from uuid import UUID

from aeyes.analysis.directed_review import load_directed_review_session_from_archive
from aeyes.analysis.directed_review_server import create_directed_review_server
from aeyes.analysis.ollama import DEFAULT_OLLAMA_URL, LocalOllamaError
from aeyes.analysis.pass2_orchestrator import Pass2RunConfig
from aeyes.analysis.pass2_vision import BoundaryVisionConfig
from aeyes.analysis.review import load_review_session
from aeyes.analysis.review_server import create_review_server
from aeyes.analysis.selection_planner import SelectionRate
from aeyes.analysis.window_budget import Pass1ImageBudget
from aeyes.video.sampler import MediaSamplingError

from .ass_composition import ass_action
from .backup import copy_project_database, suggested_backup_path
from .dashboard_trash import dashboard_activity, dashboard_catalog, set_trashed
from .database import connect_database
from .dsa_native import (
    create_native_run,
    create_native_scene,
    define_native_scene,
    execute_native_run,
    prepare_native_scene,
    rename_scene,
    revise_native_scene,
)
from .dsa_native_pass2 import create_native_pass2, execute_native_pass2
from .dsa_native_review import open_native_review
from .dsa_parity import compare_dsa_run
from .frame_recovery import ReviewSourceVerifier, regenerate_frame_image
from .movie_composition import movie_action
from .native_exports import (
    export_file_snapshot,
    export_target,
    imported_edl_path,
    publish_export,
    record_export,
)
from .native_worker import native_operation_lock, request_cancellation, worker_status
from .navigation import native_activity, open_block_revision
from .occurrence_index import build_occurrence_index, occurrence_index_choices
from .operations import OperationConflictError
from .output_storage import delete_project_outputs, review_output_cleanup
from .pass1_handoff import pass1_plan_version, plan_pass1_handoff, save_native_pass1_revision
from .pass1_native import create_native_pass1_scan
from .pass1_native_execution import execute_native_pass1_scan
from .pass1_native_review import NativePass1Review
from .pass1_v3 import compare_pass1_v3
from .pass2_editorial import export_pass2_editorial_result
from .pass2_outputs import reconstruct_pass2_edl, reconstruct_pass2_preview
from .pass2_workflow import open_pass2_readonly
from .path_browser import browse_paths
from .paths import asset_root_for_project, managed_asset_root, relink_asset_root
from .progress import NativeOperationCancelled, listener
from .reconstruction import _query_one
from .reconstruction_dispatch import build_reconstruction_output
from .snapshot_progress import snapshot_progress_script, snapshot_response
from .snapshots import snapshot_image, stop_snapshot_update, update_snapshots
from .source import (
    SourceIdentityMismatchError,
    SourceSnapshotMismatchError,
    accept_source_changes,
    inspect_source_changes,
    relocate_source_location,
    set_source_verification_policy,
    source_snapshot_state,
    verify_source_in_full,
)
from .staging_files import pinned_root
from .storage import delete_project_snapshots, open_assets_folder, project_storage
from .trash_purge import purge_trash_item
from .verification import verify_database


def occurrence_operation(request_id):
    if not isinstance(request_id, str):
        raise TypeError("Invalid occurrence indexing request ID")
    return f"index-movie:{UUID(request_id)}"


def check_review_target(db, workflow, identity, directory):
    """Validate an explicitly selected legacy directory against the requested database ID."""
    run = Path(directory).expanduser().resolve(strict=True)
    if workflow == "pass1":
        if not db.execute("SELECT 1 FROM pass1_v3_run WHERE run_key=?", (identity,)).fetchone():
            raise ValueError("Unknown Pass 1 run")
        report = compare_pass1_v3(db, run)
        if report["run_key"] != identity or report["status"] != "matched":
            raise ValueError("Selected directory does not match this Pass 1 checkpoint")
        return load_review_session(run)
    if workflow != "dsa":
        raise ValueError("Unknown review workflow")
    selected = _query_one(db, """
        SELECT status,configuration_json FROM model_run WHERE model_run_id=? AND workflow_type='dsa'
    """, (identity,))
    if selected is None or selected["status"] != "completed":
        raise ValueError("Select a completed directed analysis run")
    config = json.loads(selected["configuration_json"])
    if not config.get("stream_id") or not config.get("decode_id"):
        raise ValueError("This run has no qualified legacy locator or decode pin")
    archive = run.parent.parent
    compare_dsa_run(db, archive, run, model_run_id=identity, stream_id=config["stream_id"],
                    decode_id=config["decode_id"])
    return load_directed_review_session_from_archive(archive, run)


def create_project_server(database, *, asset_root=None):
    database = Path(database).expanduser().resolve(strict=True)
    asset_override = Path(asset_root).expanduser().absolute() if asset_root else None

    def project_assets(db):
        return asset_override or managed_asset_root(db) or asset_root_for_project(database)
    token = secrets.token_urlsafe(32)
    page = files("aeyes.project").joinpath("dashboard.html").read_text(encoding="utf-8").replace(
        "__SNAPSHOT_PROGRESS__", snapshot_progress_script(),
    ).encode("utf-8")
    reviews = {}
    active = {}
    lock = threading.Lock()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            # The initial URL includes a local access token.
            pass

        def send_payload(self, status, payload, media_type, **headers):
            self.send_response(status)
            self.send_header("Content-Type", media_type)
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy",
                             "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
                             "connect-src 'self'; img-src 'self' blob:; base-uri 'none'; frame-ancestors 'none'")
            for name, value in headers.items():
                self.send_header(name.replace("_", "-"), value)
            self.end_headers()
            self.wfile.write(payload)

        def send_json(self, payload, status=200):
            self.send_payload(status, json.dumps(payload).encode(), "application/json")

        @staticmethod
        def finding_snapshot_scope(db, acquisition):
            if not db.execute("""
                SELECT 1 FROM invocation_frame f JOIN model_assessment a USING(invocation_frame_id)
                WHERE f.acquisition_id=? AND a.assessment_type='pass1'
            """, (acquisition,)).fetchone():
                raise ValueError("Select a saved Pass 1 finding")
            return "dashboard-findings"

        def authorized(self, supplied):
            return (self.headers.get("Host") == f"127.0.0.1:{self.server.server_port}"
                    and secrets.compare_digest(supplied.encode(), token.encode()))

        def do_GET(self):
            url = urlsplit(self.path)
            args = parse_qs(url.query)
            if not self.authorized(self.headers.get("X-AEyes-Token", args.get("token", [""])[0])):
                self.send_json({"error": "Project access token required"}, 403)
                return
            try:
                if url.path == "/":
                    self.send_payload(200, page, "text/html; charset=utf-8")
                    return
                if url.path == "/api/backup-destination":
                    self.send_json({"path": str(suggested_backup_path(database))})
                    return
                if url.path == "/api/path-browser":
                    self.send_json(browse_paths(database, args.get("path", [None])[0],
                                                directories_only=args.get("directories") == ["1"]))
                    return
                if url.path == "/api/preparation":
                    with lock:
                        state = active.get(args["id"][0], {}).copy()
                    if "phase_started" in state:
                        state["elapsed_seconds"] = monotonic() - state.pop("phase_started")
                    self.send_json(state)
                    return
                with closing(open_pass2_readonly(database)) as db:
                    if url.path == "/api/project":
                        self.send_json(dashboard_catalog(
                            db, project_assets(db), hide_frame_artifacts=args.get("view") == ["dashboard"],
                        ))
                    elif url.path == "/api/occurrence-index":
                        self.send_json(occurrence_index_choices(db, args["revision"][0]))
                    elif url.path == "/api/occurrence-index/status":
                        state, progress = worker_status(db, occurrence_operation(args["request_id"][0]), "pending")
                        self.send_json({"status": state, "progress": progress})
                    elif url.path == "/api/project-storage":
                        self.send_json(project_storage(db))
                    elif url.path == "/api/project-storage/review-outputs":
                        self.send_json(review_output_cleanup(db, args["group"][0]))
                    elif url.path == "/api/frame-snapshot":
                        acquisition = args["id"][0]
                        scope = self.finding_snapshot_scope(db, acquisition)
                        image = snapshot_image(db, scope, acquisition)
                        if image is None:
                            self.send_json({"error": "Snapshot missing. Use Regenerate frames."}, 404)
                        else:
                            self.send_payload(200, image.payload, "image/jpeg",
                                              X_AEyes_Original_Match=str(image.matches_original).lower())
                    elif url.path == "/api/activity":
                        self.send_json(dashboard_activity(db) if args.get("include_trash") == ["1"]
                                       else native_activity(db))
                    elif url.path == "/api/analysis-progress":
                        identity = args["id"][0]
                        if args.get("kind") == ["pass1"]:
                            row = _query_one(db, """
                                SELECT count(*) AS assessed
                                FROM model_run r JOIN run_frame_coverage c USING(model_run_id)
                                WHERE r.workflow_type='pass1' AND c.status='completed'
                                AND json_extract(r.configuration_json,'$.legacy_run_key')=?
                            """, (identity,))
                        else:
                            row = _query_one(db, """
                                SELECT count(*) AS assessed FROM run_frame_coverage
                                WHERE model_run_id=? AND status='completed'
                            """, (identity,))
                        self.send_json(dict(row))
                    elif url.path == "/api/verify":
                        self.send_json(verify_database(db, asset_root=project_assets(db)).to_dict())
                    elif url.path == "/api/editorial":
                        self.send_json(open_block_revision(db, args["id"][0]))
                    elif url.path == "/api/reconstruction":
                        result = build_reconstruction_output(
                            db, args["project"][0], args["recipe"][0], args["artifact"][0],
                            asset_root=project_assets(db),
                        )
                        self.send_payload(200, result.payload, result.media_type,
                                          Content_Disposition='attachment; filename="rebuilt-intervals.json"')
                    elif url.path in {"/api/exact", "/api/edl"}:
                        identity = args["id"][0]
                        if url.path == "/api/exact":
                            data = export_pass2_editorial_result(db, identity)
                            name, kind = "cut-intervals.json", "application/json"
                        else:
                            data = reconstruct_pass2_edl(db, identity).encode()
                            name, kind = "cuts.edl", "text/plain"
                        self.send_payload(200, data, kind,
                                          Content_Disposition=f'attachment; filename="{name}"')
                    else:
                        self.send_json({"error": "Unknown project route"}, 404)
            except OperationConflictError as exc:
                self.send_json({"error": str(exc)}, 409)
            except (ValueError, OSError, sqlite3.Error, TypeError, KeyError, MediaSamplingError,
                    LocalOllamaError, SubprocessError) as exc:
                self.send_json({"error": str(exc)}, 400)

        def do_POST(self):
            if not self.authorized(self.headers.get("X-AEyes-Token", "")):
                self.send_json({"error": "Project access token required"}, 403)
                return
            progress_id = None
            context = None
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= 16384 or self.headers.get_content_type() != "application/json":
                    raise ValueError("Expected a local project action as JSON")
                body = json.loads(self.rfile.read(length))
                if not isinstance(body, dict):
                    raise TypeError("Expected a project action object")
                path = urlsplit(self.path).path
                requested_progress = body.get("progress_id")
                if requested_progress is not None:
                    if (not isinstance(requested_progress, str) or len(requested_progress) != 36):
                        raise ValueError("Invalid preparation progress ID")
                    with lock:
                        if requested_progress in active:
                            raise ValueError("Preparation is already running for this request")
                        progress_id = requested_progress
                        active[progress_id] = {}

                    def report(event):
                        with lock:
                            state = active[progress_id]
                            if "remaining_windows" in event:
                                state["remaining_windows"] = event["remaining_windows"]
                            else:
                                if event["state"] == "started":
                                    remaining = state.get("remaining_windows")
                                    state.clear()
                                    if remaining is not None:
                                        state["remaining_windows"] = remaining
                                    state["phase_started"] = monotonic()
                                state.update(event)
                                if event["state"] in {"completed", "failed"}:
                                    state.pop("phase_started", None)

                    context = listener.set(report)
                if path == "/api/occurrence-index":
                    with closing(connect_database(database)) as db:
                        result = build_occurrence_index(
                            db, body["revision"], body["stream_index"], body["decoder"],
                            operation_id=occurrence_operation(body["request_id"]),
                        )
                    self.send_json(result)
                    return
                if path == "/api/occurrence-index/cancel":
                    with closing(open_pass2_readonly(database)) as db:
                        request_cancellation(db, occurrence_operation(body["request_id"]))
                    self.send_json({"status": "cancellation requested"}, 202)
                    return
                if path == "/api/frame-snapshot":
                    action = body["action"]
                    if action == "delete" and body.get("confirmed") is not True:
                        raise ValueError("Confirm deletion of this finding snapshot")
                    with closing(connect_database(database)) as db:
                        scope = self.finding_snapshot_scope(db, body["id"])
                        if action == "stop":
                            self.send_json(stop_snapshot_update(db, scope, body.get("request_id")))
                            return
                        result = snapshot_response(self, action, lambda progress: update_snapshots(
                            db, scope, [body["id"]], action, decoder=body.get("decoder", "d3d11va"),
                            progress=progress, request_id=body.get("request_id"),
                        ))
                    if result is not None:
                        self.send_json(result)
                    return
                if path == "/api/cancel":
                    with closing(open_pass2_readonly(database)) as db:
                        request_cancellation(db, body["id"])
                    self.send_json({"status": "cancellation requested"}, 202)
                    return
                if path == "/api/relink-assets":
                    with closing(connect_database(database)) as db:
                        root = relink_asset_root(db, body["path"])
                    self.send_json({"path": str(root)})
                    return
                if path == "/api/project-storage/delete-snapshots":
                    with closing(connect_database(database)) as db:
                        result = delete_project_snapshots(db, body["asset_root"], confirmed=body.get("confirmed"))
                    self.send_json(result)
                    return
                if path == "/api/project-storage/delete-outputs":
                    with closing(connect_database(database)) as db:
                        result = delete_project_outputs(
                            db, body["group"], body["review_key"], confirmed=body.get("confirmed"),
                            include_older=body.get("include_older", False),
                        )
                    self.send_json(result)
                    return
                if path == "/api/project-storage/open-assets":
                    with closing(open_pass2_readonly(database)) as db:
                        open_assets_folder(db)
                    self.send_json({"opened": True})
                    return
                if path == "/api/backup":
                    result = copy_project_database(database, body["path"], expected_project_id=body["project_id"])
                    self.send_json(result, 201)
                    return
                if path == "/api/trash":
                    with closing(connect_database(database)) as db:
                        set_trashed(db, project_assets(db), body["project_id"], body["kind"],
                                    body["item_id"], trashed=body["trashed"])
                    self.send_json({"trashed": body["trashed"]})
                    return
                if path == "/api/trash/delete":
                    with closing(connect_database(database)) as db:
                        purge_trash_item(
                            db, body["project_id"], body["kind"], body["item_id"],
                            confirmed=body.get("confirmed"), review_count=body.get("review_count", 0),
                            export_count=body.get("export_count", 0),
                        )
                    self.send_json({"deleted": True})
                    return
                if path == "/api/source-policy":
                    with closing(connect_database(database)) as db:
                        set_source_verification_policy(db, body["project_id"], body["policy"])
                    self.send_json({"policy": body["policy"]})
                    return
                if path == "/api/source-changes":
                    with closing(open_pass2_readonly(database)) as db:
                        result = inspect_source_changes(db, body["id"], candidate=body.get("path"))
                    self.send_json(result)
                    return
                if path == "/api/accept-source-changes":
                    with closing(connect_database(database)) as db:
                        result = accept_source_changes(
                            db, body["id"], body["inspection"], confirmed=body.get("confirmed"),
                            candidate=body.get("path"),
                        )
                    self.send_json(result)
                    return
                if path == "/api/verify-source":
                    with closing(connect_database(database)) as db:
                        result, compared = verify_source_in_full(db, body["id"])
                        location_id, path = db.execute("""
                            SELECT location_id,path FROM source_media_location
                            WHERE source_revision_id=? AND is_current=1
                        """, (body["id"],)).fetchone()
                        _, acceptance = source_snapshot_state(db, location_id, Path(path).stat())
                    self.send_json({"sha256": result.full_sha256, "verification": "full-sha256",
                                    "user_asserted_compatibility": bool(acceptance),
                                    "matched_prior_full_digest": compared})
                    return
                if path in {"/api/movie-edl", "/api/movie-ass"}:
                    with closing(connect_database(database)) as db:
                        compose = ass_action if path == "/api/movie-ass" else movie_action
                        result = compose(db, project_assets(db), body)
                    self.send_json(result)
                    return
                if path == "/api/export":
                    self.export_file(body)
                    return
                if path == "/api/relocate":
                    with closing(connect_database(database)) as db:
                        try:
                            result = relocate_source_location(db, body["path"], source_revision_id=body["id"])
                        except SourceIdentityMismatchError as exc:
                            self.send_json({"error": str(exc), "review_source_changes": True}, 409)
                            return
                    self.send_json({"source_revision_id": result.source_revision_id, "path": str(result.path)})
                    return
                if path == "/api/pass2-native/run":
                    settings = Pass2RunConfig(
                        decoder="software",
                        vision=BoundaryVisionConfig(
                            base_url=body.get("ollama_url", DEFAULT_OLLAMA_URL), model=body["model"],
                        ),
                    )
                    with (closing(connect_database(database)) as db,
                          ReviewSourceVerifier() as verifier):
                        run_id = create_native_pass2(
                            db, database, body["project_id"], body["revision_id"], settings,
                            vision_target=body.get("vision_target"), review_source=verifier,
                        )
                        state = execute_native_pass2(
                            db, database, body["project_id"], run_id, review_source=verifier,
                        )
                    self.send_json(state, 201)
                    return
                if path == "/api/pass2-native/resume":
                    with (closing(connect_database(database)) as db,
                          ReviewSourceVerifier() as verifier):
                        state = execute_native_pass2(
                            db, database, body["project_id"], body["run_id"], review_source=verifier,
                        )
                    self.send_json(state)
                    return
                if path == "/api/pass1-native/scan":
                    try:
                        frames, seconds = map(int, body.get("selection_rate", "1:1").split(":"))
                        rate = SelectionRate(frames, seconds)
                    except (AttributeError, ValueError) as exc:
                        raise ValueError("Enter a selection rate as frames:seconds, for example 1:1") from exc
                    bucket = body.get("image_bucket_size", 20)
                    reserve = body.get("follow_up_reserve", 4)
                    if isinstance(bucket, str) and bucket.isdecimal():
                        bucket = int(bucket)
                    if isinstance(reserve, str) and reserve.isdecimal():
                        reserve = int(reserve)
                    budget = Pass1ImageBudget(bucket, reserve)
                    with closing(connect_database(database)) as db:
                        scan_id = create_native_pass1_scan(
                            db, body["project_id"], model=body["model"], start=body.get("start", "0"),
                            end=body.get("end"), rate=rate, budget=budget, decoder=body.get("decoder", "software"),
                            fallback_model=body.get("fallback_model") or None,
                            occurrence_decoder=body.get("occurrence_decoder") or None,
                            ollama_url=body.get("ollama_url", DEFAULT_OLLAMA_URL),
                        )
                    self.send_json({"scan_id": scan_id, "status": "queued"})
                    return
                if path == "/api/pass1-native/resume":
                    with closing(connect_database(database)) as db:
                        state = execute_native_pass1_scan(db, body["project_id"], body["scan_id"])
                    self.send_json(state)
                    return
                if path == "/api/pass1-native/editorial":
                    with closing(connect_database(database)) as db:
                        identity = save_native_pass1_revision(
                            db, body["project_id"], body["scan_id"], body["run_id"],
                            body["overrides"], body["plan_version"],
                        )
                    self.send_json({"revision_id": identity}, 201)
                    return
                if path == "/api/pass1-native/handoff":
                    overrides = body["overrides"]
                    if not isinstance(overrides, dict):
                        raise ValueError("Supply explicit frame decisions")
                    with closing(open_pass2_readonly(database)) as db:
                        run = _query_one(db, """
                            SELECT project_id FROM model_run WHERE model_run_id=?
                            AND json_extract(configuration_json,'$.legacy_run_key')=?
                            AND workflow_type='pass1'
                        """, (body["run_id"], body["scan_id"]))
                        if run is None or run["project_id"] != body["project_id"]:
                            raise ValueError("Select a completed window from this Pass 1 scan")
                        plan = plan_pass1_handoff(db, body["run_id"], overrides)
                    # Plan summaries contain display strings and counts only.
                    self.send_json({
                        "cut_frames": len(plan["block_builder"]["cut_frame_keys"]),
                        "cut_blocks": len(plan["pass2_plan"]["blocks"]),
                        "plan_version": pass1_plan_version(plan),
                    })
                    return
                if path == "/api/pass1-native/review":
                    review_key = ("native_pass1", body["project_id"], body["scan_id"])
                    with lock:
                        if review_key not in reviews:
                            backend = NativePass1Review(database, body["project_id"], body["scan_id"])
                            review = create_review_server(native=backend, dashboard_url=self.server.dashboard_url)
                            threading.Thread(target=review.serve_forever, daemon=True).start()
                            reviews[review_key] = review
                        review = reviews[review_key]
                    self.send_json({"url": f"http://127.0.0.1:{review.server_port}/?token={review.review_token}"})
                    return
                if path.startswith("/api/dsa-native/"):
                    self.native_dsa_action(path, body)
                    return
                with closing(open_pass2_readonly(database)) as db:
                    if path == "/api/review":
                        review_key = (body["workflow"], body["id"], str(Path(body["path"]).resolve()))
                        with lock:
                            if review_key not in reviews:
                                session = check_review_target(db, *review_key)
                                if body["workflow"] == "dsa":
                                    review = create_directed_review_server(
                                        replace(session, project_database=database, persist_editorial=True),
                                        snapshot_run_id=body["id"],
                                    )
                                else:
                                    review = create_review_server(session, project_database=database)
                                threading.Thread(target=review.serve_forever, daemon=True).start()
                                reviews[review_key] = review
                            review = reviews[review_key]
                        self.send_json({"status": "matched at launch", "url":
                                        f"http://127.0.0.1:{review.server_port}/?token={review.review_token}"})
                    elif path == "/api/regenerate":
                        result = regenerate_frame_image(db, body["id"], body.get("path"))
                        self.send_payload(200, result.payload, "image/jpeg", X_AEyes_Image_SHA256=result.sha256,
                                          X_AEyes_Original_Match=str(result.matches_original).lower())
                    elif path == "/api/preview":
                        result = reconstruct_pass2_preview(db, body["id"], body["source"], body["output"])
                        self.send_json({"path": str(result.path)})
                    else:
                        self.send_json({"error": "Unknown project action"}, 404)
            except SourceSnapshotMismatchError as exc:
                self.send_json({"error": str(exc), "source_revision_id": exc.revision_id}, 409)
            except (NativeOperationCancelled, OperationConflictError) as exc:
                self.send_json({"error": str(exc)}, 409)
            except (ValueError, OSError, sqlite3.Error, TypeError, KeyError, MediaSamplingError,
                    LocalOllamaError, SubprocessError) as exc:
                self.send_json({"error": str(exc)}, 400)
            finally:
                if context is not None:
                    listener.reset(context)
                    with lock:
                        active.pop(progress_id, None)

        def export_file(self, body):
            kind = body["kind"]
            suffix = {"edl": ".edl", "preview": ".mp4", "exact": ".json"}[kind]
            overwrite = body.get("overwrite") is True
            target = export_target(body["output"], suffix, overwrite)
            result_id = body["id"]
            with (closing(connect_database(database)) as db,
                  native_operation_lock(db, "project-output-files")):
                for (registered,) in db.execute("SELECT path FROM source_media_location"):
                    source_path = Path(registered)
                    if target.resolve() == source_path.resolve() or (
                        target.exists() and source_path.exists() and target.samefile(source_path)
                    ):
                        raise ValueError("Export destination is a registered movie source")
                if kind == "edl":
                    if any(target.resolve() == Path(path).with_suffix(".edl").resolve()
                           for path, in db.execute("SELECT path FROM source_media_location")):
                        raise ValueError("Use Movie EDL for the movie sidecar, or choose a scene filename")
                    if imported_edl_path(db, target):
                        raise ValueError("Choose a destination separate from imported EDLs")
                if kind == "preview":
                    from .dsa_native import _source_location

                    result = json.loads(export_pass2_editorial_result(db, result_id))
                    source = body.get("source") or _source_location(db, result["source_revision_id"])
                    preview = reconstruct_pass2_preview(
                        db, result_id, source, target, overwrite=overwrite, native=True,
                        hash_output=target.is_relative_to(managed_asset_root(db)),
                    )
                    digest = preview.sha256
                else:
                    payload = (reconstruct_pass2_edl(db, result_id).encode() if kind == "edl"
                               else export_pass2_editorial_result(db, result_id))
                    digest = sha256(payload).hexdigest()
                    with pinned_root(target.parent) as tree:
                        existing = export_file_snapshot(target) if overwrite else None
                        with TemporaryDirectory(prefix=".aeyes-export-", dir=target.parent) as temporary:
                            staged = Path(temporary) / "output"
                            staged.write_bytes(payload)
                            tree.check()
                            if overwrite and export_file_snapshot(target) != existing:
                                raise ValueError("File changed. Review the export destination again.")
                            publish_export(staged, target, overwrite=existing is not None)
                record_export(db, result_id, kind, target, project_assets(db), digest=digest)
            self.send_json({"path": str(target)}, 201)

        def native_dsa_action(self, path, body):
            project_id = body["project_id"]
            if path in {"/api/dsa-native/scene", "/api/dsa-native/define"}:
                define = path.endswith("/define")
                create = define_native_scene if define else create_native_scene
                with closing(connect_database(database)) as db:
                    identity = create(
                        db, project_id, body["specification"], fps=body.get("fps", 4),
                        decoder=body.get("decoder", "software"),
                        occurrence_decoder=body.get("occurrence_decoder") or None,
                    )
                self.send_json({"preparation_id" if define else "scene_id": identity}, 201)
            elif path == "/api/dsa-native/rename":
                with closing(connect_database(database)) as db:
                    name = rename_scene(
                        db, project_id, body["display_name"],
                        preparation_id=body.get("preparation_id"), scene_id=body.get("scene_id"),
                    )
                self.send_json({"display_name": name})
            elif path == "/api/dsa-native/revise":
                with closing(connect_database(database)) as db:
                    sampling = {key: body[key] for key in ("fps", "decoder", "occurrence_decoder")
                                if key in body}
                    if sampling.get("occurrence_decoder") == "":
                        sampling["occurrence_decoder"] = None
                    preparation = revise_native_scene(
                        db, project_id, body["preparation_id"], body["start_seconds"], body["end_seconds"],
                        scene_fields={key: body[key] for key in ("title", "description") if key in body},
                        filter_fields={key: body[key] for key in ("category", "instructions", "exclusions")
                                       if key in body},
                        sampling_fields=sampling,
                    )
                self.send_json({"preparation_id": preparation}, 201)
            elif path == "/api/dsa-native/prepare":
                with closing(connect_database(database)) as db:
                    scene = prepare_native_scene(db, project_id, body["preparation_id"])
                self.send_json({"scene_id": scene})
            elif path == "/api/dsa-native/run":
                with closing(connect_database(database)) as db:
                    run_id = create_native_run(
                        db, project_id, body["scene_id"], model=body["model"],
                        batch_size=body["batch_size"], ollama_url=body.get("ollama_url", DEFAULT_OLLAMA_URL),
                    )
                self.send_json({"run_id": run_id}, 201)
            elif path == "/api/dsa-native/resume":
                with closing(connect_database(database)) as db:
                    status = execute_native_run(db, project_id, body["run_id"])
                self.send_json({"status": status})
            elif path == "/api/dsa-native/review":
                review_key = ("dsa-native", project_id, body["run_id"])
                with lock:
                    if review_key not in reviews:
                        with closing(open_pass2_readonly(database)) as db:
                            session = open_native_review(db, database, project_id, body["run_id"])
                        review = create_directed_review_server(session, dashboard_url=self.server.dashboard_url)
                        threading.Thread(target=review.serve_forever, daemon=True).start()
                        reviews[review_key] = review
                    review = reviews[review_key]
                self.send_json({"url":
                                f"http://127.0.0.1:{review.server_port}/?token={review.review_token}"})
            else:
                self.send_json({"error": "Unknown database-native DSA action"}, 404)

    class ProjectServer(ThreadingHTTPServer):
        def server_close(self):
            super().server_close()
            with lock:
                for review in reviews.values():
                    review.shutdown()
                    review.server_close()
                    manager = getattr(review, "evidence_manager", None)
                    if manager is not None:
                        manager.close()

    server = ProjectServer(("127.0.0.1", 0), Handler)
    server.dashboard_url = f"http://127.0.0.1:{server.server_port}/?token={token}"
    return server


def serve_project(database, *, asset_root=None, open_browser=True):
    with create_project_server(database, asset_root=asset_root) as server:
        print(f"Open AEyes project dashboard at {server.dashboard_url}", flush=True)
        if open_browser:
            threading.Timer(0.4, webbrowser.open, args=(server.dashboard_url,)).start()
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
