import json
import os
import shutil
import subprocess
import sys
from contextlib import closing
from decimal import Decimal
from pathlib import Path
from threading import Thread
from urllib.parse import quote, urlsplit
from urllib.request import Request, urlopen

import pytest

from aeyes.analysis import directed_scene
from aeyes.analysis.artifacts import MovieIdentity, ProcessingMetadata
from aeyes.analysis.directed_blocks import build_block_draft, save_block_draft
from aeyes.analysis.directed_review import load_directed_review_session_from_archive
from aeyes.analysis.ollama_pass1_v3 import LocalOllamaPass1V3Analyzer
from aeyes.analysis.pass1_v3_movie_orchestrator import run_pass1_v3_movie
from aeyes.analysis.pass1_v3_window_processor import Pass1V3WindowProcessor
from aeyes.analysis.review import save_review_decision
from aeyes.analysis.review_server import create_review_server
from aeyes.analysis.review_v3 import load_review_session_v3
from aeyes.analysis.selection_planner import SelectionRate, SelectionSchedule
from aeyes.analysis.window_budget import Pass1ImageBudget, derive_non_overlapping_pass1_window_plan
from aeyes.project.creation import create_project_database, register_source_media
from aeyes.project.dashboard import check_review_target, create_project_server
from aeyes.project.dashboard_trash import set_trashed
from aeyes.project.database import connect_database
from aeyes.project.dsa_editorial import persist_dsa_editorial
from aeyes.project.navigation import list_project, open_block_revision
from aeyes.project.pass1_handoff import (
    pass1_plan_version,
    plan_pass1_handoff,
    save_native_pass1_revision,
)
from aeyes.project.pass1_v3 import compare_pass1_v3, persist_pass1_v3, pin_pass1_source
from aeyes.project.paths import asset_root_for_project
from aeyes.project.trash_purge import purge_trash_item
from aeyes.project.verification import verify_database
from aeyes.video.timestamps import TimeRange


def test_pass1_projection_resume_positive_only_and_independent_review(tmp_path, monkeypatch):
    if not (shutil.which("ffmpeg") and shutil.which("ffprobe")):
        pytest.skip("FFmpeg and FFprobe are required")
    source = tmp_path / "fixture.mkv"
    subprocess.run(
        [
            "ffmpeg",
            "-nostdin",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=64x48:rate=4",
            "-frames:v",
            "16",
            "-c:v",
            "ffv1",
            str(source),
        ],
        check=True,
        timeout=30,
    )
    database = tmp_path / "fixture.aeyes"
    create_project_database(database, source, include_full_sha256=True)
    stat = source.stat()
    movie = MovieIdentity(str(source), stat.st_size, stat.st_mtime_ns, duration_seconds=Decimal(4))
    processing = ProcessingMetadata(
        stage="pass1",
        created_at="2026-12-01T12:00:00Z",
        model_id="primary",
        prompt_version="v3",
        response_schema_version="v3",
        sampling={"decoder": "software"},
        preprocessing_version="v1",
        algorithm_version="v3",
    )
    budget = Pass1ImageBudget(image_bucket_size=3, follow_up_reserve=1)
    plan = derive_non_overlapping_pass1_window_plan(
        SelectionSchedule(TimeRange(Decimal(0), Decimal(4)), SelectionRate(1, 1)),
        budget=budget,
    )
    configuration = {
        "decoder": "software",
        "project_source_pin": pin_pass1_source(source, "software"),
        "project_run_token": "fixture",
    }
    output = tmp_path / "pass1"
    primary = LocalOllamaPass1V3Analyzer(model="primary")
    fallback = LocalOllamaPass1V3Analyzer(model="fallback")
    choices = iter(["invalid", "invalid", "transport", "clear"])

    def reply(_method, _path, request):
        choice = next(choices)
        if choice == "transport":
            raise RuntimeError("transport interrupted")
        return {"message": {"content": "invalid" if choice == "invalid" else response([])}}

    def response(findings):
        return json.dumps(
            {
                "frame_assessments": [
                    {"frame_id": "F001", "category_assessments": findings},
                    {"frame_id": "F002", "category_assessments": []},
                ]
            }
        )

    def fallback_reply(_method, _path, _request):
        return {
            "message": {
                "content": response(
                    [
                        {"category": "nudity", "assessment": "suspicious", "reason": "Fixture A"},
                        {"category": "violence", "assessment": "qualifying", "reason": "Fixture B"},
                    ]
                )
            }
        }

    monkeypatch.setattr(primary, "_request_json", reply)
    monkeypatch.setattr(fallback, "_request_json", fallback_reply)
    processor = Pass1V3WindowProcessor(
        media_path=source,
        analyzer=primary,
        fallback_analyzer=fallback,
        movie=movie,
        processing=processing,
        run_id="test-run",
        output_directory=output,
        decoder="software",
        budget=budget,
        retain_attempts=True,
    )
    arguments = {
        "processor": processor,
        "run_id": "test-run",
        "movie": movie,
        "processing": processing,
        "output_directory": output,
        "configuration": configuration,
    }
    with pytest.raises(RuntimeError, match="transport interrupted"):
        run_pass1_v3_movie(plan=plan, **arguments)
    with closing(connect_database(database)) as db:
        before = database.read_bytes()
        assert compare_pass1_v3(db, output)["status"] == "unprojected"
        assert database.read_bytes() == before
        report = persist_pass1_v3(db, output)
        assert report["completed_windows"] == 1
        assert report["window_statuses"] == {"completed": 1, "pending": 1}
        assert db.execute("SELECT count(*) FROM run_frame_coverage").fetchone()[0] == 2
        assert db.execute("SELECT model_name FROM model_run").fetchone()[0] == "fallback"
        assert db.execute("SELECT count(*) FROM model_assessment").fetchone()[0] == 2
        assert (
            db.execute("""
            SELECT count(*) FROM pass1_v3_original WHERE relative_path LIKE 'attempts/%'
        """).fetchone()[0]
            == 3
        )

        listing = list_project(db, asset_root_for_project(database))
        [scan] = listing["pass1_scans"]
        [projected] = scan["projected_windows"]
        assert projected["assessed_clear_frames"] == 1
        model_run = projected["model_run_id"]
        frame_id = projected["findings"][0]["frame_id"]
        plan = plan_pass1_handoff(db, model_run, {frame_id: "cut"})
        assert plan["block_builder"]["cut_frame_keys"] == [frame_id]
        [cut] = plan["pass2_plan"]["blocks"]
        assert cut["end_task"]["keep_reference_frame_key"]
        assert check_review_target(db, "pass1", scan["run_key"], output).run_id == "test-run"

    _exercise_project_dashboard(tmp_path, database, source, monkeypatch)

    run_pass1_v3_movie(plan=None, resume=True, **arguments)
    session = load_review_session_v3(output)
    assert len(session.items) == 2
    first, other = session.items
    save_review_decision(session, first.observation_id, "keep", corrected_category="gore")
    save_review_decision(session, other.observation_id, "reject")
    with closing(connect_database(database)) as db:
        with pytest.raises(ValueError, match="latest database checkpoint"):
            compare_pass1_v3(db, output)
        assert persist_pass1_v3(db, output)["status"] == "matched"
        before = database.read_bytes()
        assert compare_pass1_v3(db, output)["reviewed_observations"] == 2
        with pytest.raises(ValueError, match="Opposing observation decisions"):
            plan_pass1_handoff(db, model_run, {frame_id: "cut"})
        assert database.read_bytes() == before
        with create_review_server(session, project_database=database) as server:
            worker = Thread(target=server.serve_forever, daemon=True)
            worker.start()
            try:
                url = f"http://127.0.0.1:{server.server_port}/api/decisions/{quote(first.observation_id)}"
                request = Request(url, method="DELETE", headers={"X-AEyes-Token": server.review_token})
                with urlopen(request, timeout=10) as response:
                    assert json.load(response) == {"cleared": True}
            finally:
                server.shutdown()
                worker.join(timeout=10)
                server.evidence_manager.close()
        after_clear = compare_pass1_v3(db, output)
        assert after_clear["status"] == "matched"
        assert after_clear["reviewed_observations"] == 1
        heads = db.execute(
            "SELECT frame_id,review_scope_id,decision,notes FROM human_assessment ORDER BY rowid"
        ).fetchall()
        assert [row[2] for row in heads] == ["keep", "reject", "WITHDRAW"]
        assert len({row[0] for row in heads}) == 1
        assert len({row[1] for row in heads}) == 2
        assert json.loads(heads[0][3])["corrected_category"] == "gore"
        assert db.execute("SELECT count(*) FROM run_frame_coverage c JOIN model_run r USING(model_run_id) WHERE r.workflow_type='pass1'").fetchone()[0] == 4
        assert db.execute("SELECT count(*) FROM model_assessment WHERE assessment_type='pass1'").fetchone()[0] == 2
        assert verify_database(db).ok


def _exercise_project_dashboard(root, database, source, monkeypatch):
    from tests.analysis.test_project_dsa_writer import LocalModel

    monkeypatch.setattr(directed_scene, "LocalOllamaAnalyzer", LocalModel)
    monkeypatch.setattr(LocalModel, "replies", [])
    first_archive = None
    with closing(connect_database(database)) as db:
        for name in ("a", "b"):
            spec = root / f"{name}.json"
            spec.write_text(json.dumps({
                "schema_version": "1.0.0",
                "scene": {
                    "id": name, "title": name, "description": "Generated fixture",
                    "start_seconds": "0", "end_seconds": "1",
                    "filters": [{"category": "fixture", "instructions": "Find test pattern"}],
                },
            }), encoding="utf-8")
            archive = directed_scene.prepare_directed_scene_archive(
                source, spec, root / name, decoder="software", fps=2, qualify_database=True,
            )
            first_archive = first_archive or archive
            run = directed_scene.run_directed_scene_assessment(
                archive, archive.parent / "runs" / "fixture", model="stub",
                batch_size=1, project_database=database,
            )
            session = load_directed_review_session_from_archive(archive.parent, run)
            for overrides in ({}, {session.frames[0].frame_key: "keep"}) if name == "a" else ({},):
                saved = save_block_draft(session, build_block_draft(session, {}, overrides))
                persist_dsa_editorial(db, archive.parent, run.parent, saved)

        other = root / "other.mkv"
        other.write_bytes(source.read_bytes() + bytes(16))
        second = register_source_media(db, other, include_full_sha256=True)
        other.unlink()
        first_frame = json.loads(first_archive.read_bytes())["frames"][0]
        (first_archive.parent / first_frame["image_path"]).unlink()
        snapshot = list_project(db, asset_root_for_project(database))
    [historical, active] = snapshot["sources"]
    assert historical["selection"] == "historical"
    assert active["source_revision_id"] == second.source_revision_id
    assert active["locations"][0]["availability"] == "missing"
    assert {scene["scene"]["id"] for scene in snapshot["directed_scenes"]} == {"a", "b"}
    assert len(snapshot["pass1_scans"][0]["windows"]) == 2
    assert {item["selection"] for item in snapshot["block_builder_revisions"]} == {
        "historical", "latest saved",
    }
    artifact = next(row for row in snapshot["artifacts"] if row["sha256"] == first_frame["image_sha256"])
    assert artifact["observed_status"] == "missing"
    before = database.read_bytes()
    with create_project_server(database) as server:
        worker = Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            url = urlsplit(server.dashboard_url)
            with urlopen(server.dashboard_url, timeout=10) as response:
                assert b"Full-movie analysis" in response.read()
            headers = {"X-AEyes-Token": url.query.removeprefix("token="), "Content-Type": "application/json"}
            with urlopen(Request(url._replace(path="/api/project", query="").geturl(),
                                 headers=headers), timeout=10) as response:
                assert json.load(response) == snapshot
            saved = snapshot["block_builder_revisions"][0]["block_builder_revision_id"]
            with urlopen(Request(url._replace(path="/api/editorial", query="id=" + saved).geturl(),
                                 headers=headers), timeout=10) as response:
                assert json.load(response)["frames"][0]["decision"] in {"CUT", "KEEP"}
            data = json.dumps({"id": artifact["acquisition_id"]}).encode()
            with urlopen(Request(url._replace(path="/api/regenerate", query="").geturl(),
                                 data=data, headers=headers), timeout=30) as response:
                assert response.headers["Content-Type"] == "image/jpeg"
                assert response.read().startswith(bytes.fromhex("ffd8"))
            assert database.read_bytes() == before
            assert not (first_archive.parent / first_frame["image_path"]).exists()
        finally:
            server.shutdown()
            worker.join(timeout=10)


def test_native_pass1_scan_plan_retry_fallback_and_resume(tmp_path, monkeypatch):
    from urllib.error import HTTPError

    from aeyes.analysis.ollama import LocalOllamaError
    from aeyes.project.pass1_native import create_native_pass1_scan, load_native_pass1_scan
    from aeyes.project.pass1_native_execution import execute_native_pass1_scan
    from aeyes.project.pass1_native_review import NativePass1Review

    if not (shutil.which("ffmpeg") and shutil.which("ffprobe")):
        pytest.skip("FFmpeg and FFprobe are required")
    movie = tmp_path / "native.mkv"
    subprocess.run([
        "ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=64x48:rate=4",
        "-frames:v", "16", "-c:v", "ffv1", str(movie),
    ], check=True, timeout=30)
    database = tmp_path / "native.aeyes"
    project = create_project_database(database, movie, include_full_sha256=True).project_id
    budget = Pass1ImageBudget(image_bucket_size=3, follow_up_reserve=1)
    calls = []

    def respond(self, method, path, payload=None, *, capture_body=None):
        if method == "GET":
            return {"models": [{"name": self.model + ":latest", "digest": "fixture:" + self.model}]}
        calls.append(self.model)
        if len(calls) == 4:
            raise LocalOllamaError("simulated lost response")
        findings = [
            {"category": "nudity", "assessment": "suspicious", "reason": "Synthetic fixture"},
            {"category": "gore", "assessment": "qualifying", "reason": "Second synthetic fixture"},
        ]
        content = "invalid" if len(calls) <= 2 else json.dumps({"frame_assessments": [
            {"frame_id": "F001", "category_assessments": findings if len(calls) == 3 else []},
            {"frame_id": "F002", "category_assessments": []},
        ]})
        reply = {"message": {"content": content}}
        capture_body(b" " + json.dumps(reply).encode() + b"\n")
        return reply

    monkeypatch.setattr(LocalOllamaPass1V3Analyzer, "_request_json", respond)
    with closing(connect_database(database)) as db:
        scan = create_native_pass1_scan(db, project, model="primary", fallback_model="fallback", budget=budget)
        status, config, plan, restored_budget = load_native_pass1_scan(db, project, scan)
        assert status == "queued" and restored_budget == budget
        assert [plan.schedule.timestamp_at(i) for i in range(4)] == [0, 1, 2, 3]
        assert [tuple(window.selection_indices) for window in plan.windows] == [(0, 1), (2, 3)]
        with pytest.raises(ValueError, match="not found"):
            load_native_pass1_scan(db, "wrong project", scan)
        assert execute_native_pass1_scan(db, project, scan) == {
            "status": "interrupted", "error": "simulated lost response",
        }
        nav = list_project(db, asset_root_for_project(database))
        [summary] = nav["native_pass1"]
        assert summary["completed_windows"] == 1
        assert (summary["assessed_frames"], summary["unassessed_frames"]) == (2, 2)
        assert db.execute("SELECT count(*) FROM model_assessment").fetchone()[0] == 2
    with closing(connect_database(database)) as db:
        assert execute_native_pass1_scan(db, project, scan)["status"] == "completed"
        assert load_native_pass1_scan(db, project, scan)[1] == config
        assert db.execute("SELECT count(*) FROM run_frame_coverage").fetchone()[0] == 4
        assert db.execute("SELECT count(*) FROM model_assessment").fetchone()[0] == 2
        assert db.execute("""
            SELECT count(*) FROM dsa_original_evidence WHERE owner_id=? AND name LIKE '%/request'
        """, (scan,)).fetchone()[0] == 5
        assert db.execute("""
            SELECT count(*) FROM dsa_original_evidence WHERE owner_id=? AND name LIKE '%/http-body'
        """, (scan,)).fetchone()[0] == 4
    backend = NativePass1Review(database, project, scan)
    with create_review_server(native=backend) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        url = f"http://127.0.0.1:{server.server_port}"
        token = server.review_token

        def action(path, method="GET", body=None, head=None, accept=None):
            headers = {"X-AEyes-Token": token}
            if accept:
                headers["Accept"] = accept
            if head is not None:
                headers["X-AEyes-Review-Head"] = head
            request = Request(url + path, method=method, headers=headers,
                              data=json.dumps(body).encode() if body is not None else None)
            with urlopen(request, timeout=10) as response:
                return response.read()

        try:
            data = json.loads(action("/api/session"))
            first, second = data["items"]
            assert first["category"] == "gore" and second["category"] == "nudity"
            jpeg = action("/api/evidence/" + quote(first["id"], safe=""))
            assert jpeg.startswith(b"\xff\xd8") and backend.image(first["id"]).matches_original
            snapshot_path = "/api/evidence/" + quote(first["id"], safe="")
            # Explicit deletion even for one category applies to the whole frame.
            body = {"observation_ids": [first["id"]], "confirmed": True}
            result = json.loads(action("/api/snapshots", "POST", {**body, "action": "delete"}))
            assert result["changed"] >= 1
            with pytest.raises(HTTPError, match="404"):
                action(snapshot_path)
            current = json.loads(action("/api/session"))["items"]
            assert not any(item["has_evidence"] for item in current)
            from aeyes.project.snapshots import snapshot_image, update_snapshots

            with closing(connect_database(database)) as db:
                acquisition = db.execute("""
                    SELECT f.acquisition_id FROM model_assessment m
                    JOIN invocation_frame f USING(invocation_frame_id) LIMIT 1
                """).fetchone()[0]
                assert snapshot_image(db, "dashboard-findings", acquisition) is None
                assert not list((asset_root_for_project(database) / "frames").glob("*.jpg"))
                update_snapshots(db, "dashboard-findings", [acquisition], "regenerate", decoder="software")
            assert action(snapshot_path) == jpeg
            assert all(item["has_evidence"] for item in json.loads(action("/api/session"))["items"])
            with closing(connect_database(database)) as db:
                update_snapshots(db, "dashboard-findings", [acquisition], "delete")
            with pytest.raises(HTTPError, match="404"):
                action(snapshot_path)
            with pytest.raises(HTTPError, match="400"):
                action("/api/snapshots", "POST", {**body, "action": "regenerate", "qualifying_only": True})
            streamed = action("/api/snapshots", "POST", {
                "action": "regenerate", "qualifying_only": True, "decoder": "software",
            }, accept="application/x-ndjson")
            initial, *updates, done = (json.loads(line) for line in streamed.splitlines())
            assert initial == {"type": "progress", "completed": 0, "total": len(updates), "ids": []}
            assert {item for update in updates for item in update["ids"]} == {first["id"], second["id"]}
            assert done == {"type": "done", "changed": len(updates), "preserved": 0}
            assert action(snapshot_path).startswith(b"\xff\xd8")
            endpoint = "/api/decisions/" + quote(first["id"], safe="")
            action(endpoint, "PUT", {"outcome": "keep", "corrected_category": "violence"}, head="")
            with pytest.raises(HTTPError, match="400"):
                action(endpoint, "PUT", {"outcome": "reject"}, head="")
            action("/api/decisions/" + quote(second["id"], safe=""), "PUT", {"outcome": "reject"}, head="")
            current = json.loads(action("/api/session"))["items"]
            assert current[0]["decision"]["corrected_category"] == "violence"
            assert current[1]["decision"]["outcome"] == "reject"
            result = json.loads(action("/api/snapshots", "POST", {
                "action": "delete", "rejected_only": True, "confirmed": True,
            }))
            assert result == {"changed": 0, "preserved": 1}
            assert action(snapshot_path).startswith(b"\xff\xd8")

            with closing(connect_database(database)) as db:
                first_window = list_project(db, asset_root_for_project(database))["native_pass1"][0]["projected_windows"][0]
                frame = first_window["findings"][0]["frame_id"]
                with pytest.raises(ValueError, match="Opposing"):
                    plan_pass1_handoff(db, first_window["model_run_id"], {frame: "cut"})
            action(endpoint, "DELETE", head=current[0]["review_head"])
            current = json.loads(action("/api/session"))["items"]
            assert current[0]["decision"] is None and current[1]["decision"]["outcome"] == "reject"
            with closing(connect_database(database)) as db:
                handoff = plan_pass1_handoff(db, first_window["model_run_id"], {frame: "cut"})
                assert handoff["block_builder"]["cut_frame_keys"] == [frame]
                with pytest.raises(ValueError, match="frame choices changed"):
                    save_native_pass1_revision(db, project, scan, first_window["model_run_id"],
                                               {frame: "keep"}, pass1_plan_version(handoff))
                revision = save_native_pass1_revision(db, project, scan, first_window["model_run_id"],
                                                      {frame: "cut"}, pass1_plan_version(handoff))
                assert db.execute("SELECT count(*) FROM human_assessment").fetchone()[0] == 3
        finally:
            server.shutdown()
            thread.join(timeout=10)
    with closing(connect_database(database)) as db:
        saved = open_block_revision(db, revision)
        assert saved["sealed_editorial"]["block"]["cut_frame_keys"] == [frame]
        assert len(saved["sealed_editorial"]["handoff"]["observations"]) == 2
        assert [row["decision"] for row in saved["frames"]] == ["CUT", "KEEP"]
    assert calls == ["primary", "primary", "fallback", "primary", "primary"]
    with closing(connect_database(database)) as db:
        crash_scan = create_native_pass1_scan(db, project, model="primary", budget=budget)
    child = """
import json
import os
import sys
from aeyes.project.database import connect_database
from aeyes.project import pass1_native_execution as execution

def fake(self, method, path, payload=None, *, capture_body=None):
    if method == "GET":
        return {"models": [{"name": "primary:latest", "digest": "fixture:primary"}]}
    reply = {"message": {"content": json.dumps({"frame_assessments": [
        {"frame_id": name, "category_assessments": []} for name in ("F001", "F002")
    ]})}}
    capture_body(json.dumps(reply).encode())
    return reply

commit = execution._project_completed
def stop_after_checkpoint(*args, **kwargs):
    commit(*args, **kwargs)
    os._exit(77)

execution._NativeAnalyzer._request_json = fake
execution._project_completed = stop_after_checkpoint
execution.execute_native_pass1_scan(connect_database(sys.argv[1]), *sys.argv[2:])
"""
    killed = subprocess.run(
        [sys.executable, "-c", child, str(database), project, crash_scan],
        env={**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[2] / "src")},
        timeout=60, check=False,
    )
    assert killed.returncode == 77
    with closing(connect_database(database)) as db:
        scans = list_project(db, asset_root_for_project(database))["native_pass1"]
        crashed, = (item for item in scans if item["scan_id"] == crash_scan)
        assert crashed["status"] == "interrupted" and crashed["completed_windows"] == 1
        assert execute_native_pass1_scan(db, project, crash_scan)["status"] == "completed"
        set_trashed(db, asset_root_for_project(database), project, "pass1", crash_scan, trashed=True)
        purge_trash_item(db, project, "pass1", crash_scan, confirmed=True)
        assert not db.execute("""
            SELECT 1 FROM model_run WHERE json_extract(configuration_json,'$.legacy_run_key')=?
        """, (crash_scan,)).fetchone()
        assert not db.execute("PRAGMA foreign_key_check").fetchall()
        assert open_block_revision(db, revision)["sealed_editorial"]["block"]["cut_frame_keys"] == [frame]
    assert calls[5:] == ["primary"]
    assert {path.name for path in tmp_path.iterdir() if path.is_file()} == {movie.name, database.name}
