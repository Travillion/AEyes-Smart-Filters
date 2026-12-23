"""Qualification with generated media and a loopback Ollama stub."""

import json
import os
import shutil
import sqlite3
import subprocess
import sys
from collections import deque
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread

import pytest

from aeyes.analysis.directed_scene import (
    prepare_directed_scene_archive,
    run_directed_scene_assessment,
)
from aeyes.main import main
from aeyes.project.creation import create_project_database
from aeyes.project.database import connect_database
from aeyes.project.dsa_native import create_native_run, create_native_scene, execute_native_run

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
        replies.extend(["http-error", None])
        assert execute_native_run(db, project, run, max_consecutive_unresolved=1) == "interrupted"
        assert dict(db.execute("SELECT status,count(*) FROM run_frame_coverage GROUP BY status")) == {
            "pending": 3,
        }
        assert execute_native_run(db, project, run) == "completed"
