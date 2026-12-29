"""Qualification with generated media and a loopback Ollama stub."""

import json
import os
import shutil
import socketserver
import sqlite3
import subprocess
import sys
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from decimal import Decimal
from http.client import IncompleteRead
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Event, Thread
from urllib.error import HTTPError
from urllib.parse import quote
from urllib.request import Request, urlopen

import pytest

from aeyes.analysis.directed_blocks import build_block_draft, save_block_draft
from aeyes.analysis.directed_review import load_directed_review_session_from_archive
from aeyes.analysis.directed_review_server import create_directed_review_server
from aeyes.analysis.directed_scene import (
    prepare_directed_scene_archive,
    run_directed_scene_assessment,
)
from aeyes.analysis.pass2_orchestrator import Pass2RunConfig, run_pass2
from aeyes.analysis.pass2_scdet import ScdetBoundaryConfig
from aeyes.analysis.pass2_vision import BoundaryVisionConfig
from aeyes.main import main
from aeyes.project.creation import create_project_database
from aeyes.project.dashboard import create_project_server
from aeyes.project.dashboard_trash import set_trashed
from aeyes.project.database import connect_database
from aeyes.project.dsa_editorial import persist_dsa_editorial
from aeyes.project.dsa_native import (
    create_native_run,
    create_native_scene,
    define_native_scene,
    execute_native_run,
    prepare_native_scene,
)
from aeyes.project.dsa_native_editorial import save_native_block_revision
from aeyes.project.dsa_native_pass2 import (
    create_native_pass2,
    execute_native_pass2,
    native_pass2_runs,
)
from aeyes.project.dsa_native_review import (
    load_native_review_state,
    open_native_review,
    regenerate_native_review_image,
)
from aeyes.project.frame_cache import frame_locator
from aeyes.project.frame_recovery import ReviewSourceVerifier
from aeyes.project.native_worker import request_cancellation, worker_status
from aeyes.project.navigation import list_project
from aeyes.project.operations import OperationConflictError
from aeyes.project.pass2_editorial import export_pass2_editorial_result
from aeyes.project.pass2_outputs import reconstruct_pass2_edl, reconstruct_pass2_preview
from aeyes.project.pass2_workflow import compare_pass2_workflow
from aeyes.project.paths import managed_asset_root, relink_asset_root
from aeyes.project.progress import check_cancelled
from aeyes.project.snapshots import update_snapshots
from aeyes.project.source import verify_source_in_full
from aeyes.project.trash_purge import purge_trash_item

SPEC = {"schema_version": "1.0.0", "scene": {
    "id": "synthetic", "title": "Fixture", "description": "Generated movie.",
    "start_seconds": "0", "end_seconds": "1.5", "filters": [
        {"category": "fixture", "instructions": "Locate a fixture.", "exclusions": ["background"]},
    ],
}}


@pytest.fixture
def generated(tmp_path):
    if not (shutil.which("ffmpeg") and shutil.which("ffprobe")):
        pytest.skip("FFmpeg and FFprobe are required")
    movie = tmp_path / "generated.mkv"
    subprocess.run([
        "ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=64x48:rate=4",
        "-frames:v", "8", "-c:v", "ffv1", str(movie),
    ], check=True, timeout=60)
    return movie


@pytest.fixture
def stub():
    requests, bodies, replies = [], [], deque()
    models = [{"name": "stub:latest", "digest": "sha256:local-stub"}]

    class Ollama(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def reply(self, body, status=200):
            self.send_response(status)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            assert self.path == "/api/tags"
            self.reply(json.dumps({"models": models}).encode())

        def do_POST(self):
            assert self.path == "/api/chat"
            request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            requests.append(request)
            labels = [
                line.split(";", 1)[0].split("=")[1]
                for line in request["messages"][1]["content"].splitlines()
                if line.startswith("- frame_id=")
            ]
            if request["model"] in {"pass1", "pass1:latest"}:
                image_count = len(request["messages"][1]["images"])
                content = {"frame_assessments": [
                    {"frame_id": f"F{index + 1:03d}", "category_assessments": []}
                    for index in range(image_count)
                ]}
                self.reply(json.dumps({"message": {"content": json.dumps(content)}}).encode())
                return
            if not labels:
                assert len(request["messages"][1]["images"]) == 3
                body = b'  {"message": {"content": "{\"classification\":\"flagged\"}"}}\n'
                bodies.append(body)
                self.reply(body)
                return
            assert len(labels) == len(request["messages"][1]["images"])
            choice = replies.popleft() if replies else True
            if callable(choice):
                choice = choice()
            content = '  invalid\n' if choice is None else json.dumps({
                "frame_assessments": [
                    {"frame_id": label, "visible": choice, "reason": "Generated stub result."}
                    for label in labels
                ],
            })
            envelope = b"  " + json.dumps({"message": {"content": content}}).encode() + b"\n"
            status = 200
            if choice == "http-error":
                status, envelope = 503, b" service temporarily unavailable\n"
            bodies.append(envelope)
            self.reply(envelope, status)

    with ThreadingHTTPServer(("127.0.0.1", 0), Ollama) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}", requests, bodies, replies, models
        finally:
            server.shutdown()
            thread.join()


def test_native_cli_matches_legacy_and_reopens_without_artifacts(tmp_path, generated, stub, capsys):
    url, requests, bodies, replies, _ = stub
    definition = tmp_path / "specification.json"
    definition.write_text(json.dumps(SPEC), encoding="utf-8")
    target = tmp_path / "native.aeyes"
    assert main(["project", "create", str(target), "--source", str(generated), "--full-source-hash"]) == 0
    project = next(line.split()[-1] for line in capsys.readouterr().out.splitlines()
                   if line.startswith("Project ID:"))
    cli = ["project", "dsa-native"]
    assert main([*cli, "scene", str(target), project, str(definition), "--fps", "2"]) == 0
    scene = capsys.readouterr().out.strip()
    assert main([*cli, "run", str(target), project, scene, "--model", "stub",
                 "--batch-size", "2", "--ollama-url", url]) == 0
    run = capsys.readouterr().out.strip()

    archive = prepare_directed_scene_archive(generated, definition, tmp_path / "legacy",
                                            fps=2, decoder="software")
    replies.extend([None, True, False])
    manifest = run_directed_scene_assessment(archive, archive.parent / "runs/check", model="stub",
                                             batch_size=2, ollama_url=url)
    expected = json.loads(manifest.read_bytes())
    shutil.rmtree(archive.parent)
    definition.unlink()
    replies.extend([None, True, False])
    assert main([*cli, "resume", str(target), project, run]) == 0
    assert capsys.readouterr().out.strip() == "completed"
    assert requests[:3] == requests[3:]
    assert bodies[:3] == bodies[3:]
    with closing(connect_database(target)) as db:
        assert [row[0] for row in db.execute(
            "SELECT status FROM model_invocation ORDER BY attempt_number"
        )] == ["invalid", "completed", "completed"]
        assert [row[0] for row in db.execute("""
            SELECT e.payload FROM model_invocation i JOIN dsa_original_evidence e
            ON e.owner_id=i.model_run_id AND e.name=i.invocation_id || '/http-body'
            ORDER BY i.attempt_number
        """)] == bodies[3:]
        verdicts = [("flagged" if vis else "cleared", reason) for vis, reason in db.execute("""
            SELECT a.visible,a.description FROM model_run r
            JOIN frame_set_member m ON m.frame_set_id=r.input_frame_set_id
            JOIN run_frame_coverage c ON c.model_run_id=r.model_run_id AND c.frame_id=m.frame_id
            JOIN model_assessment a USING(invocation_frame_id) ORDER BY m.ordinal
        """)]
        assert verdicts == [(f["model_classification"], f["reason"]) for f in expected["frames"]]
        assert execute_native_run(db, project, run) == "completed"
    assert len(requests) == 6
    assert {p.name for p in tmp_path.iterdir() if p.is_file()} == {target.name, generated.name}


def _create_run(target, generated, url):
    creation = create_project_database(target, generated, include_full_sha256=True)
    project = creation.project_id
    with closing(connect_database(target)) as db:
        scene = create_native_scene(db, project, SPEC, fps=2)
        run = create_native_run(db, project, scene, model="stub", batch_size=1, ollama_url=url)
    return project, run


@pytest.mark.parametrize("kill_at", ["before-commit", "after-commit"])
def test_process_termination_resumes_only_unfinished_work(tmp_path, generated, stub, kill_at):
    url, requests, _, _, _ = stub
    target = tmp_path / "native.aeyes"
    project, run = _create_run(target, generated, url)
    child = """
import os
import sys
from contextlib import contextmanager
from aeyes.project import dsa_native as native
from aeyes.project.dashboard import create_project_server
from aeyes.project.database import connect_database

original = native._write_scope
mode = sys.argv[4]
@contextmanager
def kill(db):
    with original(db):
        yield
        count = db.execute("SELECT count(*) FROM model_invocation WHERE status='completed'").fetchone()[0]
        if count == 2 and mode == "before-commit":
            os._exit(71)
    if count == 2 and mode == "after-commit":
        os._exit(72)

native._write_scope = kill
native.execute_native_run(connect_database(sys.argv[1]), sys.argv[2], sys.argv[3])
"""
    result = subprocess.run([sys.executable, "-c", child, str(target), project, run, kill_at],
                            env={**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[2] / "src")},
                            timeout=60, check=False)
    assert result.returncode == (71 if kill_at == "before-commit" else 72)
    with closing(connect_database(target)) as db:
        assert db.execute("SELECT status FROM model_run").fetchone()[0] == "running"
        assert worker_status(db, run, "running") == ("interrupted", {})
        statuses = [row[0] for row in db.execute("SELECT status FROM model_invocation ORDER BY attempt_number")]
        assert statuses == ["completed", "submitted" if kill_at == "before-commit" else "completed"]
        assert execute_native_run(db, project, run) == "completed"
        ids = [json.loads(row[0])["frame_ids"][0] for row in db.execute(
            "SELECT request_json FROM model_invocation WHERE status='completed' ORDER BY attempt_number"
        )]
        assert ids == ["frame_000001", "frame_000002", "frame_000003"]
        assert db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    sent = [r["messages"][1]["content"].split("- frame_id=")[1].split(";")[0] for r in requests]
    assert sent == (["frame_000001", "frame_000002", "frame_000002", "frame_000003"]
                    if kill_at == "before-commit" else ids)


def test_checkpoint_rollback_and_source_model_pins(tmp_path, generated, stub):
    url, _, _, replies, models = stub
    target = tmp_path / "native.aeyes"
    project, run = _create_run(target, generated, url)
    with closing(connect_database(target)) as db:
        db.execute("""
            CREATE TEMP TRIGGER reject_coverage BEFORE UPDATE ON run_frame_coverage
            BEGIN SELECT RAISE(ABORT,'injected checkpoint failure'); END
        """)
        with pytest.raises(sqlite3.IntegrityError, match="injected"):
            execute_native_run(db, project, run)
        assert db.execute("SELECT status FROM model_invocation").fetchone()[0] == "submitted"
        assert db.execute("SELECT count(*) FROM model_assessment").fetchone()[0] == 0
        assert db.execute("SELECT count(*) FROM dsa_original_evidence WHERE kind='attempt'").fetchone()[0] == 0
        db.execute("DROP TRIGGER reject_coverage")
        models[0]["digest"] = "changed"
        with pytest.raises(ValueError, match="model-pin"):
            execute_native_run(db, project, run)
        models[0]["digest"] = "sha256:local-stub"
        original = generated.read_bytes()
        generated.write_bytes(original + b"changed")
        with pytest.raises(ValueError, match="pinned"):
            execute_native_run(db, project, run)
        generated.write_bytes(original)
        verify_source_in_full(db, db.execute("SELECT source_revision_id FROM source_media_revision").fetchone()[0])
        replies.extend(["http-error", None])
        assert execute_native_run(db, project, run, max_consecutive_unresolved=1) == "interrupted"
        assert dict(db.execute("SELECT status,count(*) FROM run_frame_coverage GROUP BY status")) == {
            "pending": 3,
        }
        assert execute_native_run(db, project, run) == "completed"

def test_native_resume_cannot_displace_an_inflight_worker(tmp_path, generated, stub):
    url, requests, _, replies, _ = stub
    target = tmp_path / "native.aeyes"
    project, run = _create_run(target, generated, url)
    entered, release = Event(), Event()

    def wait_for_resume():
        entered.set()
        if not release.wait(45):
            raise TimeoutError("test did not release the active worker")
        return True

    replies.append(wait_for_resume)

    def execute():
        with closing(connect_database(target)) as db:
            return execute_native_run(db, project, run)

    with ThreadPoolExecutor() as executor:
        original = executor.submit(execute)
        try:
            assert entered.wait(30)
            with pytest.raises(OperationConflictError, match="already running"):
                execute()
        finally:
            release.set()
        assert original.result(timeout=30) == "completed"
    with closing(connect_database(target)) as db:
        assert [tuple(row) for row in db.execute("""
            SELECT status,count(*) FROM model_invocation GROUP BY status ORDER BY status
        """)] == [("completed", 3)]
    assert len(requests) == 3


def _action(url, token, path, *, method="GET", body=None, version=None):
    headers = {"X-AEyes-Token": token, "Content-Type": "application/json"}
    if version is not None:
        headers["X-AEyes-Review-Version"] = version
    data = None if body is None else json.dumps(body).encode()
    try:
        response = urlopen(Request(url + path, method=method, data=data, headers=headers), timeout=30)
    except HTTPError as exc:
        response = exc
    with response:
        payload = response.read()
        if response.headers.get_content_type() == "application/json":
            payload = json.loads(payload)
        return response.status, payload, response.headers


def test_native_dashboard_review_uses_only_database_and_source(tmp_path, generated, stub, monkeypatch, caplog):
    from aeyes.project import pass2_evidence
    url, _, _, replies, _ = stub
    target = tmp_path / "native.aeyes"
    project = create_project_database(target, generated, include_full_sha256=True).project_id
    with create_project_server(target) as dashboard:
        host, token = dashboard.dashboard_url.split("/?token=")
        thread = Thread(target=dashboard.serve_forever, daemon=True)
        thread.start()

        def dashboard_action(path, body=None):
            status, payload, _ = _action(host, token, path, method="GET" if body is None else "POST", body=body)
            assert status < 300, payload
            return payload

        def start(scene_id, *, create_only=False):
            created = dashboard_action("/api/dsa-native/run", {
                "project_id": project, "scene_id": scene_id, "model": "stub",
                "batch_size": 2, "ollama_url": url,
            })
            run_id = created["run_id"]
            if create_only:
                return run_id
            assert dashboard_action("/api/dsa-native/resume", {
                "project_id": project, "run_id": run_id,
            }) == {"status": "completed"}
            return run_id

        def browser(run_id):
            opened = dashboard_action("/api/dsa-native/review", {"project_id": project, "run_id": run_id})
            review_url, key = opened["url"].split("/?token=")
            return lambda path, **options: _action(review_url, key, path, **options)

        try:
            catalog = dashboard_action("/api/project")
            assert catalog["asset_root_availability"] == "present"
            original_root = Path(catalog["asset_root"])
            moved_root = tmp_path / "moved-assets"
            original_root.rename(moved_root)
            files = dashboard_action("/api/path-browser?path=" + quote(str(generated), safe=""))
            assert Path(files["directory"]) == generated.parent
            assert any(row["name"] == generated.name and not row["directory"] for row in files["entries"])
            folders = dashboard_action("/api/path-browser?directories=1&path=" + quote(str(original_root), safe=""))
            assert any(Path(row["path"]) == moved_root for row in folders["entries"])
            assert all(row["directory"] for row in folders["entries"])
            catalog = dashboard_action("/api/project")
            assert catalog["asset_root_availability"] == "missing"
            assert Path(catalog["asset_root"]) == original_root and not original_root.exists()
            dashboard_action("/api/relink-assets", {"path": str(moved_root)})
            catalog = dashboard_action("/api/project")
            assert catalog["asset_root_availability"] == "present"
            assert Path(catalog["asset_root"]) == moved_root

            decode, release = Event(), Event()
            actual = pass2_evidence._software_decode_timing

            def wait_for_progress(*args, **kwargs):
                decode.set()
                assert release.wait(15)
                return actual(*args, **kwargs)

            progress_id = "a9e5e270-08f6-48f1-b85f-be01485e67af"
            with monkeypatch.context() as pause, ThreadPoolExecutor() as worker:
                pause.setattr(pass2_evidence, "_software_decode_timing", wait_for_progress)
                create = worker.submit(dashboard_action, "/api/dsa-native/scene", {
                    "project_id": project, "specification": SPEC, "fps": 2, "progress_id": progress_id,
                })
                try:
                    assert decode.wait(15)
                    progress = dashboard_action("/api/preparation?id=" + progress_id)
                    assert progress["phase"] == "Index decoded occurrences to EOF"
                    assert progress["decoder"] == "software" and progress["elapsed_seconds"] >= 0
                finally:
                    release.set()
                first = create.result(timeout=15)["scene_id"]
            other = dashboard_action("/api/dsa-native/scene", {
                "project_id": project, "specification": SPEC, "fps": 2,
            })["scene_id"]
            assert first != other
            catalog = dashboard_action("/api/project")
            scenes = catalog["directed_scenes"]
            assert [(s["scene_id"], s["runs"]) for s in scenes] == [(first, []), (other, [])]
            assert len(catalog["occurrence_indexes"]) == 1
            assert catalog["occurrence_indexes"][0]["registered_source_matches"]
            assert {s["decode_id"] for s in scenes} == {catalog["occurrence_indexes"][0]["decode_id"]}
            run = start(first)
            background = start(other, create_only=True)
            entered, unblock = Event(), Event()

            def pause_second_batch():
                entered.set()
                assert unblock.wait(20)
                return True

            replies.extend([True, pause_second_batch])
            with ThreadPoolExecutor() as worker:
                job = worker.submit(dashboard_action, "/api/dsa-native/resume",
                                    {"project_id": project, "run_id": background})
                try:
                    assert entered.wait(20)
                    review = browser(run)
                    assert review("/api/session")[0] == 200
                    active = dashboard_action("/api/project")["directed_scenes"][1]["runs"][0]
                    assert active["status"] == "running"
                    assert active["coverage"] == {"completed": 2, "pending": 1}
                    assert active["progress"]["phase"] == "DSA inference"
                    for kind, item_id in (("dsa", background), ("scene", other)):
                        status, _, _ = _action(host, token, "/api/trash", method="POST", body={
                            "project_id": project, "kind": kind, "item_id": item_id, "trashed": True,
                        })
                        assert status == 409
                finally:
                    unblock.set()
                assert job.result(timeout=20) == {"status": "completed"}
            _, view, _ = review("/api/session")
            _, other_view, _ = review("/api/session")
            version = view["review_version"]
            assert other_view["review_version"] == version
            frame = view["groups"]["all"][0]["frames"][0]
            key_path = quote(frame["frame_key"], safe="")
            status, image, headers = review("/api/image/" + key_path)
            assert status == 200 and image.startswith(b"\xff\xd8")
            assert headers["X-AEyes-Original-Match"] == "true"
            write = socketserver._SocketWriter.write
            jpeg_writes = []

            def disconnect(writer, payload):
                if payload.startswith(b"\xff\xd8"):
                    jpeg_writes.append(payload)
                    raise ConnectionAbortedError("fixture browser disconnected while receiving a JPEG")
                return write(writer, payload)

            caplog.clear()
            with monkeypatch.context() as disconnected, caplog.at_level("INFO"):
                disconnected.setattr(socketserver._SocketWriter, "write", disconnect)
                with pytest.raises(IncompleteRead):
                    review("/api/image/" + key_path)
            assert len(jpeg_writes) == 1
            requests = [record.message for record in caplog.records
                        if 'GET /api/image/' in record.message]
            assert len(requests) == 1 and ' 200 ' in requests[0] and '?token=' not in requests[0]
            assert review("/api/image/" + key_path)[0] == 200
            action = {"view": "review", "keys": [frame["frame_key"]]}
            assert review("/api/snapshots", method="POST", body={**action, "action": "delete"})[0] == 400
            assert review("/api/snapshots", method="POST", body={
                **action, "action": "delete", "confirmed": True,
            })[0] == 200
            assert review("/api/image/" + key_path)[0] == 404
            assert review("/api/image/" + key_path + "?view=blocks")[0] == 404
            assert review("/api/snapshots", method="POST", body={
                **action, "keys": ["outside-this-scene"], "action": "regenerate",
            })[0] == 400
            source_bytes = generated.read_bytes()
            generated.write_bytes(source_bytes + b"changed")
            assert review("/api/snapshots", method="POST", body={
                **action, "action": "regenerate", "decoder": "software",
            })[0] == 400
            assert review("/api/image/" + key_path)[0] == 404
            generated.write_bytes(source_bytes)
            source_id = catalog["sources"][0]["source_revision_id"]
            with closing(connect_database(target)) as db:
                verify_source_in_full(db, source_id)

            from aeyes.project import frame_recovery

            decode = frame_recovery.iter_scheduled_frames
            decoders = []

            def hardware(path, schedule, decoder, **options):
                decoders.append(decoder)
                return decode(path, schedule, "software", **options)

            with monkeypatch.context() as simulated:
                simulated.setattr(frame_recovery, "iter_scheduled_frames", hardware)
                assert review("/api/image/" + key_path)[0] == 404
                assert not decoders
                assert review("/api/snapshots", method="POST", body={
                    **action, "action": "regenerate",
                })[0] == 200
                assert review("/api/image/" + key_path)[0] == 200
                assert decoders == ["d3d11va"]
            with closing(connect_database(target)) as db:
                pin = db.execute("SELECT digest,decoder FROM frame_snapshot").fetchone()
                assert pin["digest"] and pin["decoder"] == "d3d11va"
            assert review("/api/snapshots", method="POST", body={
                **action, "action": "delete", "confirmed": True,
            })[0] == 200
            with closing(connect_database(target)) as db:
                assert db.execute("SELECT digest FROM frame_snapshot").fetchone()[0] is None
                from aeyes.project.frame_cache import frame_locator

                acquisition = load_native_review_state(
                    open_native_review(db, target, project, run),
                ).frames[frame["frame_key"]][1]
                snapshot_file = frame_locator(source_id, pin["digest"])
                assert not (managed_asset_root(db) / snapshot_file).exists()
            assert review("/api/image/" + key_path)[0] == 404
            assert review("/api/snapshots", method="POST", body={
                **action, "action": "regenerate", "decoder": "software",
            })[0] == 200
            keys = [item["frame_key"] for item in view["groups"]["all"][0]["frames"]]
            selected = keys[:2]
            assert review("/api/snapshots", method="POST", body={
                **action, "keys": selected, "action": "delete", "confirmed": True,
            })[0] == 200
            review_url = dashboard_action("/api/dsa-native/review", {
                "project_id": project, "run_id": run,
            })["url"]
            review_host, review_token = review_url.split("/?token=")
            request = Request(review_host + "/api/snapshots", method="POST", headers={
                "X-AEyes-Token": review_token, "Content-Type": "application/json",
                "Accept": "application/x-ndjson",
            }, data=json.dumps({
                **action, "keys": keys, "action": "regenerate", "decoder": "software",
                "request_id": "progress-test",
            }).encode())
            second_frame = Event()
            resume = Event()
            actual_recovery = frame_recovery.iter_scheduled_frames
            scheduled = []

            def gated_recovery(*args, **kwargs):
                scheduled.append(args[1].targets)
                if len(scheduled) == 2:
                    second_frame.set()
                    assert resume.wait(20)
                return actual_recovery(*args, **kwargs)

            with monkeypatch.context() as delayed:
                delayed.setattr(frame_recovery, "iter_scheduled_frames", gated_recovery)
                with urlopen(request, timeout=20) as response:
                    try:
                        assert json.loads(response.readline()) == {"type": "started"}
                        assert json.loads(response.readline()) == {
                            "type": "progress", "completed": 0, "total": 2, "ids": [],
                        }
                        assert json.loads(response.readline()) == {
                            "type": "progress", "completed": 1, "total": 2, "ids": selected[:1],
                        }
                        assert second_frame.wait(20)
                        assert review("/api/image/" + quote(selected[0], safe=""))[0] == 200
                        assert review("/api/image/" + quote(selected[1], safe=""))[0] == 404
                        assert review("/api/snapshots", method="POST", body={
                            **action, "action": "stop", "request_id": "old-request",
                        })[0] == 409
                        assert review("/api/snapshots", method="POST", body={
                            **action, "action": "stop", "request_id": "progress-test",
                        })[0] == 200
                    finally:
                        resume.set()
                    assert json.loads(response.readline()) == {"type": "stopped"}
            assert review("/api/image/" + quote(selected[0], safe=""))[0] == 200
            assert review("/api/image/" + quote(selected[1], safe=""))[0] == 404
            status_code, result, _ = review("/api/snapshots", method="POST", body={
                **action, "keys": keys, "action": "regenerate", "decoder": "software",
            })
            assert status_code == 200 and result == {"changed": 1}
            assert review("/api/image/" + quote(selected[1], safe=""))[0] == 200
            assert review("/api/decisions/" + key_path, method="PUT",
                          body={"action": "confirm"}, version=version)[0] == 200
            assert review("/api/decisions/" + key_path, method="PUT",
                          body={"action": "reject"}, version=version)[0] == 409
            assert review("/api/decisions/" + key_path, method="PUT",
                          body={"action": "reject"})[0] == 409

            _, current, _ = review("/api/session")
            first_frame, middle, last = current["groups"]["all"][0]["frames"]
            editorial = {
                "editorial_overrides": {middle["frame_key"]: "keep", last["frame_key"]: "cut"},
                "block_thresholds": {"block-0001": "0.125", "block-0002": "2.00"}, "save": True,
            }
            assert review("/api/blocks", method="POST", body=editorial, version=version)[0] == 409
            status, saved, _ = review("/api/blocks", method="POST", body=editorial,
                                      version=current["review_version"])
            assert status == 200, saved
            assert saved["draft"]["cut_frame_keys"] == [first_frame["frame_key"], last["frame_key"]]
            assert saved["draft"]["gaps"][0]["frame_keys"] == [middle["frame_key"]]
            assert saved["draft"]["frames"][0]["decision_source"] == "human"
            assert saved["draft"]["frames"][2]["editorial_override"] is True
            assert saved["block_thresholds"] == editorial["block_thresholds"]
            status, loaded, _ = review("/api/blocks/load", method="POST", body={"revision": 1})
            assert status == 200 and not loaded["historical"]
            assert loaded["draft"] == saved["draft"]
            assert loaded["revision_id"] == saved["revision_id"]

            replies.extend([False, False])
            rerun = start(first)
            changed_review = browser(rerun)
            _, view, _ = changed_review("/api/session")
            frame = view["groups"]["all"][0]["frames"][0]
            assert frame["model_classification"] == "cleared" and frame["human_classification"] == "flagged"
            assert changed_review("/api/decisions/" + key_path, method="PUT",
                                  body={"action": "confirm"}, version=view["review_version"])[0] == 200
            opposite = browser(start(other))
            _, view, _ = opposite("/api/session")
            assert view["counts"]["human_reviewed"] == 0
            group = view["groups"]["all"][0]["id"]
            assert opposite("/api/group-decisions", method="POST", version=view["review_version"],
                            body={"group_id": group, "action": "mark_flagged", "filter": "all"})[0] == 200
            assert opposite("/api/reference")[0] == 200
            _, view, _ = changed_review("/api/session")
            assert changed_review("/api/decisions/" + key_path, method="DELETE",
                                  version=view["review_version"])[0] == 200
            assert changed_review("/api/manifest", method="POST", body={})[0] == 404
            status, old, _ = changed_review("/api/blocks/load", method="POST", body={"revision": 1})
            assert status == 200 and old["historical"]
            assert old["draft"] == saved["draft"]
            assert old["block_thresholds"] == saved["block_thresholds"]
            _, revisions, _ = changed_review("/api/blocks/revisions")
            assert revisions["revisions"][0]["model_run_id"] == run
            # All runs and revisions share one regenerated snapshot.
            with closing(connect_database(target)) as db:
                row, _, digest = frame_recovery.frame_image_identity(db, acquisition)
                prepared = managed_asset_root(db) / frame_locator(row["source_revision_id"], digest)
            assert prepared.is_file()
            image_path = "/api/image/" + key_path
            blocks = image_path + "?view=blocks"
            historical = blocks + "&revision=" + quote(saved["revision_id"], safe="")
            status, reviewed_image, _ = review(image_path)
            assert status == 200
            assert review(blocks)[:2] == (200, reviewed_image)
            assert changed_review(blocks)[:2] == (200, reviewed_image)
            assert changed_review(historical)[:2] == (200, reviewed_image)
            block_action = {**action, "view": "blocks", "decoder": "software"}
            assert review("/api/snapshots", method="POST", body={
                **block_action, "action": "regenerate",
            })[:2] == (200, {"changed": 0})
            assert review("/api/snapshots", method="POST", body={
                **block_action, "action": "delete", "confirmed": True,
            })[0] == 200
            assert not prepared.exists()
            assert review(blocks)[0] == 404
            assert review(image_path)[0] == 404
            assert changed_review(historical)[0] == 404
            assert changed_review("/api/snapshots", method="POST", body={
                **block_action, "action": "regenerate", "revision": saved["revision_id"],
            })[:2] == (200, {"changed": 1})
            assert review(image_path)[:2] == (200, reviewed_image)
            assert review(blocks)[:2] == (200, reviewed_image)
            assert prepared.is_file()
            assert opposite("/api/blocks/load", method="POST", body={"revision": 1})[0] == 400
            exact = dashboard_action("/api/editorial?id=" + quote(saved["revision_id"], safe=""))
            assert exact["sealed_editorial"]["legacy_block"] == saved["draft"]
            _, view, _ = changed_review("/api/session")
            status, keep, _ = changed_review(
                "/api/blocks", method="POST", body={"save": True}, version=view["review_version"],
            )
            assert status == 200 and not keep["draft"]["cut_frame_keys"]
            reviewed = keep["revision_id"]
            status, result, _ = changed_review("/api/pass2/native", method="POST", body={
                "revision_id": reviewed, "model": "stub", "ollama_url": url,
            })
            assert status == 200 and result.get("result_id"), result
            _, jobs, _ = changed_review("/api/pass2/native?revision_id=" + quote(reviewed, safe=""))
            assert jobs["runs"][0]["status"] == "completed"
            completed = dashboard_action("/api/project")["native_pass2"]
            assert completed[0]["result_id"] == result["result_id"]
            exported = dashboard_action("/api/exact?id=" + quote(result["result_id"], safe=""))
            assert exported["intervals"] == []
            [record] = dashboard_action("/api/project")["pass2_results"]
            movie = {"source": record["source_revision_id"], "action": "open"}
            catalog = dashboard_action("/api/movie-edl", movie)
            assert catalog["output"] == str(generated.with_suffix(".edl"))
            assert any(option["id"] == result["result_id"] for group in catalog["groups"]
                       for option in group["options"])
            assert dashboard_action("/api/movie-edl", {
                **movie, "action": "preview", "results": [result["result_id"]], "imports": [],
            })["entries"] == []
            output = Path(record["destinations"]["edl"])
            assert output.name == "Fixture-scene.edl"
            output.parent.mkdir(exist_ok=True)
            assert Path(record["destinations"]["preview"]).name == "Fixture-preview.mp4"
            output.write_text("existing movie edits", encoding="utf-8")
            body = {"id": result["result_id"], "output": str(output), "kind": "edl"}
            assert _action(host, token, "/api/export", method="POST", body=body)[0] == 400
            assert output.read_text(encoding="utf-8") == "existing movie edits"
            assert dashboard_action("/api/export", {**body, "overwrite": True})["path"] == str(output)
            assert dashboard_action("/api/project")["exports"][0]["path"] == str(output)
            assert output.read_bytes() == b""
            output.unlink()

            def delete(kind, item_id, confirmed=True):
                return _action(host, token, "/api/trash/delete", method="POST", body={
                    "project_id": project, "kind": kind, "item_id": item_id, "confirmed": confirmed,
                })

            def move(kind, item_id, trashed=True):
                return dashboard_action("/api/trash", {
                    "project_id": project, "kind": kind, "item_id": item_id, "trashed": trashed,
                })

            pass2_id = completed[0]["run_id"]
            move("pass2", pass2_id)
            catalog = dashboard_action("/api/project")
            assert not catalog["native_pass2"] and not catalog["pass2_results"]
            assert catalog["trash"][0]["item_id"] == pass2_id
            assert delete("pass2", pass2_id)[0] == 409
            assert dashboard_action("/api/exact?id=" + quote(result["result_id"], safe="")) == exported
            move("pass2", pass2_id, False)
            assert dashboard_action("/api/project")["pass2_results"][0]["result_id"] == result["result_id"]
            status, disposable, _ = changed_review("/api/pass2/native", method="POST", body={
                "revision_id": reviewed, "model": "stub", "ollama_url": url,
            })
            assert status == 200 and disposable["result_id"] != result["result_id"]
            move("pass2", disposable["run_id"])
            assert delete("pass2", disposable["run_id"])[0] == 200
            assert dashboard_action("/api/project")["pass2_results"][0]["result_id"] == result["result_id"]

            original = dashboard_action("/api/project")["directed_scenes"][0]
            assert original["scene_id"] == first
            revised = dashboard_action("/api/dsa-native/revise", {
                "project_id": project, "preparation_id": original["preparation_id"],
                "start_seconds": "00:00:00.250", "end_seconds": "00:00:02.000",
            })["preparation_id"]
            catalog = dashboard_action("/api/project")
            assert catalog["directed_scenes"][0] == original
            [draft] = catalog["scene_preparations"]
            assert draft["preparation_id"] == revised
            revised_spec = draft["specification"]["scene"]
            assert revised_spec["start_seconds"] == "0.250" and revised_spec["end_seconds"] == "2.000"
            for field in ("title", "description", "filters"):
                assert revised_spec[field] == SPEC["scene"][field]
            assert draft["source_revision_id"] == original["source_revision_id"]
            assert draft["fps"] == 2
            edits = {
                "project_id": project, "preparation_id": revised,
                "start_seconds": "0.250", "end_seconds": "2.000",
                "title": "Revised title", "description": "Revised description",
                "category": "Revised category", "instructions": "Revised instructions",
                "exclusions": ["Revised exclusion"], "fps": 4, "decoder": "software",
                "occurrence_decoder": "software",
            }
            for invalid in ({"end_seconds": "0"}, {"decoder": "d3d11va"}, {"fps": 2.5}):
                assert _action(host, token, "/api/dsa-native/revise", method="POST",
                               body={**edits, **invalid})[0] == 400
            full_revision = dashboard_action("/api/dsa-native/revise", edits)["preparation_id"]
            drafts = dashboard_action("/api/project")["scene_preparations"]
            full = next(row for row in drafts if row["preparation_id"] == full_revision)
            scene_fields = full["specification"]["scene"]
            assert (scene_fields["title"], scene_fields["description"]) == (edits["title"], edits["description"])
            assert scene_fields["filters"] == [{key: edits[key] for key in ("category", "instructions", "exclusions")}]
            assert (full["fps"], full["decoder"], full["occurrence_decoder"]) == (4, "software", "software")
            with closing(connect_database(target)) as db:
                revised_scene = prepare_native_scene(db, project, revised)
            assert revised_scene != first
            move("scene", revised_scene)
            assert delete("scene", revised_scene, confirmed=False)[0] == 400
            assert delete("scene", revised_scene)[0] == 200
            assert not any(scene["scene_id"] == revised_scene for scene in dashboard_action("/api/project")["directed_scenes"])

            move("dsa", run)
            assert delete("dsa", run)[0] == 409
            catalog = dashboard_action("/api/project")
            assert run not in {item["model_run_id"] for item in catalog["directed_scenes"][0]["runs"]}
            assert saved["revision_id"] not in {row["block_builder_revision_id"]
                                                 for row in catalog["block_builder_revisions"]}
            move("scene", first)
            catalog = dashboard_action("/api/project")
            assert {scene["scene_id"] for scene in catalog["directed_scenes"]} == {other}
            assert not catalog["pass2_results"]
            move("scene", first, False)
            move("dsa", run, False)
            catalog = dashboard_action("/api/project")
            assert catalog["directed_scenes"][0] == original
            assert catalog["pass2_results"][0]["result_id"] == result["result_id"]
            assert not catalog.get("trash")
            scan = dashboard_action("/api/pass1-native/scan", {
                "project_id": project, "model": "stub", "ollama_url": url,
            })["scan_id"]
            move("pass1", scan)
            catalog = dashboard_action("/api/project")
            assert not catalog["native_pass1"] and scan in catalog["hidden_activity_ids"]
            move("pass1", scan, False)
            assert dashboard_action("/api/project")["native_pass1"][0]["scan_id"] == scan
            move("pass1", scan)
            assert delete("pass1", scan)[0] == 200
            assert not dashboard_action("/api/project")["native_pass1"]
            move("editorial", saved["revision_id"])
            assert delete("editorial", saved["revision_id"])[0] == 200
            assert dashboard_action("/api/project")["pass2_results"][0]["result_id"] == result["result_id"]
        finally:
            dashboard.shutdown()
            thread.join()
    with closing(connect_database(target)) as db:
        assert [row[0] for row in db.execute("""
            SELECT decision FROM human_assessment WHERE review_scope_id=? ORDER BY rowid
        """, (first,))] == ["FLAG", "CLEAR", "WITHDRAW"]
        assert db.execute("SELECT count(*) FROM human_assessment WHERE review_scope_id=?",
                          (other,)).fetchone()[0] == 3
        assert {row[0] for row in db.execute("SELECT DISTINCT visible FROM model_assessment")} == {0, 1}
    assert {p.name for p in tmp_path.iterdir() if p.is_file()} == {target.name, generated.name}


def test_purge_dsa_run_preserves_shared_acquisition_and_other_display(tmp_path, generated, stub):
    target = tmp_path / "native.aeyes"
    project, run = _create_run(target, generated, stub[0])
    with closing(connect_database(target)) as db:
        config = json.loads(db.execute("SELECT configuration_json FROM model_run").fetchone()[0])
        other = create_native_run(db, project, config["review_scope_id"], model="stub", batch_size=2, ollama_url=stub[0])
        assert execute_native_run(db, project, run) == "completed"
        assert execute_native_run(db, project, other) == "completed"
        acquisition, original = db.execute("""
            SELECT a.acquisition_id,t.relative_path FROM frame_acquisition a JOIN artifact t USING(artifact_id)
            ORDER BY a.requested_time_num LIMIT 1
        """).fetchone()
        root = managed_asset_root(db)
        scope = f"dsa-review:{run}"
        update_snapshots(db, scope, [acquisition], "delete")
        assert not (root / original).exists()
        update_snapshots(db, scope, [acquisition], "regenerate", decoder="software")
        assert (root / original).is_file()
        set_trashed(db, root, project, "dsa", run, trashed=True)
        purge_trash_item(db, project, "dsa", run, confirmed=True)
        assert (root / original).is_file()
        assert db.execute("SELECT model_run_id FROM model_run").fetchone()[0] == other
        assert not db.execute("SELECT 1 FROM dsa_original_evidence WHERE owner_id=?", (run,)).fetchone()
        assert not db.execute("PRAGMA foreign_key_check").fetchall()
        assert open_native_review(db, target, project, other).frames
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            db.execute("DELETE FROM model_run WHERE model_run_id=?", (other,))


@pytest.mark.parametrize(("stop_at", "legacy"), [
    ("frame_extraction", False), ("resolved_block", False),
    ("resolved_block", True), ("final_result", False),
])
def test_cancel_and_resume_native_pass2_from_review(tmp_path, generated, stub, monkeypatch, stop_at, legacy):
    from aeyes.project import dsa_native_pass2 as pass2

    url = stub[0]
    target = tmp_path / "native.aeyes"
    project = create_project_database(target, generated).project_id
    scene_spec = {**SPEC, "scene": {**SPEC["scene"], "end_seconds": "2"}}
    settings = Pass2RunConfig(
        decoder="software", scdet=ScdetBoundaryConfig(threshold=Decimal(1000)),
        vision=BoundaryVisionConfig(base_url=url, model="stub"),
    )
    with closing(connect_database(target)) as db:
        scene = create_native_scene(db, project, scene_spec, fps=2)
        run = create_native_run(db, project, scene, model="stub", batch_size=2, ollama_url=url)
        assert execute_native_run(db, project, run) == "completed"
        session = open_native_review(db, target, project, run)
        saved = save_native_block_revision(
            session, {session.frames[i].frame_key: "keep" for i in (0, 2)}, {},
            load_native_review_state(session).version,
        )
        revision = saved["revision_id"]
        pass2_id = create_native_pass2(db, target, project, revision, settings)

    entered, release = Event(), Event()

    def pause():
        entered.set()
        assert release.wait(20)

    if stop_at == "frame_extraction":
        extract = pass2._TimedBoundaryProvider.extract

        def stop_during_extract(self, task, requested_timestamps):
            if task.block_id == "block-0002":
                pause()
                check_cancelled()
            return extract(self, task, requested_timestamps)

        monkeypatch.setattr(pass2._TimedBoundaryProvider, "extract", stop_during_extract)
    elif stop_at == "resolved_block":
        resolve = pass2.resolve_pass2_block

        def stop_after_block(inputs, block, *args, **kwargs):
            payload = resolve(inputs, block, *args, **kwargs)
            if block.block_id == "block-0002":
                pause()
            return payload

        monkeypatch.setattr(pass2, "resolve_pass2_block", stop_after_block)
    else:
        rebuild = pass2.rebuild_qualified_result

        def stop_during_final_result(*args, **kwargs):
            result = rebuild(*args, **kwargs)
            pause()
            return result

        monkeypatch.setattr(pass2, "rebuild_qualified_result", stop_during_final_result)

    if legacy:
        preserve = pass2.preserve

        def omit_cancellation_checkpoint(db, owner, kind, name, raw):
            if name != "pass2-session-1-end":
                return preserve(db, owner, kind, name, raw)

        monkeypatch.setattr(pass2, "preserve", omit_cancellation_checkpoint)

    token = "pass2-test-token"
    with create_directed_review_server(session, token=token) as server, ThreadPoolExecutor() as worker:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = f"http://127.0.0.1:{server.server_port}"
        path = "/api/pass2/native"
        body = {"revision_id": revision, "run_id": pass2_id}
        try:
            execution = worker.submit(_action, base, token, path, method="POST", body=body)
            try:
                assert entered.wait(20)
                status, _, _ = _action(base, token, path, method="POST", body={**body, "cancel": True})
                assert status == 202
            finally:
                release.set()
            status, result, _ = execution.result(timeout=20)
            assert status == 200 and "result_id" not in result
            assert result["error"] == "Pass 2 cancelled. Completed blocks were kept."
            monkeypatch.undo()
            with closing(connect_database(target)) as db:
                [record] = native_pass2_runs(db, project)
                assert record["status"] == "cancelled"
                assert record["completed_blocks"] == (2 if stop_at == "final_result" else 1)
                assert db.execute("SELECT count(*) FROM pass2_editorial_result").fetchone()[0] == 0
                assert db.execute("SELECT status FROM project_operation WHERE operation_id=?",
                                  (pass2_id,)).fetchone()[0] == "interrupted"
                committed = dict(db.execute("""
                    SELECT name,sha256 FROM dsa_original_evidence WHERE owner_id=?
                    AND kind='attempt' AND name IN ('pass2/block-0001','pass2/block-0002')
                """, (pass2_id,)))
                if legacy:
                    with db:
                        db.execute("""
                            UPDATE project_operation SET status='cancelled',completed_at='2025-01-01T00:00:00Z',
                                state_json=json_remove(state_json,'$.outcome') WHERE operation_id=?
                        """, (pass2_id,))
                    with pytest.raises(sqlite3.IntegrityError, match="terminal project operation"):
                        db.execute("UPDATE project_operation SET state_json='{}' WHERE operation_id=?", (pass2_id,))
                    db.rollback()

            status, resumed, _ = _action(base, token, path, method="POST", body=body)
            assert status == 200 and resumed.get("result_id"), resumed
        finally:
            server.shutdown()
            thread.join()
    with closing(connect_database(target)) as db:
        [record] = native_pass2_runs(db, project)
        assert record["status"] == "completed" and record["completed_blocks"] == 2
        assert db.execute("SELECT attempt_number FROM project_operation WHERE operation_id=?",
                          (pass2_id,)).fetchone()[0] == 2
        saved = dict(db.execute("""
            SELECT name,sha256 FROM dsa_original_evidence WHERE owner_id=?
            AND kind='attempt' AND name IN ('pass2/block-0001','pass2/block-0002')
        """, (pass2_id,)))
        assert all(saved[name] == digest for name, digest in committed.items())
        started = [row[0] for row in db.execute("""
            SELECT name FROM dsa_original_evidence WHERE owner_id=? AND name LIKE 'pass2/%/2/started'
        """, (pass2_id,))]
        assert started == ([] if stop_at == "final_result" else ["pass2/block-0002/2/started"])
        [cancellation] = db.execute("""
            SELECT payload FROM dsa_original_evidence WHERE owner_id=? AND name='pass2-session-1-end'
        """, (pass2_id,)).fetchone()
        assert json.loads(cancellation)["status"] == "cancelled"
        assert db.execute("SELECT count(*) FROM pass2_editorial_result").fetchone()[0] == 1


def test_native_pass2_resume_and_exact_legacy_parity(tmp_path, generated, stub):
    url, requests, _, _, _ = stub
    target = tmp_path / "native.aeyes"
    pass2_scene = {**SPEC, "scene": {**SPEC["scene"], "end_seconds": "2"}}
    project = create_project_database(target, generated, include_full_sha256=True).project_id
    settings = Pass2RunConfig(
        decoder="software", scdet=ScdetBoundaryConfig(threshold=Decimal(1000)),
        vision=BoundaryVisionConfig(base_url=url, model="stub"),
    )
    with closing(connect_database(target)) as db:
        scene = create_native_scene(db, project, pass2_scene, fps=2)
        run = create_native_run(db, project, scene, model="stub", batch_size=1, ollama_url=url)
        assert execute_native_run(db, project, run) == "completed"
        session = open_native_review(db, target, project, run)
        overrides = {session.frames[0].frame_key: "keep", session.frames[2].frame_key: "keep"}
        saved = save_native_block_revision(session, overrides, {},
                                           load_native_review_state(session).version)
        revision = saved["revision_id"]
        pass2 = create_native_pass2(db, target, project, revision, settings)

    child = """
import os
import sys
from aeyes.project import dsa_native_pass2 as p
from aeyes.project.database import connect_database

original = p._block_checkpoint
def stop(db, lease, block, phase, payload):
    original(db, lease, block, phase, payload)
    if phase == "completed" and block == "block-0001":
        os._exit(77)

p._block_checkpoint = stop
p.execute_native_pass2(connect_database(sys.argv[1]), *sys.argv[1:])
"""
    result = subprocess.run([sys.executable, "-c", child, str(target), project, pass2],
                            env={**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[2] / "src")},
                            timeout=60, check=False)
    assert result.returncode == 77
    with closing(connect_database(target)) as db:
        running, = native_pass2_runs(db, project)
        assert running["status"] == "interrupted" and running["completed_blocks"] == 1
        state = execute_native_pass2(db, target, project, pass2)
        assert state.get("result_id"), state
        assert execute_native_pass2(db, target, project, pass2) == state
        native = json.loads(export_pass2_editorial_result(db, state["result_id"]))
        assert native["workflow"]["manifest"]["authority"] == "database"
        assert all(
            "http_body_base64" in attempt
            for block in native["workflow"]["blocks"] for record in block["boundaries"].values()
            for attempt in record["vision"]["attempts"]
        )
        assert db.execute("SELECT attempt_number FROM project_operation WHERE operation_id=?",
                          (pass2,)).fetchone()[0] == 2
        expected_edl = reconstruct_pass2_edl(db, state["result_id"])
    assert len(requests) == 7  # Four DSA frames and three boundary candidates.
    assert {p.name for p in tmp_path.iterdir() if p.is_file()} == {target.name, generated.name}

    legacy_root = tmp_path / "legacy"
    legacy_root.mkdir()
    legacy_source = shutil.copyfile(generated, legacy_root / "generated.mkv")
    legacy_db = legacy_root / "legacy.aeyes"
    definition = legacy_root / "spec.json"
    definition.write_text(json.dumps(pass2_scene), encoding="utf-8")
    archive = prepare_directed_scene_archive(legacy_source, definition, legacy_root / "scene",
                                            fps=2, decoder="software", qualify_database=True)
    manifest = run_directed_scene_assessment(archive, archive.parent / "runs/check", model="stub",
                                             batch_size=1, ollama_url=url, project_database=legacy_db)
    legacy_session = load_directed_review_session_from_archive(archive.parent, manifest)
    legacy_path = save_block_draft(legacy_session, build_block_draft(legacy_session, {}, overrides))
    with closing(connect_database(legacy_db)) as db:
        legacy_rev = persist_dsa_editorial(db, archive.parent, manifest.parent, legacy_path)
        result = run_pass2(archive.parent, 1, settings, source_manifest_path=manifest,
                           project_database=legacy_db, editorial_revision_id=legacy_rev)
        assert result.status == "completed"
        _, legacy = compare_pass2_workflow(db, result.output_directory)
    assert [(i["start_pts"], i["end_pts"]) for i in native["intervals"]] == [
        (i["start_pts"], i["end_pts"]) for i in legacy["intervals"]
    ]
    assert [p["exact_method"] for p in native["parity"]] == [p["exact_method"] for p in legacy["parity"]]
    assert expected_edl.splitlines() == ["00:00:00.250 00:00:01.000 0", "00:00:01.250 00:00:01.750 0"]
    assert requests[11:] == requests[4:7]
    with closing(connect_database(target)) as db:
        preview = reconstruct_pass2_preview(db, state["result_id"], generated, tmp_path / "preview.mp4")
        assert preview.path.stat().st_size > 0
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-i", str(preview.path),
                        "-f", "null", "-"], check=True, timeout=60)
        # Remove the exported name by moving this disposable test preview aside.
        preview.path.rename(tmp_path / "previous-preview.mp4")
    with closing(connect_database(target)) as db:
        regenerated = reconstruct_pass2_preview(db, state["result_id"], generated, tmp_path / "preview.mp4")
        assert regenerated.path.stat().st_size > 0
        assert reconstruct_pass2_edl(db, state["result_id"]) == expected_edl
        assert json.loads(export_pass2_editorial_result(db, state["result_id"])) == native


def test_preview_protects_a_destination_changed_during_render(tmp_path, monkeypatch):
    from fractions import Fraction
    from types import SimpleNamespace

    from aeyes.project import pass2_outputs

    source = tmp_path / "movie.mp4"
    source.write_bytes(b"registered source")
    target = tmp_path / "preview.mp4"
    target.write_bytes(b"previous preview")
    monkeypatch.setattr(pass2_outputs, "_load_intervals", lambda *_: (
        {"stream_id": "stream"}, Fraction(0), [(Fraction(1), Fraction(2))],
    ))
    monkeypatch.setattr(pass2_outputs, "verify_pass2_source", lambda *_, **__: (source, source.stat()))

    def render(_source, _intervals, staging, **_kwargs):
        target.write_bytes(b"updated by another process")
        staging.write_bytes(b"staged preview")
        return SimpleNamespace(path=staging)

    monkeypatch.setattr(pass2_outputs, "write_cut_preview", render)
    with pytest.raises(ValueError, match="File changed"):
        reconstruct_pass2_preview(None, "result", source, target, overwrite=True, padding_seconds=0)
    assert target.read_bytes() == b"updated by another process"
    with pytest.raises(ValueError, match="movie source"):
        reconstruct_pass2_preview(None, "result", source, source, overwrite=True, padding_seconds=0)
    assert source.read_bytes() == b"registered source"


def test_native_hardware_pass2_replays_hardware_references_and_reuses_census(
    tmp_path, generated, stub, monkeypatch,
):
    from dataclasses import replace
    from hashlib import sha256

    from aeyes.analysis import directed_scene, pass2_frame_provider
    from aeyes.project import (
        dsa_native,
        dsa_native_pass2,
        dsa_writer,
        frame_recovery,
        pass2_evidence,
    )
    from aeyes.video import d3d11va_occurrences, sampler

    url, requests, _, _, _ = stub
    build = "fixture FFmpeg build"
    census_calls = []
    replay = {"alter": False}

    def census(movie):
        census_calls.append(movie)
        return list(range(0, 2000, 250)), {
            "schema_version": 2, "status": "compatible", "ffmpeg_build": build,
            "source_sampled_sha256": d3d11va_occurrences.fingerprint_file(movie).sampled_sha256,
            "stream_index": 0, "time_base": [1, 1000], "start_pts": 0,
        }

    def hardware_frames(movie, schedule, decoder, **kwargs):
        if decoder == "software":
            yield from sampler.iter_scheduled_frames(movie, schedule, decoder, **kwargs)
            return
        assert decoder == "d3d11va"
        for frame in sampler.iter_scheduled_frames(movie, schedule, "software", **kwargs):
            # Make the hardware image bytes distinctly different from software pixels.
            pixels = frame.image if replay["alter"] else 255 - frame.image
            yield replace(frame, image=pixels)

    def unexpected_software_census(*args, **kwargs):
        pytest.fail("Qualified hardware Pass 2 should reuse the hardware census")

    from aeyes.project import occurrence_index

    for module in (
        d3d11va_occurrences, dsa_native, dsa_writer, frame_recovery, dsa_native_pass2, occurrence_index,
    ):
        monkeypatch.setattr(module, "ffmpeg_build", lambda: build)
    monkeypatch.setattr(dsa_writer, "observe_d3d11va_occurrences", census)
    monkeypatch.setattr(pass2_evidence, "_software_decode_timing", unexpected_software_census)
    for module in (directed_scene, dsa_native, frame_recovery):
        monkeypatch.setattr(module, "iter_scheduled_frames", hardware_frames)

    target = tmp_path / "hardware.aeyes"
    created = create_project_database(target, generated, include_full_sha256=True)
    project = created.project_id
    with closing(connect_database(target)) as db:
        built = occurrence_index.build_occurrence_index(
            db, created.source_revision_id, 0, "d3d11va", operation_id="test-hardware-index",
        )
        assert built["occurrences"] == 8 and len(census_calls) == 1
        assert occurrence_index.build_occurrence_index(
            db, created.source_revision_id, 0, "d3d11va", operation_id="test-hardware-index",
        ) == built
        assert db.execute("SELECT count(*) FROM frame_acquisition").fetchone()[0] == 0
    spec = {**SPEC, "scene": {**SPEC["scene"], "end_seconds": "2"}}
    settings = Pass2RunConfig(
        decoder="software", scdet=ScdetBoundaryConfig(threshold=Decimal(100)),
        vision=BoundaryVisionConfig(base_url=url, model="stub"),
    )
    with closing(connect_database(target)) as db:
        scene = create_native_scene(db, project, spec, decoder="d3d11va", fps=2)
        other = create_native_scene(
            db, project, SPEC, decoder="software", fps=2,
        )
        assert scene != other and len(census_calls) == 1
        run = create_native_run(db, project, scene, model="stub", batch_size=1, ollama_url=url)
        assert execute_native_run(db, project, run) == "completed"
        session = open_native_review(db, target, project, run)
        # CUT blocks on both sides of a protected KEEP, with no trailing KEEP.
        overrides = {frame.frame_key: decision for frame, decision in zip(
            session.frames, ("keep", "cut", "keep", "cut"), strict=True,
        )}
        saved = save_native_block_revision(session, overrides, {}, load_native_review_state(session).version)
        pass2 = create_native_pass2(db, target, project, saved["revision_id"], settings)
        replay["alter"] = True
        for jpeg in (target.with_suffix(".assets") / "frames").glob("*.jpg"):
            jpeg.unlink()
        state = execute_native_pass2(db, target, project, pass2)
        assert "differs from its pinned acquisition" in state["error"]
        assert len(requests) == 4
        assert native_pass2_runs(db, project)[0]["completed_blocks"] == 0

        replay["alter"] = False

        def skip_occurrence(movie, targets, *, decoder):
            for frame in sampler.iter_frames_at_timestamps(movie, targets, decoder=decoder):
                yield replace(frame, pts=frame.pts + 250, timestamp=frame.timestamp + Decimal("0.25"))

        with monkeypatch.context() as failure:
            failure.setattr(pass2_frame_provider, "iter_frames_at_timestamps", skip_occurrence)
            state = execute_native_pass2(db, target, project, pass2)
        assert "differs from the qualified D3D11VA occurrence" in state["error"]
        assert len(requests) == 4
        assert native_pass2_runs(db, project)[0]["completed_blocks"] == 0

        state = execute_native_pass2(db, target, project, pass2)
        assert state.get("result_id"), state
        raw = export_pass2_editorial_result(db, state["result_id"])
        result = json.loads(raw)
        assert result["workflow"]["manifest"]["boundary_processing"]["occurrence_decode_id"] == result["decode_id"]
        assert db.execute("SELECT count(*) FROM pass2_decode_evidence").fetchone()[0] == 1
        assert [(row["start_pts"], row["end_pts"]) for row in result["intervals"]] == [
            (250, 1000), (1250, 1750),
        ]
        assert result["intervals"][1]["end_boundary"]["executable_occurrence"] == 7
        assert len(requests) > 4
        refs = result["workflow"]["blocks"][0]["regenerated_references"]
        assert refs and all(ref["regenerated_sha256"] == ref["original_sha256"] for ref in refs.values())
        assert db.execute("SELECT count(*) FROM artifact WHERE sha256=?", (
            next(iter(refs.values()))["original_sha256"],
        )).fetchone()[0] >= 1
        edl = reconstruct_pass2_edl(db, state["result_id"])
        assert edl.splitlines() == ["00:00:00.250 00:00:01.000 0", "00:00:01.250 00:00:01.750 0"]

    assert {p.name for p in tmp_path.iterdir() if p.is_file()} == {target.name, generated.name}
    with closing(connect_database(target)) as db:
        assert sha256(export_pass2_editorial_result(db, state["result_id"])).digest() == sha256(raw).digest()


def test_occurrence_index_reused_across_scenes_and_pass1_after_reopening(
    tmp_path, generated, monkeypatch,
):
    import os

    from aeyes.project import pass1_native_execution, pass2_evidence, source
    from aeyes.project.occurrence_index import build_occurrence_index
    from aeyes.project.pass1_native import create_native_pass1_scan

    target = tmp_path / "reuse.aeyes"
    created = create_project_database(target, generated, include_full_sha256=True)
    project = created.project_id
    software_decode = pass2_evidence._software_decode_timing
    fingerprint_file = source.fingerprint_file
    actual_provenance = pass2_evidence._software_provenance
    decodes, hashes = [], []

    def decode(*args, **kwargs):
        decodes.append(args[0])
        return software_decode(*args, **kwargs)

    def fingerprint(path, **kwargs):
        if kwargs.get("include_full_sha256"):
            hashes.append(path)
        return fingerprint_file(path, **kwargs)

    monkeypatch.setattr(pass2_evidence, "_software_decode_timing", decode)
    monkeypatch.setattr(pass2_evidence, "fingerprint_file", fingerprint)
    monkeypatch.setattr(source, "fingerprint_file", fingerprint)
    with closing(connect_database(target)) as db:
        built = build_occurrence_index(
            db, created.source_revision_id, 0, "software", operation_id="test-index",
        )
        assert built["occurrences"] == 8
        assert db.execute("SELECT count(*) FROM project_operation").fetchone()[0] == 0
        assert db.execute("SELECT count(*) FROM frame_acquisition").fetchone()[0] == 0
        assert build_occurrence_index(
            db, created.source_revision_id, 0, "software", operation_id="test-index",
        ) == built
        first = create_native_scene(db, project, SPEC, fps=2)
    with closing(connect_database(target)) as db:
        other = create_native_scene(db, project, SPEC, fps=2)
        scan = create_native_pass1_scan(db, project, model="stub", end="1")
        config, = db.execute("SELECT decode_id FROM pass2_decode_evidence").fetchall()
        assert first != other and len(decodes) == 1 and len(hashes) == 0
        # Stop at the first window after qualification to avoid requiring a model.
        def stop(*args, **kwargs):
            raise ValueError("fixture stopped before inference")

        monkeypatch.setattr(pass1_native_execution.Pass1V3WindowProcessor, "process", stop)
        state = pass1_native_execution.execute_native_pass1_scan(db, project, scan)
        assert state["status"] == "interrupted" and len(hashes) == 0
        assert len(decodes) == 1

        with monkeypatch.context() as incompatible:
            incompatible.setattr(pass2_evidence, "_software_provenance", lambda: {
                **actual_provenance(), "pyav_version": "incompatible fixture decoder",
            })
            with pytest.raises(ValueError, match="Pinned occurrence index is incompatible"):
                pass1_native_execution.execute_native_pass1_scan(db, project, scan)
            assert len(decodes) == 1
            assert db.execute("SELECT decode_id FROM pass2_decode_evidence").fetchone()[0] == config[0]

        before = generated.stat()
        with generated.open("r+b") as handle:
            first_byte = handle.read(1)
            handle.seek(0)
            handle.write(bytes([first_byte[0] ^ 1]))
        os.utime(generated, ns=(before.st_atime_ns, before.st_mtime_ns + 2_000_000_000))
        with pytest.raises(ValueError, match="pinned source revision"):
            pass1_native_execution.execute_native_pass1_scan(db, project, scan)
        assert len(decodes) == 1


def test_saved_scene_retries_preparation_and_reuses_relocated_images(tmp_path, generated, stub, monkeypatch):
    from aeyes.project import dsa_native, frame_recovery

    target = tmp_path / "native.aeyes"
    creation = create_project_database(target, generated)
    project = creation.project_id
    scene_spec = {**SPEC, "scene": {**SPEC["scene"], "end_seconds": "00:00:01.750"}}
    with closing(connect_database(target)) as db:
        draft = define_native_scene(db, project, scene_spec, fps=2)
    def unavailable(*_args, **_kwargs):
        raise FileNotFoundError("Fixture source temporarily unavailable")

    with monkeypatch.context() as failure, closing(connect_database(target)) as db:
        failure.setattr(dsa_native, "_source_location", unavailable)
        with pytest.raises(FileNotFoundError):
            prepare_native_scene(db, project, draft)
        [row] = list_project(db, managed_asset_root(db))["scene_preparations"]
        assert row["status"] == "failed"
        assert row["specification"]["scene"]["end_seconds"] == "1.750"
    with closing(connect_database(target)) as db:
        scene = prepare_native_scene(db, project, draft)
        assert prepare_native_scene(db, project, draft) == scene
        root = managed_asset_root(db)
        assert len(list((root / "frames").glob("*.jpg"))) == 4
    moved = tmp_path / "moved"
    moved.mkdir()
    target.rename(moved / target.name)
    root.rename(moved / root.name)
    target = moved / target.name
    actual = frame_recovery.iter_scheduled_frames
    regenerated = []

    def count_frames(*args, **kwargs):
        regenerated.append(args[1])
        yield from actual(*args, **kwargs)

    def unexpected_decode(*args, **kwargs):
        raise AssertionError("A cache hit must use the original JPEG")

    monkeypatch.setattr(dsa_native, "iter_scheduled_frames", unexpected_decode)
    monkeypatch.setattr(frame_recovery, "iter_scheduled_frames", count_frames)
    with closing(connect_database(target)) as db:
        run = create_native_run(db, project, scene, model="stub", batch_size=2, ollama_url=stub[0])
        assert execute_native_run(db, project, run) == "completed"
        root = managed_asset_root(db)
        relinked = moved / "relinked"
        root.rename(relinked)
        relink_asset_root(db, relinked)
        session = open_native_review(db, target, project, run)
    with ReviewSourceVerifier() as verifier:
        image = regenerate_native_review_image(session, session.frames[-1], verifier)
        assert image.matches_original and not regenerated
        first = next((relinked / "frames").glob(f"*-{image.sha256}.jpg"))
        first.unlink()
        image = regenerate_native_review_image(session, session.frames[-1], verifier)
        assert image.matches_original and len(regenerated) == 1 and first.is_file()
        assert regenerated[0].time_range.start == Decimal("0.5")
        regenerate_native_review_image(session, session.frames[-1], verifier)
        assert len(regenerated) == 1
        first.write_bytes(b"corrupt fixture JPEG")
        assert regenerate_native_review_image(session, session.frames[-1], verifier).matches_original
        assert first.read_bytes() == b"corrupt fixture JPEG"
        assert len(regenerated) == 2
        regenerate_native_review_image(session, session.frames[-1], verifier)
        assert len(regenerated) == 2


@pytest.mark.parametrize("historical", [False, True])
def test_native_dsa_cancellation_keeps_committed_inference(tmp_path, generated, stub, historical):
    url, requests, _, replies, _ = stub
    target = tmp_path / "native.aeyes"
    project, run = _create_run(target, generated, url)
    entered, release = Event(), Event()

    def finish_current():
        entered.set()
        assert release.wait(20)
        return True

    replies.extend([True, finish_current])

    def execute():
        with closing(connect_database(target)) as db:
            return execute_native_run(db, project, run)

    with ThreadPoolExecutor() as executor:
        task = executor.submit(execute)
        try:
            assert entered.wait(20)
            with closing(connect_database(target)) as db:
                request_cancellation(db, run)
        finally:
            release.set()
        assert task.result(timeout=20) == "cancelled"
    with closing(connect_database(target)) as db:
        [scene] = list_project(db, managed_asset_root(db))["directed_scenes"]
        [row] = scene["runs"]
        assert row["status"] == "interrupted"
        assert row["coverage"] == {"completed": 2, "pending": 1}
        if historical:
            # Older releases recorded the same cancelled checkpoint as terminal.
            with db:
                db.execute("""
                    UPDATE model_run SET status='cancelled',completed_at='2025-01-01T00:00:00Z'
                    WHERE model_run_id=?
                """, (run,))
            with pytest.raises(sqlite3.IntegrityError, match="terminal model run|invalid model run"):
                db.execute("UPDATE model_run SET status='running',completed_at=NULL WHERE model_run_id=?", (run,))
            db.rollback()
        before = db.execute("""
            SELECT invocation_id FROM model_invocation
            WHERE model_run_id=? AND status='completed' ORDER BY attempt_number
        """, (run,)).fetchall()
    assert len(requests) == 2
    with closing(connect_database(target)) as db:
        assert execute_native_run(db, project, run) == "completed"
        after = db.execute("""
            SELECT invocation_id FROM model_invocation
            WHERE model_run_id=? AND status='completed' ORDER BY attempt_number
        """, (run,)).fetchall()
        assert after[:2] == before
    with closing(connect_database(target)) as db:
        assert db.execute("SELECT status FROM dsa_request WHERE dsa_request_id=?", (run,)).fetchone()[0] == "completed"
    assert len(requests) == 3


def test_cancelled_scene_preparation_reuses_qualified_index(tmp_path, generated, monkeypatch):
    from aeyes.analysis import directed_scene
    from aeyes.project.progress import NativeOperationCancelled

    target = tmp_path / "native.aeyes"
    project = create_project_database(target, generated).project_id
    with closing(connect_database(target)) as db:
        draft = define_native_scene(db, project, SPEC, fps=2)

    begun, release = Event(), Event()
    original = directed_scene.iter_scheduled_frames

    def stop_after_extraction_starts(*args, **kwargs):
        begun.set()
        assert release.wait(20)
        yield from original(*args, **kwargs)

    def prepare():
        with closing(connect_database(target)) as db:
            return prepare_native_scene(db, project, draft)

    with monkeypatch.context() as pause, ThreadPoolExecutor() as executor:
        pause.setattr(directed_scene, "iter_scheduled_frames", stop_after_extraction_starts)
        future = executor.submit(prepare)
        try:
            assert begun.wait(20)
            with closing(connect_database(target)) as db:
                request_cancellation(db, draft)
                [identity] = db.execute("SELECT decode_id FROM pass2_decode_evidence").fetchone()
        finally:
            release.set()
        with pytest.raises(NativeOperationCancelled):
            future.result(timeout=20)
    with closing(connect_database(target)) as db:
        [row] = list_project(db, managed_asset_root(db))["scene_preparations"]
        assert row["status"] == "cancelled"
        prepare_native_scene(db, project, draft)
        [index] = list_project(db, managed_asset_root(db))["occurrence_indexes"]
        assert index["decode_id"] == identity


def test_movie_edl_native_scenes(tmp_path, generated, stub):
    from aeyes.main import main
    from aeyes.project.dashboard_trash import dashboard_catalog
    from aeyes.project.dsa_native import revise_native_scene
    from aeyes.project.dsa_native_review import apply_native_review
    from aeyes.project.movie_composition import movie_action
    from aeyes.project.native_exports import record_export
    from aeyes.project.snapshots import snapshot_image

    url, requests, *_ = stub
    target = tmp_path / "movie.aeyes"
    creation = create_project_database(target, generated, include_full_sha256=True)
    project = creation.project_id
    assets = tmp_path / "movie.assets"
    assets.mkdir(exist_ok=True)
    settings = Pass2RunConfig(
        decoder="software", scdet=ScdetBoundaryConfig(threshold=Decimal(1000)),
        vision=BoundaryVisionConfig(base_url=url, model="stub"),
    )

    def action(name, **kwargs):
        return movie_action(db, assets, {"action": name, "source": creation.source_revision_id, **kwargs})

    def finish(session, keep):
        overrides = {session.frames[i].frame_key: "keep" for i in keep}
        saved = save_native_block_revision(session, overrides, {},
                                           load_native_review_state(session).version)
        job = create_native_pass2(db, target, project, saved["revision_id"], settings)
        return job, execute_native_pass2(db, target, project, job)["result_id"]

    with closing(connect_database(target)) as db:
        ids = []
        for title in ("North", "South"):
            spec = {**SPEC, "scene": {**SPEC["scene"], "id": title.lower(), "title": title, "end_seconds": "2"}}
            scene = create_native_scene(db, project, spec, fps=2)
            run = create_native_run(db, project, scene, model="stub", batch_size=1, ollama_url=url)
            assert execute_native_run(db, project, run) == "completed"
            session = open_native_review(db, target, project, run)
            job, result = finish(session, [0, 2])
            ids.append(result)
        assert len(action("open")["groups"]) == 2
        language = tmp_path / "language.edl"
        language.write_bytes(b"0.1 1.9 1\r\n")
        with pytest.raises(ValueError, match="Confirm"):
            action("import", path=str(language))
        item = action("import", path=str(language), associate=True)
        assert action("import", path=str(language), associate=True) == item
        draft = {"results": ids, "imports": [item["digest"]]}
        set_trashed(db, assets, project, "pass2", job, trashed=True)
        with pytest.raises(ValueError, match="unavailable"):
            action("save", **draft)
        set_trashed(db, assets, project, "pass2", job, trashed=False)
        saved = action("save", **draft)
        # Simulate a stale Trash entry from an older client. The database pin still wins.
        db.execute("INSERT INTO dashboard_trash VALUES (?, 'pass2', ?, 'stale')", (project, job))
        db.commit()
        assert dashboard_catalog(db, assets)["trash_purge_details"][job]["movie_revisions"] == [saved["revision"]]
        with pytest.raises(OperationConflictError, match=f"Movie EDL revisions {saved['revision']}"):
            purge_trash_item(db, project, "pass2", job, confirmed=True)
        set_trashed(db, assets, project, "pass2", job, trashed=False)
        assert [r[:3] for r in saved["entries"]] == [
            [100, 250, 1], [250, 1000, 0], [1000, 1250, 1], [1250, 1750, 0], [1750, 1900, 1]]
        assert len(saved["entries"][1][3]) == 2
        for kind, key in (("scene", scene), ("dsa", run), ("pass2", job)):
            with pytest.raises(ValueError, match="Movie EDL"):
                set_trashed(db, assets, project, kind, key, trashed=True)
        session = open_native_review(db, target, project, run)
        _, newer = finish(session, [0, 1, 2, 3])
        with pytest.raises(ValueError, match="alternative"):
            action("save", results=[*ids, newer], imports=[])
        second = action("save", results=[ids[0], newer], imports=draft["imports"])
        assert second["revision"] != saved["revision"]
        assert len(second["entries"][1][3]) == 1
        prep = next(row["preparation_id"] for row in dashboard_catalog(db, assets)["directed_scenes"]
                    if row["scene_id"] == scene)
        revised = revise_native_scene(db, project, prep, "0", "1.5")
        groups = action("open")["groups"]
        assert len(groups) == 2 and any(g.get("unfinished") for g in groups)
        updated = prepare_native_scene(db, project, revised)
        next_run = create_native_run(db, project, updated, model="stub", batch_size=1, ollama_url=url)
        assert execute_native_run(db, project, next_run) == "completed"
        _, alternative = finish(open_native_review(db, target, project, next_run), [0, 1, 2])
        with pytest.raises(ValueError, match="alternative"):
            action("preview", results=[ids[1], alternative], imports=[])
        session = open_native_review(db, target, project, run)
        previous_review = load_native_review_state(session)
        apply_native_review(session, {session.frames[0].frame_key: "CLEAR"}, previous_review.version)
        reviews = load_native_review_state(session).decisions
        assert reviews
        count = len(requests)

        media_preview = assets / "retained-preview.mp4"
        media_preview.write_bytes(b"fixture preview bytes")
        for _ in range(2):
            record_export(db, ids[0], "preview", media_preview, assets)
        database_history = {
            table: db.execute(f"SELECT * FROM {table} ORDER BY rowid").fetchall()
            for table in ("human_assessment", "model_assessment", "block_builder_revision",
                          "pass2_editorial_result", "movie_revision", "movie_import", "artifact")
        }
        acquisition = load_native_review_state(session).frames[session.frames[0].frame_key][1]
        assert snapshot_image(db, "fixture", acquisition) is not None

    # Use the live dashboard storage, cleanup and backup endpoints.
    with create_project_server(target) as dashboard:
        host, token = dashboard.dashboard_url.split("/?token=")
        thread = Thread(target=dashboard.serve_forever, daemon=True)
        thread.start()
        try:
            assert _action(host, "invalid", "/api/project-storage")[0] == 403
            status, storage, _ = _action(host, token, "/api/project-storage")
            assert status == 200 and storage["asset_availability"] == "present"
            assert storage["database_bytes"] == target.stat().st_size
            assert storage["preview_bytes"] == media_preview.stat().st_size
            assert storage["snapshot_files"] > 0
            assert storage["total_bytes"] == sum(storage[k] for k in (
                "database_bytes", "preview_bytes", "snapshot_bytes", "export_bytes", "worker_bytes",
            ))
            delete_url = "/api/project-storage/delete-snapshots"
            payload = {"asset_root": str(assets)}
            assert _action(host, token, delete_url, method="POST", body=payload)[0] == 400
            status, removed, _ = _action(host, token, delete_url, method="POST",
                                          body={**payload, "confirmed": True})
            assert status == 200 and removed == {
                "deleted_files": storage["snapshot_files"], "deleted_bytes": storage["snapshot_bytes"],
                "skipped_files": 0,
            }
            status, updated, _ = _action(host, token, "/api/project-storage")
            assert status == 200 and updated["snapshot_bytes"] == updated["snapshot_files"] == 0
            assert updated["preview_bytes"] == storage["preview_bytes"]
            with closing(connect_database(target)) as db:
                for table, rows in database_history.items():
                    assert db.execute(f"SELECT * FROM {table} ORDER BY rowid").fetchall() == rows
                assert snapshot_image(db, "fixture", acquisition) is None

            def review(group):
                reply, plan, _ = _action(host, token, f"/api/project-storage/review-outputs?group={group}")
                assert reply == 200
                return plan

            def cleanup(group, plan, **options):
                return _action(host, token, "/api/project-storage/delete-outputs", method="POST", body={
                    "group": group, "review_key": plan["review_key"], "confirmed": True, **options,
                })[:2]

            preview_path = assets / "verified-preview.mp4"
            exact_path = assets / "exact.json"
            for kind, destination in (("preview", preview_path), ("exact", exact_path)):
                status, _, _ = _action(host, token, "/api/export", method="POST", body={
                    "kind": kind, "id": ids[0], "output": str(destination),
                })
                assert status == 201
            with closing(connect_database(target)) as db:
                assert db.execute("SELECT count(*) FROM dashboard_export_digest").fetchone()[0] == 2
                worker_lock_paths = list(target.with_name(f".{target.name}-workers").glob("*.lock"))
                assert worker_lock_paths
                preview_copy = assets / "movie-copy.edl"
                assert action("export", revision=saved["revision"], output=str(preview_copy), half_open=True)
                # This tracked copy is now an imported input and is protected from cleanup.
                action("import", path=str(preview_copy), associate=True)
            unknown = assets / "untracked.mp4"
            unknown.write_bytes(b"personal file")
            plans = review("previews")
            assert {Path(item["path"]).name: item["older_preview"] for item in plans["files"]} == {
                media_preview.name: True, preview_path.name: False,
            }
            # Approval is bound to the reviewed file identities, including older receipts.
            media_preview.write_bytes(b"legacy preview changed")
            assert cleanup("previews", plans, include_older=True)[0] == 409
            assert media_preview.is_file() and preview_path.is_file()
            good = preview_path.read_bytes()
            preview_path.write_bytes(b"new unverified bytes")
            assert cleanup("previews", review("previews"), include_older=True) == (200, {
                "deleted_files": 1, "deleted_bytes": len(b"legacy preview changed"), "skipped_files": 1,
            })
            assert preview_path.read_bytes() == b"new unverified bytes"
            assert not media_preview.exists()
            preview_path.write_bytes(good)
            assert cleanup("previews", review("previews"))[1]["deleted_files"] == 1
            assert not preview_path.exists() and unknown.is_file()
            assert [Path(file["path"]).name for file in review("exports")["files"]] == [exact_path.name]
            assert cleanup("exports", review("exports"))[1]["deleted_files"] == 1
            assert not exact_path.exists() and preview_copy.is_file()
            assert all(path.exists() for path in worker_lock_paths)

            status, suggestion, _ = _action(host, token, "/api/backup-destination")
            assert status == 200 and Path(suggestion["path"]).name.startswith("movie-backup-")
            payload = {"path": suggestion["path"], "project_id": project}
            status, result, _ = _action(host, token, "/api/backup", method="POST", body=payload)
            assert status == 201 and result == payload
            before = Path(result["path"]).read_bytes()
            assert _action(host, token, "/api/backup", method="POST", body=payload)[0] == 400
            assert Path(result["path"]).read_bytes() == before
        finally:
            dashboard.shutdown()
            thread.join()

    target.rename(tmp_path / "original-offline.aeyes")
    restored = tmp_path / "restored"
    restored.mkdir()
    target = restored / "restored.aeyes"
    assert main(["project", "restore", payload["path"], str(target)]) == 0
    assets = restored / "restored.assets"
    assert not assets.exists()
    with closing(connect_database(target)) as db:
        reopened = open_native_review(db, target, project, run)
        assert load_native_review_state(reopened).decisions == reviews
        assert dashboard_catalog(db, assets)["asset_root_availability"] == "missing"
    language.rename(tmp_path / "moved.txt")
    generated.rename(tmp_path / "offline.mkv")
    with create_project_server(target) as dashboard:
        host, token = dashboard.dashboard_url.split("/?token=")
        thread = Thread(target=dashboard.serve_forever, daemon=True)
        thread.start()
        try:
            status, catalog, _ = _action(host, token, "/api/project")
            assert status == 200 and catalog["project"]["project_id"] == project
            assert catalog["asset_root_availability"] == "missing"
        finally:
            dashboard.shutdown()
            thread.join()
    # EDL inspection and regeneration need neither the original media nor imported files.
    with closing(connect_database(target)) as db:
        revision = saved.pop("revision")
        assert action("inspect", revision=revision) == saved
        with pytest.raises(ValueError):
            action("inspect", revision=revision, source="other")
        output = generated.with_suffix(".edl")
        output.write_bytes(b"0 1 1")
        args = {"revision": revision, "output": str(output), "half_open": True}
        with pytest.raises(ValueError, match="touching"):
            action("export", **{**args, "half_open": False})
        confirm = action("export", **args)
        assert not confirm["included"] and output.read_bytes() == b"0 1 1"
        output.write_bytes(b"0 2 1")
        changed = action("export", **args, replace_digest=confirm["confirm"])
        assert changed["confirm"] != confirm["confirm"]
        action("export", **args, replace_digest=changed["confirm"])
        expected = (b"00:00:00.100 00:00:00.250 1\n00:00:00.250 00:00:01.000 0\n"
                    b"00:00:01.000 00:00:01.250 1\n00:00:01.250 00:00:01.750 0\n"
                    b"00:00:01.750 00:00:01.900 1\n")
        assert output.read_bytes() == expected
        imported = action("import", path=str(output), associate=True)
        again = action("preview", results=ids, imports=[*draft["imports"], imported["digest"]])
        assert [r[:3] for r in again["entries"]] == [r[:3] for r in saved["entries"]]
        output.rename(tmp_path / "old.edl")
        action("export", **args)
        assert output.read_bytes() == expected
        assert any(row.get("revision") == revision for row in dashboard_catalog(db, assets)["exports"])
        assert len(requests) == count


def test_movie_import_only_and_distinct_encodes(tmp_path, generated):
    from sqlite3 import IntegrityError

    from aeyes.project.creation import register_source_media
    from aeyes.project.dashboard_trash import dashboard_catalog
    from aeyes.project.movie_composition import movie_action

    project = tmp_path / "original.aeyes"
    assets = tmp_path / "original.assets"
    assets.mkdir()
    source = create_project_database(project, generated).source_revision_id
    original = tmp_path / "words.edl"
    raw = b"## names\r\n0.125001 1.1 1\r\n"
    original.write_bytes(raw)

    def action(name, **kwargs):
        return movie_action(db, assets, {"action": name, "source": source, **kwargs})

    with closing(connect_database(project)) as db:
        assert not action("open")["revisions"]
        item = action("import", path=str(original), associate=True)
        assert db.execute("SELECT raw FROM movie_import").fetchone()[0] == raw
        with pytest.raises(IntegrityError, match="Immutable"):
            db.execute("UPDATE movie_import SET raw=X'00'")
        db.rollback()
        selection = {"results": [], "imports": [item["digest"]]}
        revision = action("save", **selection)["revision"]
        with pytest.raises(ValueError, match="Preserve"):
            action("export", revision=revision, output=str(original))
        assert original.read_bytes() == raw
        duplicate = tmp_path / "also-words.edl"
        duplicate.write_bytes(raw)
        assert action("import", path=str(duplicate), associate=True) == item
        assert len(action("open")["imports"]) == 1
        with pytest.raises(ValueError, match="Preserve"):
            action("export", revision=revision, output=str(duplicate))
        output = assets / "test.edl"
        action("export", revision=revision, output=str(output))
        assert output.read_bytes() == b"00:00:00.125 00:00:01.100 1\n"
        other = tmp_path / "short.mkv"
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-i", str(generated),
                        "-frames:v", "6", "-c:v", "ffv1", str(other)], timeout=30, check=True)
        second = register_source_media(db, other).source_revision_id
        assert second != source
        with pytest.raises(ValueError, match="source revision"):
            action("preview", source=second, **selection)
        with pytest.raises(ValueError, match="unavailable"):
            action("inspect", source=second, revision=revision)
        assert not action("open", source=second)["imports"]
    assets = assets.rename(tmp_path / "new-assets")
    with closing(connect_database(project)) as db:
        [product] = dashboard_catalog(db, assets)["exports"]
        assert Path(product["path"]) == assets / output.name
        assert action("inspect", revision=revision)["entries"][0][:3] == [125, 1100, 1]


def test_project_snapshot_shared_bytes_and_old_scoped_copies(tmp_path, generated):
    from hashlib import sha256

    from aeyes.project.frame_cache import save_frame
    from aeyes.project.native_worker import native_operation_lock
    from aeyes.project.snapshots import snapshot_image
    from aeyes.project.storage import delete_project_snapshots, project_storage

    # Distinct frame IDs with identical pixels share one prepared cache file.
    movie = tmp_path / "constant.mkv"
    subprocess.run([
        "ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i", "color=black:size=64x48:rate=4",
        "-frames:v", "8", "-c:v", "ffv1", str(movie),
    ], check=True, timeout=30)
    target = tmp_path / "constant.aeyes"
    project = create_project_database(target, movie).project_id
    with closing(connect_database(target)) as db:
        create_native_scene(db, project, SPEC, fps=2)
        create_native_scene(db, project, SPEC, fps=2)
        rows = db.execute("""
            SELECT a.frame_id,a.acquisition_id,t.relative_path FROM frame_acquisition a
            JOIN artifact t USING(artifact_id) ORDER BY a.actual_pts
        """).fetchall()
        assert len(rows) == 6 and len({r["relative_path"] for r in rows}) == 1
        root = managed_asset_root(db)
        prepared = root / rows[0]["relative_path"]
        raw = prepared.read_bytes()
        first, same, *others = [r["acquisition_id"] for r in rows]
        scope = "dsa-review:old-run"
        namespace = f"display:{scope}:{first}"
        save_frame(root, namespace, raw)
        legacy = root / frame_locator(namespace, sha256(raw).hexdigest())
        db.execute("CREATE TABLE review_snapshot(scope TEXT,acquisition_id TEXT,digest TEXT,decoder TEXT)")
        db.execute("INSERT INTO review_snapshot VALUES (?,?,?,'software')", (scope, first, sha256(raw).hexdigest()))
        db.commit()
        moved = prepared.rename(tmp_path / "original.jpg")
        assert snapshot_image(db, "dsa-blocks:other", same).payload == raw
        moved.rename(prepared)
        assert update_snapshots(db, scope, [first, same], "delete") == {"changed": 1}
        assert not legacy.exists() and prepared.exists()
        assert snapshot_image(db, scope, same) is None
        assert snapshot_image(db, scope, others[0]).payload == raw
    with closing(connect_database(target)) as db:
        assert snapshot_image(db, "dashboard-findings", first) is None
        assert update_snapshots(db, scope, others, "delete") == {"changed": 2}
        assert not prepared.exists()
        events = []
        assert update_snapshots(db, scope, [same, first], "regenerate", decoder="software",
                                progress=events.append) == {"changed": 1}
        assert events[-1]["ids"] == [same, first]
        assert prepared.read_bytes() == raw
        assert snapshot_image(db, "dsa-blocks:other", first).payload == raw
        assert snapshot_image(db, scope, others[0]) is None

        save_frame(root, namespace, raw)
        db.execute("INSERT INTO review_snapshot VALUES (?,?,?,'software')", (scope, first, sha256(raw).hexdigest()))
        orphan = b"registered reusable cache"
        source = db.execute("SELECT source_revision_id FROM source_media_revision").fetchone()[0]
        orphan_path = frame_locator(source, sha256(orphan).hexdigest())
        save_frame(root, source, orphan)
        db.execute("""INSERT INTO artifact(artifact_id,project_id,source_revision_id,role,relative_path,sha256)
                      VALUES ('retained',?,?,'dsa_frame',?,?)""",
                   (project, source, orphan_path, sha256(orphan).hexdigest()))
        db.commit()
        unknown = root / "frames" / "unknown.jpg"
        unknown.write_bytes(b"keep")
        recovered = prepared.with_name("recovered-" + prepared.name)
        recovered.write_bytes(b"replacement does not match its registered digest")
        tally = project_storage(db)
        assert tally["snapshot_files"] == 4
        assert tally["snapshot_bytes"] == len(raw) * 2 + len(orphan) + recovered.stat().st_size
        with (native_operation_lock(db, "project-frame-snapshots"),
              pytest.raises(OperationConflictError, match="already running")):
            delete_project_snapshots(db, str(root), confirmed=True)
        with pytest.raises(OperationConflictError, match="assets moved"):
            delete_project_snapshots(db, str(tmp_path / "elsewhere"), confirmed=True)
        assert delete_project_snapshots(db, str(root), confirmed=True) == {
            "deleted_files": 3, "deleted_bytes": len(raw) * 2 + len(orphan), "skipped_files": 1,
        }
        assert not prepared.exists() and not legacy.exists() and not (root / orphan_path).exists()
        assert recovered.read_bytes().startswith(b"replacement")
        assert unknown.read_bytes() == b"keep"
        assert project_storage(db)["snapshot_files"] == 1
        recovered.write_bytes(raw)
        assert delete_project_snapshots(db, str(root), confirmed=True)["deleted_files"] == 1
        assert snapshot_image(db, scope, first) is None
        assert delete_project_snapshots(db, str(root), confirmed=True)["deleted_files"] == 0
        assert update_snapshots(db, scope, [first], "regenerate", decoder="software") == {"changed": 1}
        assert snapshot_image(db, scope, first).payload == raw



def test_prompt_revision_reuses_acquisition_and_decodes_only_missing_image(tmp_path, generated, monkeypatch):
    from aeyes.project import dsa_native as native

    target = tmp_path / "revisions.aeyes"
    created = create_project_database(target, generated)
    with closing(connect_database(target)) as db:
        prep = define_native_scene(db, created.project_id, SPEC, fps=2, occurrence_decoder="software")
        scene = prepare_native_scene(db, created.project_id, prep)
        _, archive, bindings = native._load_scene(db, created.project_id, scene)
        changed = {"title": "New title", "description": "New description"}
        filters = {"instructions": "Different instruction"}
        options = (created.project_id, prep, SPEC["scene"]["start_seconds"], SPEC["scene"]["end_seconds"])
        def unexpected(*args, **kwargs):
            pytest.fail("A compatible revision must not acquire a new frame schedule")
        monkeypatch.setattr(native, "acquire_directed_scene", unexpected)
        replay = native.iter_scheduled_frames
        targets = []
        def record_replay(media, schedule, decoder, **kwargs):
            targets.extend(schedule.targets)
            return replay(media, schedule, decoder, **kwargs)
        monkeypatch.setattr(native, "iter_scheduled_frames", record_replay)

        revision = native.revise_native_scene(db, *options, scene_fields=changed, filter_fields=filters)
        revised_scene = prepare_native_scene(db, created.project_id, revision)
        _, revised, new_bindings = native._load_scene(db, created.project_id, revised_scene)
        assert not targets
        assert revised["reused_acquisition_from"] == scene
        assert revised["frames"] == archive["frames"] and revised["decode_id"] == archive["decode_id"]
        assert all(new_bindings[key][0] == old[0] and new_bindings[key][1] != old[1]
                   for key, old in bindings.items())
        first = archive["frames"][0]
        root = managed_asset_root(db)
        image = root / frame_locator(created.source_revision_id, first["image_sha256"])
        raw = image.read_bytes()
        image.rename(tmp_path / "missing.jpg")
        next_revision = native.revise_native_scene(db, *options, scene_fields={"title": "Another revision"})
        prepare_native_scene(db, created.project_id, next_revision)
        assert targets == list(native.dsa_schedule(archive).targets[:1])
        assert image.read_bytes() == raw
        assert native._load_scene(db, created.project_id, scene)[1] == archive


def _mkv_with_default_audio(source, target, *, second_default=False):
    disposition = ("0", "default") if second_default else ("default", "0")
    command = ["ffmpeg", "-nostdin", "-v", "error", "-i", str(source)]
    if second_default:
        # Permit sized header changes as well as an in-place default flag edit.
        command += ["-map", "0", "-c", "copy", "-reserve_index_space", "4096"]
    else:
        command += [
            "-f", "lavfi", "-i", "anullsrc=r=8000:cl=mono",
            "-f", "lavfi", "-i", "anullsrc=r=16000:cl=mono",
            "-map", "0:v", "-map", "1:a", "-map", "2:a",
            "-c:v", "copy", "-c:a", "pcm_s16le", "-t", "2",
        ]
    subprocess.run(command + [
        "-disposition:a:0", disposition[0], "-disposition:a:1", disposition[1], str(target),
    ], check=True, timeout=60)


def _mkv_video_packets(path):
    return json.loads(subprocess.check_output([
        "ffprobe", "-v", "error", "-select_streams", "v:0", "-show_packets",
        "-show_data_hash", "SHA256", "-show_entries", "packet=pts,dts,duration,data_hash",
        "-of", "json", str(path),
    ], timeout=60))


@pytest.mark.parametrize("relocating", [False, True])
def test_accept_mkv_audio_default_change_preserves_native_work(tmp_path, generated, stub, monkeypatch, relocating):
    from aeyes.project import pass1_native_execution, pass2_evidence, source
    from aeyes.project.dsa_native_review import apply_native_review
    from aeyes.project.frame_recovery import regenerate_frame_image
    from aeyes.project.movie_composition import movie_action
    from aeyes.project.pass1_native import create_native_pass1_scan
    from aeyes.project.verification import verify_database
    from aeyes.video.probe import probe_media

    movie, edited = tmp_path / "film.mkv", tmp_path / "headers-edited.mkv"
    _mkv_with_default_audio(generated, movie)
    _mkv_with_default_audio(movie, edited, second_default=True)
    assert movie.stat().st_size != edited.stat().st_size
    assert _mkv_video_packets(movie) == _mkv_video_packets(edited)
    assert [track.default for track in probe_media(movie).audio_streams] == [True, False]
    assert [track.default for track in probe_media(edited).audio_streams] == [False, True]

    url, _, _, _, models = stub
    models.append({"name": "pass1:latest", "digest": "sha256:pass1-stub"})
    target = tmp_path / "movie.aeyes"
    created = create_project_database(target, movie, include_full_sha256=True)
    project, sid = created.project_id, created.source_revision_id
    stream_id, = created.video_stream_ids
    settings = Pass2RunConfig(
        decoder="software", scdet=ScdetBoundaryConfig(threshold=Decimal(100)),
        vision=BoundaryVisionConfig(base_url=url, model="stub"),
    )
    spec = {**SPEC, "scene": {**SPEC["scene"], "end_seconds": "2"}}

    def composition(db, name, **kwargs):
        return movie_action(db, managed_asset_root(db), {"action": name, "source": sid, **kwargs})

    with closing(connect_database(target)) as db:
        scene = create_native_scene(db, project, spec, fps=2)
        assessment = create_native_run(db, project, scene, model="stub", batch_size=1, ollama_url=url)
        pending = create_native_run(db, project, scene, model="stub", batch_size=2, ollama_url=url)
        assert execute_native_run(db, project, assessment) == "completed"
        session = open_native_review(db, target, project, assessment)
        apply_native_review(session, {session.frames[0].frame_key: "CLEAR"},
                            load_native_review_state(session).version)
        overrides = {session.frames[i].frame_key: "keep" for i in (0, 2)}
        revision = save_native_block_revision(
            session, overrides, {}, load_native_review_state(session).version,
        )["revision_id"]
        job = create_native_pass2(db, target, project, revision, settings)
        result = execute_native_pass2(db, target, project, job)["result_id"]
        saved = composition(db, "save", results=[result], imports=[])
        expected = export_pass2_editorial_result(db, result)
        index = db.execute("SELECT decode_id FROM pass2_decode_evidence").fetchone()[0]
        acquisition, = db.execute("SELECT acquisition_id FROM frame_acquisition LIMIT 1").fetchone()
        tables = ("source_media_revision", "video_stream", "pass2_decode_evidence",
                  "frame_acquisition", "model_run", "human_assessment", "block_builder_revision")
        images = {p: p.read_bytes() for p in managed_asset_root(db).rglob("*.jpg")}
        assert images
        scan = create_native_pass1_scan(db, project, model="pass1", end="1", ollama_url=url)
        queued_pass2 = create_native_pass2(db, target, project, revision, settings)

    original_path = movie
    if relocating:
        movie.rename(tmp_path / "original.mkv")
        movie = edited
    else:
        edited.replace(movie)
    selection = {"id": sid, **({"path": str(movie)} if relocating else {})}
    fingerprint_file = source.fingerprint_file

    def bounded_fingerprint(*args, **kwargs):
        assert not kwargs.get("include_full_sha256")
        return fingerprint_file(*args, **kwargs)

    def no_reindex(*args, **kwargs):
        pytest.fail("the accepted audio edit should reuse the existing occurrence index")

    with monkeypatch.context() as bounded:
        bounded.setattr(source, "fingerprint_file", bounded_fingerprint)
        bounded.setattr(pass2_evidence, "fingerprint_file", bounded_fingerprint)
        bounded.setattr(pass2_evidence, "_software_decode_timing", no_reindex)
        with closing(connect_database(target)) as db:
            if not relocating:
                with pytest.raises(source.SourceSnapshotMismatchError):
                    execute_native_run(db, project, pending)
                with pytest.raises(source.SourceSnapshotMismatchError):
                    regenerate_frame_image(db, acquisition)
                assert list_project(db, managed_asset_root(db))["sources"][0]["locations"][0]["snapshot_changed"]
            history = {
                table: db.execute(f"SELECT * FROM {table} ORDER BY rowid").fetchall() for table in tables
            }

        # Confirm via the authenticated dashboard endpoints and restart by reopening SQLite.
        with create_project_server(target) as server:
            host, token = server.dashboard_url.split("/?token=")
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                def call(path, body):
                    status, payload, _ = _action(host, token, "/api/" + path, method="POST", body=body)
                    return status, payload

                if relocating:
                    status, failure = call("relocate", selection)
                    assert status == 409 and failure["review_source_changes"]
                    with closing(connect_database(target)) as db:
                        assert db.execute("SELECT path FROM source_media_location WHERE is_current=1").fetchone()[0] == str(original_path)
                else:
                    status, failure = call("regenerate", {"id": acquisition})
                    assert status == 409 and failure["source_revision_id"] == sid
                status, inspection = call("source-changes", selection)
                assert status == 200 and inspection["compatible"]
                assert inspection["relocating"] is relocating
                assert inspection["default_audio_streams"] == [2]
                assert {"File size (bytes)", "Sampled SHA-256"} <= {
                    row["field"] for row in inspection["differences"]
                }
                body = {**selection, "inspection": inspection["inspection"]}
                assert call("accept-source-changes", body)[0] == 400
                before = movie.stat()
                os.utime(movie, ns=(before.st_atime_ns, before.st_mtime_ns + 2_000_000_000))
                assert call("accept-source-changes", {**body, "confirmed": True})[0] == 400
                status, inspection = call("source-changes", selection)
                assert status == 200
                body["inspection"] = inspection["inspection"]
                status, accepted = call("accept-source-changes", {**body, "confirmed": True})
                assert status == 200 and accepted["verification"] == "user-asserted-compatible"
            finally:
                server.shutdown()
                thread.join()

        with closing(connect_database(target)) as db:
            for table, rows in history.items():
                assert db.execute(f"SELECT * FROM {table} ORDER BY rowid").fetchall() == rows
            assert all(path.read_bytes() == payload for path, payload in images.items())
            assert export_pass2_editorial_result(db, result) == expected
            assert composition(db, "inspect", revision=saved["revision"])["entries"] == saved["entries"]
            catalog = list_project(db, managed_asset_root(db))
            location = catalog["sources"][0]["locations"][0]
            assert location["is_current"] and location["path"] == str(movie)
            if relocating:
                old = catalog["sources"][0]["locations"][1]
                assert not old["is_current"] and old["path"] == str(original_path)
                assert db.execute("SELECT count(*) FROM source_location_snapshot").fetchone()[0] == 1
            assert not location["snapshot_changed"]
            assert location["source_acceptance"]["id"] == accepted["acceptance_id"]
            assert pass2_evidence.observe_pass2_decode(db, stream_id, movie) == index
            assert regenerate_frame_image(db, acquisition).matches_original
            assert execute_native_run(db, project, pending) == "completed"
            assert create_native_scene(db, project, spec, fps=2)
            assert execute_native_pass2(db, target, project, queued_pass2)["result_id"]
            assert pass1_native_execution.execute_native_pass1_scan(db, project, scan)["status"] == "completed"
            assert reconstruct_pass2_edl(db, result)
            assert reconstruct_pass2_preview(db, result, movie, tmp_path / "preview.mp4").path.is_file()
            assert composition(
                db, "export", revision=saved["revision"], output=str(tmp_path / "movie.edl"), half_open=True,
            )["path"] == str(tmp_path / "movie.edl")
            findings = verify_database(db, asset_root=managed_asset_root(db)).findings
            assert "SOURCE_USER_ASSERTED_COMPATIBILITY" in {finding.code for finding in findings}

    with closing(connect_database(target)) as db:
        source.set_source_verification_policy(db, project, "full-sha256")
        with pytest.raises(ValueError, match="establish its full digest"):
            regenerate_frame_image(db, acquisition)
        fingerprint, compared = source.verify_source_in_full(db, sid)
        assert not compared and fingerprint.full_sha256 != created.fingerprint.full_sha256
        assert source.verify_source_in_full(db, sid) == (fingerprint, True)
        assert regenerate_frame_image(db, acquisition).matches_original
        assert db.execute("SELECT full_sha256 FROM source_media_revision").fetchone()[0] == (
            created.fingerprint.full_sha256
        )
        before = movie.stat()
        os.utime(movie, ns=(before.st_atime_ns, before.st_mtime_ns + 2_000_000_000))
        with pytest.raises(source.SourceSnapshotMismatchError):
            regenerate_frame_image(db, acquisition)
        assert db.execute("SELECT count(*) FROM source_change_acceptance").fetchone()[0] == 1
        if relocating:
            assert source.inspect_source_changes(db, sid)["compatible"]
            original = source.relocate_source_location(db, tmp_path / "original.mkv", source_revision_id=sid)
            assert original.fingerprint.full_sha256 == created.fingerprint.full_sha256
            assert regenerate_frame_image(db, acquisition).matches_original


@pytest.mark.parametrize(("options", "field"), [
    (["-vf", "scale=80:60", "-c:v", "ffv1"], "dimensions"),
    (["-c:v", "mpeg4"], "codec"),
    (["-t", "1", "-c:v", "ffv1"], "duration"),
    (["-c:v", "copy", "-output_ts_offset", "1"], "start"),
    (["-map", "0:v", "-map", "0:v", "-c:v", "copy"], "Video stream indexes"),
])
def test_reject_material_source_changes(tmp_path, generated, options, field):
    from aeyes.project.creation import register_source_media
    from aeyes.project.source import accept_source_changes, inspect_source_changes

    target = tmp_path / "negative.aeyes"
    created = create_project_database(target, generated)
    replacement = tmp_path / "replacement.mkv"
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-i", str(generated),
                    *options, str(replacement)], check=True, timeout=60)
    with closing(connect_database(target)) as db:
        assert not inspect_source_changes(db, created.source_revision_id, candidate=replacement)["compatible"]
    replacement.replace(generated)
    with closing(connect_database(target)) as db:
        inspection = inspect_source_changes(db, created.source_revision_id)
        assert not inspection["compatible"]
        assert any(field in row["field"] and row["status"] == "incompatible"
                   for row in inspection["video_checks"])
        with pytest.raises(ValueError, match="Register a new source revision"):
            accept_source_changes(db, created.source_revision_id, inspection["inspection"], confirmed=True)
        assert not db.execute("SELECT 1 FROM sqlite_schema WHERE name='source_change_acceptance'").fetchone()
        registered = register_source_media(db, generated, project_id=created.project_id)
        assert registered.is_new_revision
        assert registered.supersedes_revision_id == created.source_revision_id


def test_source_change_inspection_requires_the_registered_locator(tmp_path, generated):
    from aeyes.project.source import inspect_source_changes

    target = tmp_path / "redirected.aeyes"
    created = create_project_database(target, generated)
    moved = generated.rename(tmp_path / "moved.mkv")
    try:
        generated.symlink_to(moved)
    except OSError as exc:
        pytest.skip(f"Cannot create source symlink: {exc}")
    with (closing(connect_database(target)) as db,
          pytest.raises(ValueError, match="Verify its relocation first")):
        inspect_source_changes(db, created.source_revision_id)


def test_dashboard_rename_preserves_scene_evidence_and_uses_display_name(tmp_path, generated, stub):
    from aeyes.project.dsa_native_review import apply_native_review
    from aeyes.project.movie_composition import movie_action
    from aeyes.project.native_exports import export_destinations

    url, requests, *_ = stub
    target = tmp_path / "rename.aeyes"
    created = create_project_database(target, generated)
    project, source = created.project_id, created.source_revision_id
    spec = {**SPEC, "scene": {**SPEC["scene"], "title": "Fixtuer", "end_seconds": "2"}}
    settings = Pass2RunConfig(
        decoder="software", scdet=ScdetBoundaryConfig(threshold=Decimal(100)),
        vision=BoundaryVisionConfig(base_url=url, model="stub"),
    )
    with closing(connect_database(target)) as db:
        prep = define_native_scene(db, project, spec, fps=2)
        assert not db.execute("SELECT 1 FROM sqlite_schema WHERE name='dsa_scene_display_name'").fetchone()

    with create_project_server(target) as dashboard:
        host, token = dashboard.dashboard_url.split("/?token=")
        thread = Thread(target=dashboard.serve_forever, daemon=True)
        thread.start()

        def api(path, body=None):
            return _action(host, token, "/api/" + path, method="GET" if body is None else "POST", body=body)[:2]

        def rename(name, project_id=project):
            return api("dsa-native/rename", {"project_id": project_id, "preparation_id": prep, "display_name": name})

        def composition(db, action, **kwargs):
            return movie_action(db, managed_asset_root(db), {"source": source, "action": action, **kwargs})

        try:
            assert rename("  ")[0] == 400
            assert rename("Other project", "wrong-project")[0] == 400
            assert rename("Draft name") == (200, {"display_name": "Draft name"})
            draft, = api("project")[1]["scene_preparations"]
            assert draft["display_name"] == "Draft name"
            assert draft["specification"]["scene"]["title"] == "Fixtuer"

            with closing(connect_database(target)) as db:
                scene = prepare_native_scene(db, project, prep)
                run = create_native_run(db, project, scene, model="stub", batch_size=2, ollama_url=url)
                assert execute_native_run(db, project, run) == "completed"
                assert "Scene title: Fixtuer" in requests[0]["messages"][1]["content"]
                session = open_native_review(db, target, project, run)
                assert session.scene_title == "Draft name"
                before_review = load_native_review_state(session)
                apply_native_review(session, {session.frames[0].frame_key: "CLEAR"}, before_review.version)
                review_version = load_native_review_state(session).version
                overrides = {session.frames[i].frame_key: "keep" for i in (0, 2)}
                revision = save_native_block_revision(session, overrides, {}, review_version)["revision_id"]
                pass2 = create_native_pass2(db, target, project, revision, settings)
                result = execute_native_pass2(db, target, project, pass2)["result_id"]
                saved = composition(db, "save", results=[result], imports=[])
                exact = export_pass2_editorial_result(db, result)
                old_destination = export_destinations(generated, managed_asset_root(db), "Draft name")["edl"]

            assert api("export", {"kind": "edl", "id": result, "output": old_destination})[0] == 201
            original_export = Path(old_destination).read_bytes()
            status, review = api("dsa-native/review", {"project_id": project, "run_id": run})
            assert status == 200
            review_host, review_token = review["url"].split("/?token=")

            def review_session():
                status, state, _ = _action(review_host, review_token, "/api/session")
                assert status == 200
                return state

            assert review_session()["scene_title"] == "Draft name"
            tables = ("project_operation", "review_scope", "canonical_frame", "frame_acquisition",
                      "dsa_original_evidence", "model_run", "human_assessment",
                      "block_builder_revision", "pass2_editorial_result", "movie_revision",
                      "movie_result_pin", "dashboard_export")
            with closing(connect_database(target)) as db:
                history = {table: db.execute(f"SELECT * FROM {table} ORDER BY rowid").fetchall() for table in tables}
                cached = {path: path.read_bytes() for path in managed_asset_root(db).rglob("*.jpg")}
            assert cached
            assert rename("Bad\nname")[0] == 400
            assert api("dsa-native/rename", {
                "project_id": project, "scene_id": scene, "display_name": "  Fixture  ",
            }) == (200, {"display_name": "Fixture"})
            assert review_session()["scene_title"] == "Fixture"
            assert review_session()["exact_export_filename"] == "Fixture-cut-intervals.json"

            data = api("project")[1]
            entry, = data["directed_scenes"]
            assert entry["scene_id"] == scene and entry["display_name"] == "Fixture"
            assert entry["scene"]["title"] == "Fixtuer"
            exported, = data["pass2_results"]
            assert Path(exported["destinations"]["edl"]).name == "Fixture-scene.edl"
            assert Path(exported["destinations"]["preview"]).name == "Fixture-preview.mp4"
            assert not Path(exported["destinations"]["edl"]).exists()

            with closing(connect_database(target)) as db:
                for table, rows in history.items():
                    assert db.execute(f"SELECT * FROM {table} ORDER BY rowid").fetchall() == rows, table
                assert all(path.read_bytes() == payload for path, payload in cached.items())
                assert Path(old_destination).read_bytes() == original_export
                assert open_native_review(db, target, project, run).scene_title == "Fixture"
                assert load_native_review_state(session).version == review_version
                assert export_pass2_editorial_result(db, result) == exact
                group, = composition(db, "open")["groups"]
                assert group["title"] == "Fixture" and group["options"][0]["id"] == result
                preview = composition(db, "inspect", revision=saved["revision"])
                assert [row[:3] for row in preview["entries"]] == [row[:3] for row in saved["entries"]]
                assert all(label.startswith("Fixture · ") for row in preview["entries"] for label in row[3])
                output = tmp_path / "movie-output.edl"
                composition(db, "export", revision=saved["revision"], output=str(output), half_open=True)
                assert output.read_bytes() == original_export
        finally:
            dashboard.shutdown()
            thread.join()


def test_trash_lists_scene_dependencies_and_confirms_review_and_export_removal(tmp_path, generated, stub):
    from aeyes.project.dashboard_trash import dashboard_catalog
    from aeyes.project.dsa_native_review import apply_native_review
    from aeyes.project.native_exports import record_export

    url = stub[0]
    target = tmp_path / "trash.aeyes"
    project = create_project_database(target, generated).project_id
    spec = {**SPEC, "scene": {**SPEC["scene"], "end_seconds": "2"}}
    settings = Pass2RunConfig(
        decoder="software", scdet=ScdetBoundaryConfig(threshold=Decimal(100)),
        vision=BoundaryVisionConfig(base_url=url, model="stub"),
    )
    with closing(connect_database(target)) as db:
        def reviewed_scene(label):
            definition = {**spec, "scene": {**spec["scene"], "title": label}}
            scene_id = create_native_scene(db, project, definition, fps=2)
            run_id = create_native_run(db, project, scene_id, model="stub", batch_size=2, ollama_url=url)
            assert execute_native_run(db, project, run_id) == "completed"
            session = open_native_review(db, target, project, run_id)
            apply_native_review(session, {session.frames[0].frame_key: "CLEAR"},
                                load_native_review_state(session).version)
            return scene_id, run_id, session

        scene, run, review = reviewed_scene("Delete")
        other, _, other_review = reviewed_scene("Keep")
        apply_native_review(review, {review.frames[0].frame_key: "WITHDRAW"},
                            load_native_review_state(review).version)
        overrides = {review.frames[i].frame_key: "keep" for i in (0, 2)}
        revision = save_native_block_revision(review, overrides, {}, load_native_review_state(review).version)[
            "revision_id"
        ]
        pass2 = create_native_pass2(db, target, project, revision, settings)
        result = execute_native_pass2(db, target, project, pass2)["result_id"]
        exported = tmp_path / "scene.edl"
        payload = reconstruct_pass2_edl(db, result).encode()
        exported.write_bytes(payload)
        root = managed_asset_root(db)
        record_export(db, result, "edl", exported, root)

        set_trashed(db, root, project, "scene", scene, trashed=True)
        catalog = dashboard_catalog(db, root)
        [dependency] = catalog["trash_blockers"][scene]
        assert dependency["kind"] == "dsa" and dependency["item_id"] == run and not dependency["trashed"]
        assert catalog["trash_purge_details"][scene] == {"review_count": 2}

        for kind, identity in (("dsa", run), ("editorial", revision), ("pass2", pass2)):
            set_trashed(db, root, project, kind, identity, trashed=True)
        catalog = dashboard_catalog(db, root)
        assert catalog["trash_blockers"][scene][0]["trashed"]
        assert catalog["trash_purge_details"][pass2]["export_paths"] == [str(exported)]
        with pytest.raises(OperationConflictError, match="export listings"):
            purge_trash_item(db, project, "pass2", pass2, confirmed=True)
        assert db.execute("SELECT 1 FROM dashboard_export WHERE result_id=?", (result,)).fetchone()
        # Permanent deletion also works when the old automatic backup location is unusable.
        former_store = target.with_name(target.name + ".protective-backups")
        former_store.write_bytes(b"occupied")
        purge_trash_item(db, project, "pass2", pass2, confirmed=True, export_count=1)
        assert former_store.read_bytes() == b"occupied"
        assert not db.execute("SELECT 1 FROM pass2_editorial_result WHERE result_id=?", (result,)).fetchone()
        assert exported.read_bytes() == payload
        assert not db.execute("SELECT 1 FROM dashboard_export WHERE result_id=?", (result,)).fetchone()
        purge_trash_item(db, project, "editorial", revision, confirmed=True)
        purge_trash_item(db, project, "dsa", run, confirmed=True)
        with pytest.raises(OperationConflictError, match="saved human review records"):
            purge_trash_item(db, project, "scene", scene, confirmed=True, review_count=1)
        assert db.execute("SELECT count(*) FROM human_assessment WHERE review_scope_id=?", (scene,)).fetchone()[0] == 2
        purge_trash_item(db, project, "scene", scene, confirmed=True, review_count=2)
        assert not db.execute("SELECT 1 FROM review_scope WHERE review_scope_id=?", (scene,)).fetchone()
        assert db.execute("SELECT count(*) FROM human_assessment WHERE review_scope_id=?", (other,)).fetchone()[0] == 1
        assert load_native_review_state(other_review).decisions
        assert not db.execute("PRAGMA foreign_key_check").fetchall()
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            db.execute("DELETE FROM human_assessment WHERE review_scope_id=?", (other,))


def test_dashboard_renames_legacy_dsa_scene_without_preparation(tmp_path, generated, stub):
    definition = tmp_path / "spec.json"
    definition.write_text(json.dumps(SPEC), encoding="utf-8")
    archive = prepare_directed_scene_archive(
        generated, definition, tmp_path / "legacy", fps=2, decoder="software", qualify_database=True,
    )
    database = tmp_path / "legacy.aeyes"
    manifest = run_directed_scene_assessment(
        archive, archive.parent / "runs/check", model="stub", batch_size=2,
        ollama_url=stub[0], project_database=database,
    )
    with closing(connect_database(database)) as db:
        evidence = db.execute("SELECT owner_id,name,sha256,payload FROM dsa_original_evidence").fetchall()
        assert evidence
    with create_project_server(database) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        host, token = server.dashboard_url.split("/?token=")
        try:
            _, catalog, _ = _action(host, token, "/api/project")
            scene, = catalog["directed_scenes"]
            assert not scene.get("preparation_id") and scene["scene"]["title"] == SPEC["scene"]["title"]
            payload = {"project_id": catalog["project"]["project_id"],
                       "scene_id": scene["scene_id"], "display_name": "Archived scene"}
            status, _, _ = _action(host, token, "/api/dsa-native/rename", method="POST", body=payload)
            assert status == 200
            _, updated, _ = _action(host, token, "/api/project")
            [renamed] = updated["directed_scenes"]
            assert renamed["display_name"] == "Archived scene"
            assert renamed["scene_id"] == scene["scene_id"] and renamed["scene"] == scene["scene"]
            [run] = renamed["runs"]
            status, review, _ = _action(host, token, "/api/review", method="POST", body={
                "workflow": "dsa", "id": run["model_run_id"], "path": str(manifest.parent),
            })
            assert status == 200, review
            review_host, review_token = review["url"].split("/?token=")
            status, session, _ = _action(review_host, review_token, "/api/session")
            assert status == 200 and session["scene_title"] == "Archived scene"
        finally:
            server.shutdown()
            thread.join()
    with closing(connect_database(database)) as db:
        assert db.execute("SELECT owner_id,name,sha256,payload FROM dsa_original_evidence").fetchall() == evidence



def test_dashboard_hides_retained_frame_cache_after_scene_purge(tmp_path, generated):
    from aeyes.project.dashboard_trash import dashboard_catalog

    database = tmp_path / "retained-cache.aeyes"
    created = create_project_database(database, generated)
    with closing(connect_database(database)) as db:
        root = managed_asset_root(db)
        scene = create_native_scene(db, created.project_id, SPEC, fps=2)
        cached = db.execute("SELECT relative_path FROM artifact WHERE role='dsa_frame'").fetchall()
        assert cached and all((root / row[0]).is_file() for row in cached)
        db.execute("""
            INSERT INTO artifact(artifact_id,project_id,role,relative_path)
            VALUES ('output',?,'optional_export','output.json')
        """, (created.project_id,))
        db.commit()
        assert [row["artifact_id"] for row in dashboard_catalog(db, root, hide_frame_artifacts=True)["artifacts"]] == ["output"]
        set_trashed(db, root, created.project_id, "scene", scene, trashed=True)
        purge_trash_item(db, created.project_id, "scene", scene, confirmed=True)
        inventory = [row for row in list_project(db, root)["artifacts"] if row["role"] == "dsa_frame"]
        assert len(inventory) == len(cached) and all(row["acquisition_id"] is None for row in inventory)
        assert [row["artifact_id"] for row in dashboard_catalog(db, root, hide_frame_artifacts=True)["artifacts"]] == ["output"]
        assert all((root / row[0]).is_file() for row in cached)

    with create_project_server(database) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        host, token = server.dashboard_url.split("/?token=")
        try:
            status, catalog, _ = _action(host, token, "/api/project?view=dashboard")
            assert status == 200 and [row["artifact_id"] for row in catalog["artifacts"]] == ["output"]
            status, full, _ = _action(host, token, "/api/project")
            assert status == 200 and len(full["artifacts"]) == len(cached) + 1
        finally:
            server.shutdown()
            thread.join()


def test_dashboard_occurrence_index_cancellation_and_exclusion(tmp_path, generated, monkeypatch):
    from uuid import uuid4

    from aeyes.project import pass2_evidence

    database = tmp_path / "index.aeyes"
    created = create_project_database(database, generated)
    original = pass2_evidence._software_decode_timing
    entered, release = Event(), Event()

    def paused(*args, progress, **kwargs):
        progress(decoded_frames=3)
        entered.set()
        assert release.wait(20)
        check_cancelled()
        return original(*args, progress=progress, **kwargs)

    path = "/api/occurrence-index"
    payload = {
        "revision": created.source_revision_id, "stream_index": 0,
        "decoder": "software", "request_id": str(uuid4()),
    }
    with create_project_server(database) as server, ThreadPoolExecutor() as worker:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base, token = server.dashboard_url.split("/?token=")

        def post(path=path, body=payload):
            return _action(base, token, path, method="POST", body=body)

        try:
            _, catalog, _ = _action(base, token, f"{path}?revision={created.source_revision_id}")
            assert catalog["streams"][0]["decoders"]["software"]["status"] == "missing"
            with monkeypatch.context() as patch:
                patch.setattr(pass2_evidence, "_software_decode_timing", paused)
                pending = worker.submit(post)
                try:
                    assert entered.wait(15)
                    _, live, _ = _action(base, token, f"{path}/status?request_id={payload['request_id']}")
                    assert live["status"] == "running" and live["progress"]["decoded_frames"] == 3
                    status, conflict, _ = post(body={**payload, "request_id": str(uuid4())})
                    assert status == 409 and "already running" in conflict["error"]
                    with closing(connect_database(database)) as db:
                        with pytest.raises(OperationConflictError, match="already running"):
                            create_native_scene(db, created.project_id, SPEC, fps=2, occurrence_decoder="software")
                        assert db.execute("SELECT count(*) FROM pass2_decode_evidence").fetchone()[0] == 0
                    assert post(f"{path}/cancel", {"request_id": payload["request_id"]})[0] == 202
                finally:
                    release.set()
                status, cancelled, _ = pending.result(timeout=20)
                assert status == 409 and cancelled["error"] == "Operation cancelled"
            with closing(connect_database(database)) as db:
                assert db.execute("SELECT count(*) FROM pass2_decode_evidence").fetchone()[0] == 0
                assert db.execute("SELECT count(*) FROM frame_acquisition").fetchone()[0] == 0
            status, result, _ = post()
            assert status == 200 and result["occurrences"] == 8
            _, catalog, _ = _action(base, token, f"{path}?revision={created.source_revision_id}")
            assert catalog["streams"][0]["decoders"]["software"] == {"status": "compatible", "occurrences": 8}
            assert main(["project", "index-movie", str(database), "--decoder", "software"]) == 0
        finally:
            server.shutdown()
            thread.join(timeout=5)


def test_native_selected_review_retains_editorial_revision_and_snapshot_evidence(tmp_path, generated, stub):
    url, _, _, replies, _ = stub
    replies.extend([True, False, True])
    target = tmp_path / "selected-review.aeyes"
    project = create_project_database(target, generated).project_id
    with closing(connect_database(target)) as db:
        scene = create_native_scene(db, project, SPEC, fps=2)
        run = create_native_run(db, project, scene, model="stub", batch_size=1, ollama_url=url)
        assert execute_native_run(db, project, run) == "completed"
        initial = open_native_review(db, target, project, run)
        keys = [frame.frame_key for frame in initial.frames]
        revision = save_native_block_revision(
            initial, {keys[0]: "keep"}, {}, load_native_review_state(initial).version,
        )["revision_id"]
        acquisitions = db.execute("SELECT * FROM frame_acquisition ORDER BY acquisition_id").fetchall()

    def selected(action, members, version):
        return _action(base, "test", "/api/selected-decisions", method="POST",
                       body={"keys": members, "action": action}, version=version)

    with create_directed_review_server(initial, token="test") as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = f"http://127.0.0.1:{server.server_port}"

        def state():
            return _action(base, "test", "/api/session")[1]

        try:
            previous = state()["review_version"]
            status, saved, _ = selected("flag", keys[:2], previous)
            assert status == 200 and saved == {"updated": 2, "unchanged": 0}
            assert selected("clear", keys, previous)[0] == 409
            current = state()
            assert current["counts"]["true_hits"] == 1 and current["counts"]["false_rejections"] == 1
            assert selected("clear", [keys[0], "unknown"], current["review_version"])[0] == 400
            assert state()["review_version"] == current["review_version"]
            assert selected("clear", [keys[0]], current["review_version"])[0] == 200
            current = state()
            assert current["counts"]["false_positives"] == 1
            status, reset, _ = selected("reset", keys[1:], current["review_version"])
            assert status == 200 and reset == {"updated": 1, "unchanged": 1}
        finally:
            server.shutdown()
            thread.join(timeout=5)

    with closing(connect_database(target)) as db:
        reopened = open_native_review(db, target, project, run)
        decisions = load_native_review_state(reopened).decisions
        assert {key: value.classification for key, value in decisions.items()} == {keys[0]: "cleared"}
        assert {row[0] for row in db.execute("SELECT decision FROM human_assessment")} == {"FLAG", "CLEAR", "WITHDRAW"}
        assert db.execute("SELECT * FROM frame_acquisition ORDER BY acquisition_id").fetchall() == acquisitions
        from aeyes.project.dsa_native_editorial import (
            load_native_block_revision,
            native_block_revisions,
        )

        [saved] = native_block_revisions(db, reopened)
        assert saved["revision_id"] == revision
        assert load_native_block_revision(reopened, saved["revision"])["draft"]["editorial_overrides"] == {keys[0]: "keep"}


def test_movie_ass_native_history_and_database_only_replay(tmp_path, generated, stub):
    from aeyes.project.ass_composition import ass_action
    from aeyes.project.backup import copy_project_database
    from aeyes.project.creation import register_source_media
    from aeyes.project.dashboard_trash import dashboard_catalog
    from aeyes.project.dsa_native import rename_scene
    from aeyes.project.movie_composition import movie_action

    url, requests, *_ = stub
    target = tmp_path / "movie.aeyes"
    creation = create_project_database(target, generated, include_full_sha256=True)
    project, source = creation.project_id, creation.source_revision_id
    assets = tmp_path / "movie.assets"
    settings = Pass2RunConfig(
        decoder="software", scdet=ScdetBoundaryConfig(threshold=Decimal(1000)),
        vision=BoundaryVisionConfig(base_url=url, model="stub"),
    )

    def action(name, *, source_id=source, **fields):
        return ass_action(db, assets, {"action": name, "source": source_id, **fields})

    with closing(connect_database(target)) as db:
        assert action("open")["output"] == str(generated.with_suffix(".en.forced.ass"))
        assert not db.execute("SELECT 1 FROM sqlite_schema WHERE name='ass_revision'").fetchone()
        ids = []
        for title in ("North", "South"):
            spec = {**SPEC, "scene": {**SPEC["scene"], "id": title.lower(), "title": title,
                                     "end_seconds": "2"}}
            scene = create_native_scene(db, project, spec, fps=2)
            run = create_native_run(db, project, scene, model="stub", batch_size=1, ollama_url=url)
            assert execute_native_run(db, project, run) == "completed"
            session = open_native_review(db, target, project, run)
            overrides = {session.frames[i].frame_key: "keep" for i in (0, 2)}
            revision = save_native_block_revision(
                session, overrides, {}, load_native_review_state(session).version,
            )
            job = create_native_pass2(db, target, project, revision["revision_id"], settings)
            ids.append(execute_native_pass2(db, target, project, job)["result_id"])
        assert action("intervals", result=ids[0])["intervals"] == {
            0: ["1/4", "1"], 1: ["5/4", "7/4"],
        }
        first = action("save", results={ids[0]: [0]})
        assert first["entries"][0][:2] == [25, 100]
        with pytest.raises(ValueError, match="Selected interval unavailable"):
            action("preview", results={ids[0]: [2]})
        with pytest.raises(ValueError, match="at least one blackout"):
            action("preview", results={})

        language = tmp_path / "language.edl"
        language.write_bytes(b"0.25 1.0 0\n1.25 1.75 1\n")
        edl = {"source": source}
        mute = movie_action(db, assets, {**edl, "action": "import", "associate": True,
                                         "path": str(language)})
        movie_action(db, assets, {**edl, "action": "save", "results": [], "imports": [mute["digest"]]})

        subtitles = tmp_path / "dialogue.srt"
        raw = "1\r\n00:00:00,762 --> 00:00:01,503\r\n<b>¡Hola!</b>\r\n".encode("utf-8-sig")
        subtitles.write_bytes(raw)
        imported = action("import", path=str(subtitles), associate=True)
        assert action("import", path=str(subtitles), associate=True) == imported
        assert db.execute("SELECT raw FROM ass_import").fetchone()[0] == raw
        dialogue_only = action("save", results={}, track=imported["id"], include_dialogue=True)
        assert dialogue_only["cue_count"] == 1 and not dialogue_only["entries"]
        combined = action("save", results={ids[0]: [0], ids[1]: [1]},
                          track=imported["id"], include_dialogue=True)
        assert [entry[:2] for entry in combined["entries"]] == [[25, 100], [125, 175]]
        assert combined["exact_duration"] == "5/4"
        assert combined["edl"] == {"revision": 1, "cuts": 1, "mutes": 1, "duplicates": 1}
        assert action("preview", results={ids[1]: [1]}, track=imported["id"])["cue_count"] == 0

        with pytest.raises(ValueError, match="Movie ASS"):
            set_trashed(db, assets, project, "scene", scene, trashed=True)
        with pytest.raises(ValueError, match="Movie ASS"):
            set_trashed(db, assets, project, "pass2", job, trashed=True)
        db.execute("CREATE TABLE IF NOT EXISTS dashboard_trash (project_id,kind,item_id,label)")
        db.execute("INSERT INTO dashboard_trash VALUES (?, 'pass2', ?, 'stale')", (project, job))
        db.commit()
        assert dashboard_catalog(db, assets)["trash_purge_details"][job]["ass_revisions"] == [
            combined["revision"],
        ]
        with pytest.raises(OperationConflictError, match="Saved Movie ASS"):
            purge_trash_item(db, project, "pass2", job, confirmed=True)
        set_trashed(db, assets, project, "pass2", job, trashed=False)
        with pytest.raises(sqlite3.IntegrityError, match="Immutable"):
            db.execute("UPDATE ass_revision SET digest=''")
        db.rollback()

        rename_scene(db, project, "Renamed after save", scene_id=scene)
        assert any(group["title"] == "Renamed after save" for group in action("open")["groups"])
        assert action("inspect", revision=combined["revision"])["entries"] == combined["entries"]
        output = generated.with_suffix(".en.forced.ass")
        output.write_bytes(b"existing")
        with pytest.raises(FileExistsError, match="Destination exists"):
            action("export", revision=combined["revision"], output=str(output))
        assert output.read_bytes() == b"existing"
        with pytest.raises(ValueError, match="valid .ass"):
            action("export", revision=combined["revision"], output=str(subtitles))
        output.unlink()
        assert action("export", revision=combined["revision"], output=str(output))["path"] == str(output)
        expected = output.read_bytes()
        assert b"Dialogue: 0," in expected and b"Dialogue: 1," in expected
        assert any(row["kind"] == f"Movie ASS · revision {combined['revision']}"
                   for row in list_project(db, assets)["exports"])
        assert subtitles.read_bytes() == raw

        other = tmp_path / "other.mkv"
        subprocess.run([
            "ffmpeg", "-v", "error", "-i", str(generated), "-c:v", "ffv1",
            "-vf", "hflip", str(other),
        ], check=True, timeout=60)
        other_id = register_source_media(db, other).source_revision_id
        with pytest.raises(ValueError, match="different source revision"):
            action("preview", source_id=other_id, results={ids[0]: [0]})
        with pytest.raises(ValueError, match="SRT import unavailable"):
            action("preview", source_id=other_id, results={}, track=imported["id"], include_dialogue=True)
        with pytest.raises(ValueError, match="unavailable"):
            action("inspect", source_id=other_id, revision=combined["revision"])

    count = len(requests)
    restored = tmp_path / "restored.aeyes"
    copy_project_database(target, restored)
    subtitles.unlink()
    generated.unlink()
    output.unlink()
    assets = tmp_path / "restored.assets"
    assert not assets.exists()
    with closing(connect_database(restored)) as db:
        assert action("inspect", revision=first["revision"])["cue_count"] == 0
        assert action("open")["revisions"][0]["results"][ids[1]]["ordinals"] == [1]
        assert action("export", revision=combined["revision"], output=str(output))
    assert output.read_bytes() == expected
    assert len(requests) == count


def test_movie_ass_dashboard_dialogue_export(tmp_path, generated, review_browser):
    browser, expect = review_browser
    target = tmp_path / "movie.aeyes"
    source = create_project_database(target, generated).source_revision_id
    srt = tmp_path / "dialogue.srt"
    srt.write_text("1\n00:00:00,100 --> 00:00:00,900\nDialogue\n", encoding="utf-8")
    with create_project_server(target) as dashboard:
        host, token = dashboard.dashboard_url.split("/?token=")
        thread = Thread(target=dashboard.serve_forever, daemon=True)
        thread.start()
        page = browser.new_page()
        try:
            code, track, _ = _action(host, token, "/api/movie-ass", method="POST", body={
                "action": "import", "source": source, "path": str(srt), "associate": True,
            })
            assert code == 200
            page.goto(dashboard.dashboard_url)
            page.get_by_role("link", name="Movie ASS", exact=True).click()
            panel = page.locator("#movie-ass")
            panel.get_by_role("button", name="Open Movie revision", exact=False).click()
            panel.get_by_label("Imported SRT track").select_option(str(track["id"]))
            expect(panel.get_by_label("Include SRT dialogue")).to_be_checked()
            panel.get_by_role("button", name="Preview effective blackouts").click()
            expect(panel.get_by_text("1 dialogue cues", exact=False)).to_be_visible()
            panel.get_by_role("button", name="Save as new revision").click()
            destination = panel.get_by_label("Movie ASS destination")
            expect(destination).to_have_value(str(generated.with_suffix(".en.forced.ass")))
            output = tmp_path / "new.ass"
            destination.fill(str(output))
            page.get_by_role("button", name="Refresh", exact=True).click()
            expect(destination).to_have_value(str(output))
            panel.get_by_role("button", name="Export saved revision 1").click()
            expect(page.locator("#status")).to_have_text("Saved " + str(output))
            expect(page.get_by_text("MOVIE ASS · REVISION 1", exact=False)).to_be_visible()
            assert b"Dialogue: 1," in output.read_bytes()
        finally:
            page.close()
            dashboard.shutdown()
            thread.join(timeout=5)
