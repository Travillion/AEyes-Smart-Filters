"""Exercise the shared Pass 2 resolver from a saved native Pass 1 window."""

import json
import shutil
import subprocess
from contextlib import closing
from dataclasses import replace
from decimal import Decimal
from fractions import Fraction
from threading import Thread
from urllib.request import Request, urlopen

import pytest

from aeyes.analysis import pass2_scdet
from aeyes.analysis.ffmpeg_scdet import ScdetCluster, ScdetDetection
from aeyes.analysis.ffmpeg_scdet_runner import ScdetRunResult, ScdetStreamTiming
from aeyes.analysis.ollama import LocalOllamaAnalyzer
from aeyes.analysis.pass2_orchestrator import Pass2RunConfig
from aeyes.analysis.pass2_vision import BoundaryVisionConfig
from aeyes.analysis.selection_planner import SelectionRate
from aeyes.analysis.window_budget import Pass1ImageBudget
from aeyes.project import dsa_writer
from aeyes.project.creation import create_project_database
from aeyes.project.dashboard import create_project_server
from aeyes.project.dashboard_trash import dashboard_catalog, set_trashed
from aeyes.project.database import connect_database
from aeyes.project.dsa_native_pass2 import create_native_pass2, execute_native_pass2
from aeyes.project.fingerprint import fingerprint_file
from aeyes.project.navigation import list_project
from aeyes.project.operations import OperationConflictError
from aeyes.project.pass1_handoff import (
    pass1_plan_version,
    plan_pass1_handoff,
    save_native_pass1_revision,
)
from aeyes.project.pass1_native import create_native_pass1_scan
from aeyes.project.pass1_native_execution import execute_native_pass1_scan
from aeyes.project.pass2_editorial import export_pass2_editorial_result
from aeyes.project.pass2_outputs import reconstruct_pass2_edl
from aeyes.project.paths import asset_root_for_project
from aeyes.project.trash_purge import purge_trash_item
from aeyes.video import sampler


@pytest.mark.parametrize(("decoder", "occurrence_decoder"), [
    ("software", None), ("d3d11va", None), ("software", "d3d11va"),
])
def test_pass1_pass2_uses_shot_vision_and_exact_fallback(
    tmp_path, monkeypatch, decoder, occurrence_decoder,
):
    if not (shutil.which("ffmpeg") and shutil.which("ffprobe")):
        pytest.skip("FFmpeg and FFprobe are required")
    source = tmp_path / "sample.mkv"
    subprocess.run([
        "ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=64x48:rate=4",
        "-frames:v", "16", "-c:v", "ffv1", str(source),
    ], check=True, timeout=30)
    target = tmp_path / "sample.aeyes"
    project = create_project_database(target, source, include_full_sha256=True).project_id
    events = []
    census_calls = []
    mode = {"fail_vision": False}

    if (occurrence_decoder or decoder) == "d3d11va":
        def census(path):
            census_calls.append(path)
            return list(range(0, 4000, 250)), {
                "schema_version": 2, "status": "compatible",
                "stream_index": 0, "time_base": [1, 1000], "start_pts": 0,
                "source_sampled_sha256": fingerprint_file(path).sampled_sha256,
                "ffmpeg_build": dsa_writer.ffmpeg_build(),
            }

        def hardware_frames(path, schedule, executable):
            for frame in sampler.iter_scheduled_frames(path, schedule, "software"):
                yield replace(frame, image=255 - frame.image)

        monkeypatch.setattr(dsa_writer, "observe_d3d11va_occurrences", census)
        monkeypatch.setattr(sampler, "_iter_d3d11va_scheduled_frames", hardware_frames)

    def reply(self, method, path, payload=None, *, capture_body=None):
        if method == "GET":
            return {"models": [{"name": self.model + ":latest", "digest": "fixture:" + self.model}]}
        prompt = payload["messages"][1]["content"]
        if self.model == "assessment":
            findings = [{"category": "gore", "assessment": "suspicious", "reason": "Fixture"}]
            count = len(payload["messages"][1]["images"])
            cut_index = count - 1 if mode.get("terminal_cut") else 1
            content = {"frame_assessments": [
                {"frame_id": f"F{index + 1:03d}", "category_assessments": findings if index == cut_index else []}
                for index in range(count)
            ]}
        else:
            assert "Locate synthetic test content" in prompt
            assert "Synthetic exclusions" in prompt
            events.append("vision")
            content = {"classification": "unclear" if mode["fail_vision"] else "clear"}
        response = {"message": {"content": json.dumps(content)}}
        capture_body(json.dumps(response).encode())
        return response

    def scdet(path, *, start, duration, threshold, max_frame_gap, stream_index, timeout):
        events.append(f"shot:{start}")
        base = Fraction(1, 1000)
        # The second hit is on the last CUT frame. It cannot be the exclusive end.
        pts = 500 if start == 0 else 1000
        time = Decimal(pts) / 1000
        hit = ScdetDetection(0, time, pts, base, 10.0, time)
        detections = (hit,) if not mode["fail_vision"] else ()
        clusters = (ScdetCluster(hit, (hit,)),) if detections else ()
        return ScdetRunResult(path, start, duration, threshold, ScdetStreamTiming(
            stream_index, base, Fraction(4), Decimal(0),
        ), detections, clusters, ("fixture FFmpeg",), "")

    monkeypatch.setattr(LocalOllamaAnalyzer, "_request_json", reply)
    monkeypatch.setattr(pass2_scdet, "run_scdet", scdet)
    settings = Pass2RunConfig(decoder="software", vision=BoundaryVisionConfig(model="boundary"))
    vision_target = {
        "category": "Fixture", "instructions": "Locate synthetic test content",
        "exclusions": ["Synthetic exclusions"],
    }
    with closing(connect_database(target)) as db:
        scan = create_native_pass1_scan(
            db, project, model="assessment", decoder=decoder, occurrence_decoder=occurrence_decoder,
            budget=Pass1ImageBudget(9, 3),
        )
        assert execute_native_pass1_scan(db, project, scan)["status"] == "completed"
        [window] = list_project(db, asset_root_for_project(target))["native_pass1"][0]["projected_windows"]
        assert len(list((asset_root_for_project(target) / "frames").glob("*.jpg"))) == 1
        model_run = window["model_run_id"]
        [finding] = window["findings"]
        decisions = {finding["frame_id"]: "cut"}
        plan = plan_pass1_handoff(db, model_run, decisions)
        revision = save_native_pass1_revision(db, project, scan, model_run, decisions, pass1_plan_version(plan))
        with pytest.raises(TypeError, match="vision target"):
            create_native_pass2(db, target, project, revision, settings)
        run = create_native_pass2(db, target, project, revision, settings, vision_target=vision_target)
    with closing(connect_database(target)) as db:
        result = execute_native_pass2(db, target, project, run)
        assert "result_id" in result, result
        outcome = json.loads(export_pass2_editorial_result(db, result["result_id"]))
        [interval] = outcome["intervals"]
        assert (interval["start_pts"], interval["end_pts"]) == (500, 1250)
        assert (interval["start_boundary"]["method"], interval["end_boundary"]["method"]) == ("scdet", "vision")
        assert outcome["workflow"]["manifest"]["vision_scene"]["filters"] == [vision_target]
        assert reconstruct_pass2_edl(db, result["result_id"]) == "00:00:00.500 00:00:01.250 0\n"
        from aeyes.project.movie_composition import movie_action
        movie = movie_action(db, tmp_path, {
            "source": outcome["source_revision_id"], "action": "preview",
            "results": [result["result_id"]], "imports": [],
        })
        assert movie["entries"][0][:3] == [500, 1250, 0]
        assert events[:3] == ["shot:0", "shot:1", "vision"]
        end = outcome["workflow"]["blocks"][0]["boundaries"]["end"]
        assert end["scdet_evidence"]["raw_detections"][0]["pts"] == 1000
        assert end["scdet_evidence"]["selected_cluster_index"] is None
        references = outcome["workflow"]["blocks"][0]["regenerated_references"]
        assert len(references) == 2
        assert all(ref["original_sha256"] == ref["regenerated_sha256"] for ref in references.values())

    mode["fail_vision"] = True
    events.clear()
    with create_project_server(target) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            url, token = server.dashboard_url.split("/?token=")
            request = Request(
                url + "/api/pass2-native/run", method="POST",
                headers={"X-AEyes-Token": token, "Content-Type": "application/json"},
                data=json.dumps({
                    "project_id": project, "revision_id": revision, "model": "boundary",
                    "vision_target": vision_target,
                }).encode(),
            )
            with urlopen(request, timeout=30) as response:
                result = json.load(response)
        finally:
            server.shutdown()
            thread.join(timeout=10)
    with closing(connect_database(target)) as db:
        assert "result_id" in result, result
        outcome = json.loads(export_pass2_editorial_result(db, result["result_id"]))
        [interval] = outcome["intervals"]
        assert (interval["start_pts"], interval["end_pts"]) == (250, 2000)
        assert all(
            interval[side]["method"] == "block_builder_fallback"
            for side in ("start_boundary", "end_boundary")
        )
        assert events == ["shot:0", "vision", "shot:1", "vision"]
        assert all(boundary["vision_error"] for boundary in outcome["workflow"]["blocks"][0]["boundaries"].values())
        assert db.execute("SELECT count(*) FROM pass2_decode_evidence").fetchone()[0] == 1
    if decoder == "software" and occurrence_decoder is None:
        mode["terminal_cut"] = True
        with closing(connect_database(target)) as db:
            scan = create_native_pass1_scan(
                db, project, model="assessment", end="2", rate=SelectionRate(4, 1),
                budget=Pass1ImageBudget(9, 1),
            )
            assert execute_native_pass1_scan(db, project, scan)["status"] == "completed"
            scans = list_project(db, asset_root_for_project(target))["native_pass1"]
            [window] = next(scan_row for scan_row in scans if scan_row["scan_id"] == scan)["projected_windows"]
            [finding] = window["findings"]
            model_run = window["model_run_id"]
            decisions = {finding["frame_id"]: "cut"}
            plan = plan_pass1_handoff(db, model_run, decisions)
            revision = save_native_pass1_revision(db, project, scan, model_run, decisions, pass1_plan_version(plan))
            run = create_native_pass2(db, target, project, revision, settings, vision_target=vision_target)
            state = execute_native_pass2(db, target, project, run)
            exact = json.loads(export_pass2_editorial_result(db, state["result_id"]))
            [interval] = exact["intervals"]
            assert (interval["start_pts"], interval["end_pts"]) == (1750, 2000)
            end = exact["workflow"]["blocks"][0]["boundaries"]["end"]
            assert end["keep_reference"]["frame_key"] is None
            assert end["vision"]["attempts"] == []
            root = asset_root_for_project(target)
            set_trashed(db, root, project, "pass1", scan, trashed=True)
            with pytest.raises(OperationConflictError, match="Block Builder revision"):
                purge_trash_item(db, project, "pass1", scan, confirmed=True)
            [dependency] = dashboard_catalog(db, root)["trash_blockers"][scan]
            assert dependency["item_id"] == revision and not dependency["trashed"]
            set_trashed(db, root, project, "editorial", revision, trashed=True)
            with pytest.raises(OperationConflictError, match="Pass 2 runs"):
                purge_trash_item(db, project, "editorial", revision, confirmed=True)
            assert dashboard_catalog(db, root)["trash_blockers"][revision][0]["item_id"] == run
            set_trashed(db, root, project, "pass2", run, trashed=True)
            purge_trash_item(db, project, "pass2", run, confirmed=True)
            purge_trash_item(db, project, "editorial", revision, confirmed=True)
            assert not dashboard_catalog(db, root)["trash_blockers"][scan]
            replacement = save_native_pass1_revision(db, project, scan, model_run, decisions, pass1_plan_version(plan))
            assert replacement != revision
            set_trashed(db, root, project, "editorial", replacement, trashed=True)
            purge_trash_item(db, project, "editorial", replacement, confirmed=True)
            purge_trash_item(db, project, "pass1", scan, confirmed=True)
            assert not dashboard_catalog(db, root).get("trash")
            assert not db.execute("PRAGMA foreign_key_check").fetchall()
    assert len(census_calls) == int((occurrence_decoder or decoder) == "d3d11va")
    assert {path.name for path in tmp_path.iterdir() if path.is_file()} == {source.name, target.name}
