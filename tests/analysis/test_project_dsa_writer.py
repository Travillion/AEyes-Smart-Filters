import json
import shutil
import sqlite3
import subprocess
import sys
from contextlib import closing
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from typing import ClassVar

import pytest

from aeyes.analysis import directed_scene
from aeyes.analysis.directed_review import (
    clear_human_classification,
    load_directed_review_session_from_archive,
    save_human_classification,
    save_human_classifications,
)
from aeyes.project.database import connect_database
from aeyes.project.dsa_parity import compare_dsa_run, dsa_review_conflicts


class LocalModel:
    calls = 0
    replies: ClassVar[list] = []
    submitted: ClassVar[list] = []

    def __init__(self, **_kwargs):
        pass

    def check_available(self):
        pass

    def _request_json(self, _method, _path, request):
        self.__class__.calls += 1
        message = request["messages"][1]
        labels = [
            line.split(";", 1)[0].split("=")[1] for line in message["content"].splitlines()
            if line.startswith("- frame_id=")
        ]
        assert len(message["images"]) == len(labels)
        self.submitted.append(labels)
        choice = self.replies.pop(0) if self.replies else True
        if isinstance(choice, BaseException):
            raise choice
        content = (
            '  {"frame_assessments":[\n' if choice is None else
            "  " + json.dumps({"frame_assessments": [
                {"frame_id": label, "visible": choice, "reason": "Local model stub"}
                for label in labels
            ]}) + "\n"
        )
        return {"message": {"content": content}}


@pytest.fixture
def generated(tmp_path, monkeypatch):
    if not (shutil.which("ffmpeg") and shutil.which("ffprobe")):
        pytest.skip("FFmpeg and FFprobe are required")
    movie = tmp_path / "generated.mkv"
    subprocess.run([
        "ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi",
        "-i", "testsrc2=size=64x48:rate=4", "-frames:v", "8", "-c:v", "ffv1", str(movie),
    ], check=True, timeout=60)
    monkeypatch.setattr(directed_scene, "LocalOllamaAnalyzer", LocalModel)
    monkeypatch.setattr(LocalModel, "calls", 0)
    monkeypatch.setattr(LocalModel, "replies", [])
    monkeypatch.setattr(LocalModel, "submitted", [])

    def prepare(name, start="0", source=movie, qualify_database=True, fps=2, decoder="software", **options):
        spec = tmp_path / f"{name}.json"
        spec.write_text(json.dumps({
            "schema_version": "1.0.0",
            "scene": {
                "id": name, "title": name, "description": "Synthetic scene.",
                "start_seconds": start, "end_seconds": "1", "filters": [{
                    "category": "fixture", "instructions": "Identify the specified image.",
                    "exclusions": [],
                }],
            },
        }), encoding="utf-8")
        return directed_scene.prepare_directed_scene_archive(
            source, spec, tmp_path / name, fps=fps, decoder=decoder,
            qualify_database=qualify_database, **options,
        )
    return tmp_path / "fixture.aeyes", prepare


def assess(archive, database, name="qualification", **kwargs):
    return directed_scene.run_directed_scene_assessment(
        archive, archive.parent / "runs" / name,
        model="local-stub", batch_size=1, project_database=database, **kwargs
    )


def compare(database, archive, manifest):
    with closing(connect_database(database)) as db:
        legacy = json.loads(manifest.read_bytes())
        run_id, config = db.execute("""
            SELECT model_run_id,configuration_json FROM model_run
            WHERE json_extract(configuration_json,'$.legacy_run_id')=?
        """, (legacy["run_id"],)).fetchone()
        config = json.loads(config)
        return compare_dsa_run(db, archive.parent, manifest.parent, model_run_id=run_id,
                               stream_id=config["stream_id"], decode_id=config["decode_id"])


def diagnostic(database, archive, manifest):
    tool = Path(__file__).resolve().parents[2] / "tools/compare_directed_scene_database.py"
    result = subprocess.run([
        sys.executable, str(tool), "--project-database", str(database), "--archive",
        str(archive.parent), "--run", str(manifest.parent),
    ], check=False, capture_output=True, text=True, timeout=30)
    return result.returncode, json.loads(result.stdout)


def test_writer_qualifies_generated_scene_retry_review_and_read_only_report(generated, capsys):
    database, prepare = generated
    archive = prepare("left")
    LocalModel.replies[:] = [None, True, OSError("stub transport failure"), True]
    manifest = assess(archive, database)
    assert "DSA database parity matched" in capsys.readouterr().out
    parity = compare(database, archive, manifest)
    assert [frame.model_classification for frame in parity.frames] == ["flagged", "flagged"]
    evidence = dict(parity.evidence)
    assert json.loads(evidence["responses/batch-0001-attempt-0001.json"])[
        "raw_response_content"
    ] == '  {"frame_assessments":[\n'

    right = prepare("right", "0.5")
    right_run = assess(right, database)
    left_session, right_session = (
        replace(load_directed_review_session_from_archive(path.parent, run),
                project_database=database)
        for path, run in ((archive, manifest), (right, right_run))
    )
    left_key, right_key = left_session.frames[-1].frame_key, right_session.frames[-1].frame_key
    save_human_classifications(left_session, {left_key: "cleared"})
    save_human_classification(right_session, right_key, "flagged")
    assert dsa_review_conflicts([
        compare(database, archive, manifest), compare(database, right, right_run)
    ])
    revised = prepare("revised")
    revised_run = assess(revised, database)
    assert all(frame.review_event_id is None for frame in compare(
        database, revised, revised_run
    ).frames)
    save_human_classification(left_session, left_key, "flagged")
    clear_human_classification(left_session, left_key)
    with closing(connect_database(database)) as db:
        assert [
            row[0] for row in db.execute("""
                SELECT decision FROM human_assessment WHERE review_scope_id=? ORDER BY rowid
            """, (parity.review_scope_id,))
        ] == ["CLEAR", "FLAG", "WITHDRAW"]
        assert db.execute("SELECT count(*) FROM canonical_frame").fetchone()[0] == 2
        with pytest.raises(sqlite3.IntegrityError, match="immutable"):
            db.execute("UPDATE dsa_original_evidence SET payload=x'00'")
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            db.execute("DELETE FROM dsa_original_evidence")
    original = database.read_bytes()
    status, report = diagnostic(database, archive, manifest)
    assert status == 0
    assert report["status"] == "matched"
    assert report["invocations"] == {"completed": 2, "execution_failed": 1, "invalid": 1}
    assert report["coverage"] == {"completed": 2}
    assert report["frames"][-1]["review_decision"] == "WITHDRAW"
    assert database.read_bytes() == original


def test_writer_resume_preserves_completed_batches_and_orphan_evidence(
    generated, monkeypatch
):
    database, prepare = generated
    archive = prepare("resume")
    original_write = directed_scene._atomic_json

    def interrupt_after_response(path, payload):
        original_write(path, payload)
        if path.name == "batch-0002-attempt-0001.json":
            raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        patch.setattr(directed_scene, "_atomic_json", interrupt_after_response)
        with pytest.raises(KeyboardInterrupt):
            assess(archive, database)
    run = archive.parent / "runs/qualification"
    manifest = run / "run-manifest.json"
    status, report = diagnostic(database, archive, manifest)
    assert status == 1 and report["status"] == "incomplete"
    assert report["coverage"] == {"completed": 1, "pending": 1}
    orphan = run / "responses/batch-0002-attempt-0001.json"
    original = orphan.read_bytes()
    assert assess(archive, database, resume=True) == manifest
    assert LocalModel.submitted == [["frame_000001"], ["frame_000002"], ["frame_000002"]]
    assert orphan.read_bytes() == original
    status, report = diagnostic(database, archive, manifest)
    assert status == 0 and report["uncommitted_attempts"] == [f"responses/{orphan.name}"]
    assert report["invocations"] == {"completed": 2}
    state = {file: file.read_bytes() for file in (database, manifest, orphan)}
    assess(archive, database, resume=True)
    assert all(file.read_bytes() == raw for file, raw in state.items())
    assert LocalModel.calls == 3


def test_database_failure_and_unrecorded_reviews_do_not_change_legacy_authority(
    generated, caplog, monkeypatch
):
    from aeyes.project import dsa_writer

    database, prepare = generated
    archive = prepare("recovery")
    original = dsa_writer._append_invocation

    def fail_after_insert(*args):
        original(*args)
        raise sqlite3.OperationalError("fixture failure after insertion")

    with monkeypatch.context() as patch:
        patch.setattr(dsa_writer, "_append_invocation", fail_after_insert)
        manifest = assess(archive, database)
    assert json.loads(manifest.read_bytes())["status"] == "completed"
    assert "fixture failure after insertion" in caplog.text
    with closing(connect_database(database)) as db:
        assert db.execute("SELECT count(*) FROM model_invocation").fetchone()[0] == 0
    assess(archive, database, resume=True)
    assert diagnostic(database, archive, manifest)[0] == 0
    review = load_directed_review_session_from_archive(archive.parent, manifest)
    key = review.frames[0].frame_key
    save_human_classification(review, key, "cleared")
    # The later opted-in action cannot invent an event for the earlier unrecorded edit.
    save_human_classification(replace(review, project_database=database), key, "flagged")
    assert "outside the recorded review chain" in caplog.text
    status, report = diagnostic(database, archive, manifest)
    assert status == 1 and report["status"] == "divergent"
    assert "review snapshot differs" in report["diagnostic"]


def test_legacy_archive_and_run_are_not_migrated(generated, caplog):
    database, prepare = generated
    archive = prepare("legacy", qualify_database=False)
    manifest = assess(archive, None)
    assess(archive, database, resume=True)
    assert "predates writer opt-in" in caplog.text
    assert not database.exists()
    assert "database_writer_version" not in json.loads(manifest.read_bytes())


def test_repeated_source_pts_keeps_legacy_results_without_canonical_projection(generated, caplog):
    database, prepare = generated
    movie = database.parent / "ambiguous.mkv"
    subprocess.run([
        "ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=64x48:rate=4",
        "-frames:v", "12", "-vf", "setpts=floor(N/2)", "-fps_mode", "passthrough",
        "-c:v", "ffv1", str(movie),
    ], check=True, timeout=60)
    archive = prepare("ambiguous", source=movie)
    assert [f["pts"] for f in json.loads(archive.read_bytes())["frames"]] == [0, 500]
    manifest = assess(archive, database)
    assert json.loads(manifest.read_bytes())["status"] == "completed"
    assert "PTS is missing, repeated or ambiguous" in caplog.text
    with closing(connect_database(database)) as db:
        assert db.execute("SELECT count(*) FROM canonical_frame").fetchone()[0] == 0
        assert db.execute("SELECT count(*) FROM model_run").fetchone()[0] == 0


def test_writer_supports_generated_h264_with_reordered_frames(generated):
    database, prepare = generated
    movie = database.parent / "generated-h264.mp4"
    subprocess.run([
        "ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=64x48:rate=24",
        "-frames:v", "48", "-c:v", "libx264", "-x264-params", "bframes=2:b-adapt=0", str(movie),
    ], check=True, timeout=60)
    archive = prepare("h264", source=movie)
    manifest = assess(archive, database)
    status, report = diagnostic(database, archive, manifest)
    assert status == 0, report
    assert report["coverage"] == {"completed": 2}


def test_editorial_parity_revisions_and_reopen_without_legacy_files(generated):
    from aeyes.analysis.directed_blocks import build_block_draft, save_block_draft
    from aeyes.analysis.directed_review import load_human_decisions
    from aeyes.project.dsa_editorial import (
        compare_dsa_editorial,
        find_dsa_editorial,
        persist_dsa_editorial,
        reopen_dsa_editorial,
    )

    database, prepare = generated
    archive = prepare("editorial", fps=4)
    root = archive.parent
    LocalModel.replies[:] = [True, False, True, False]
    manifest = assess(archive, database)
    session = replace(
        load_directed_review_session_from_archive(root, manifest), project_database=database
    )
    first, gap, third, last = [frame.frame_key for frame in session.frames]
    save_human_classification(session, gap, "cleared")
    overrides = {gap: "cut", last: "keep"}
    draft = build_block_draft(session, load_human_decisions(session), overrides)
    path = save_block_draft(session, draft)
    legacy = json.loads(path.read_bytes())
    before = database.read_bytes()
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as db:
        handoff = compare_dsa_editorial(db, root, manifest.parent, legacy)
        with pytest.raises(ValueError, match="differs"):
            compare_dsa_editorial(db, root, manifest.parent, dict(legacy, cut_frame_keys=[]))
        assert not db.execute("SELECT 1 FROM handoff").fetchone()
    assert database.read_bytes() == before

    with closing(connect_database(database)) as db:
        block = legacy["blocks"][0]["block_id"]
        save = persist_dsa_editorial(db, root, manifest.parent, path, block_thresholds={block: "2.75"})
        assert persist_dsa_editorial(
            db, root, manifest.parent, path, block_thresholds={block: "2.75"}
        ) == save
        original = reopen_dsa_editorial(db, save)
        assert find_dsa_editorial(db, handoff["review_scope_id"], 1) == save
        assert original["legacy_block"]["cut_frame_keys"] == [first, gap, third]
        assert original["legacy_block"]["editorial_overrides"] == overrides
        assert original["block_thresholds"] == {block: "2.75"}
        assert original["handoff"]["frames"][1]["review_decision"] == "CLEAR"
        assert original["handoff"]["frames"][1]["review_event_id"]
        with pytest.raises(sqlite3.IntegrityError, match="immutable"):
            db.execute("UPDATE dsa_editorial_revision SET snapshot_json='{}'")
        db.rollback()
    first_legacy = path.read_bytes()

    # Change the selected run and withdraw a review decision, then save new editorial intent.
    clear_human_classification(session, gap)
    LocalModel.replies[:] = [True, False, True, True]
    later_manifest = assess(archive, database, "other-model-run")
    later = load_directed_review_session_from_archive(root, later_manifest)
    revised = save_block_draft(later, build_block_draft(later, {}, {gap: "keep"}))
    with closing(connect_database(database)) as db:
        later_save = persist_dsa_editorial(
            db, root, later_manifest.parent, revised,
            block_thresholds={"block-0001": "1.25", "block-0002": "4.5"},
        )
        second = reopen_dsa_editorial(db, later_save)
        assert second["handoff"]["model_run_id"] != handoff["model_run_id"]
        assert second["handoff"]["review_scope_id"] == handoff["review_scope_id"]
        assert second["handoff"]["frames"][1]["review_decision"] == "WITHDRAW"
        assert second["legacy_block"]["keep_frame_keys"] == [gap]
        assert len(second["legacy_block"]["blocks"]) == 2
        assert second["block_thresholds"] == {"block-0001": "1.25", "block-0002": "4.5"}
        assert reopen_dsa_editorial(db, save) == original
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
    assert path.read_bytes() == first_legacy

    shutil.rmtree(root)
    Path(session.movie_path).unlink()
    before = database.read_bytes()
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as db:
        assert reopen_dsa_editorial(db, save) == original
        assert reopen_dsa_editorial(db, later_save) == second
    tool = Path(__file__).resolve().parents[2] / "tools/compare_directed_editorial_database.py"
    reopened = subprocess.run([
        sys.executable, str(tool), "--project-database", str(database), "--review-scope",
        handoff["review_scope_id"], "--revision-number", "1",
    ], check=True, capture_output=True, text=True, timeout=30)
    report = json.loads(reopened.stdout)
    assert report["status"] == "reopened"
    assert report["database_revision_id"] == save
    assert report["editorial"] == original
    assert database.read_bytes() == before


def test_editorial_opt_in_save_endpoint_and_rollback(generated, monkeypatch, caplog):
    import threading

    from aeyes.analysis.directed_review_server import create_directed_review_server
    from aeyes.project import dsa_editorial
    from tests.analysis.test_directed_review import _request

    database, prepare = generated
    archive = prepare("endpoint")
    manifest = assess(archive, database)
    session = replace(
        load_directed_review_session_from_archive(archive.parent, manifest),
        project_database=database, persist_editorial=True,
    )
    server = create_directed_review_server(session, token="test-secret")
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    def save():
        status, body = _request(
            server, "/api/blocks", token="test-secret", method="POST", body={"save": True}
        )
        assert status == 200
        return archive.parent / json.loads(body)["path"]

    try:
        saved = save()
        with closing(connect_database(database)) as db:
            assert db.execute("SELECT legacy_revision FROM dsa_editorial_revision").fetchone()[0] == 1
        original = dsa_editorial.reopen_dsa_editorial

        def fail_after_insert(*args):
            original(*args)
            raise sqlite3.OperationalError("simulated editorial rollback")

        with monkeypatch.context() as patch:
            patch.setattr(dsa_editorial, "reopen_dsa_editorial", fail_after_insert)
            failed = save()
        assert "simulated editorial rollback" in caplog.text
        assert saved.is_file() and failed.is_file()
        with closing(connect_database(database)) as db:
            assert db.execute("SELECT count(*) FROM block_builder_revision").fetchone()[0] == 1
            assert db.execute("SELECT count(*) FROM dsa_editorial_revision").fetchone()[0] == 1
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def test_writer_qualifies_selected_mkv_stream_and_reuses_decode(generated, monkeypatch):
    from aeyes.analysis.pass2_handoff import load_pass2_input
    from aeyes.analysis.pass2_models import Pass2Error

    database, prepare = generated
    movie = database.parent / "two-offset-streams.mkv"
    subprocess.run([
        "ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi",
        "-i", "color=c=red:size=64x48:rate=4:duration=2", "-f", "lavfi",
        "-i", "testsrc2=size=80x64:rate=4:duration=2", "-map", "0:v", "-map", "1:v",
        "-c:v", "ffv1", "-output_ts_offset", "3", str(movie),
    ], check=True, timeout=60)
    archive = prepare("offset", source=movie, video_stream_index=1)
    manifest = assess(archive, database)
    status, report = diagnostic(database, archive, manifest)
    assert status == 0, report
    payload = json.loads(archive.read_bytes())
    assert [frame["pts"] for frame in payload["frames"]] == [3000, 3500]
    assert [frame["width"] for frame in payload["frames"]] == [80, 80]
    assert payload["database_sampling"]["stream_index"] == 1
    assert Decimal(payload["database_sampling"]["movie_timeline_origin_seconds"]) == 3
    assert [Decimal(frame["actual_timestamp"]) for frame in payload["frames"]] == [0, Decimal("0.5")]
    with pytest.raises(Pass2Error, match="primary-video"):
        load_pass2_input(archive.parent, 1)

    def no_full_decode(*args, **kwargs):
        pytest.fail("A second scene on the verified stream must reuse the recorded observation")

    from aeyes.project import pass2_evidence

    monkeypatch.setattr(pass2_evidence, "_software_decode_timing", no_full_decode)
    second_archive = prepare("later-offset", "0.5", source=movie, video_stream_index=1)
    second_run = assess(second_archive, database)
    status, report = diagnostic(database, second_archive, second_run)
    assert status == 0, report
    with closing(connect_database(database)) as db:
        assert db.execute("SELECT count(*) FROM pass2_decode_evidence").fetchone()[0] == 1


def test_pass2_qualification_replays_exact_intent_after_edits_and_archive_loss(generated):
    from aeyes.analysis.directed_blocks import build_block_draft, save_block_draft
    from aeyes.analysis.directed_review import load_human_decisions
    from aeyes.analysis.pass2_handoff import load_pass2_input
    from aeyes.analysis.pass2_models import Pass2Error
    from aeyes.analysis.pass2_orchestrator import Pass2RunConfig, run_pass2
    from aeyes.analysis.pass2_scdet import ScdetBoundaryConfig
    from aeyes.project.dsa_editorial import persist_dsa_editorial
    from aeyes.project.pass2_editorial import export_pass2_editorial_result
    from aeyes.project.pass2_outputs import reconstruct_pass2_edl, reconstruct_pass2_preview
    from aeyes.project.pass2_workflow import (
        compare_pass2_workflow,
        open_pass2_readonly,
        persist_pass2_workflow,
    )

    class BoundaryModel:
        max_images = 3
        model = "boundary-stub"

        def _request_json(self, method, path, request):
            assert (method, path) == ("POST", "/api/chat")
            assert len(request["messages"][1]["images"]) == 3
            return {"message": {"content": ' {"classification":"flagged"} '}}

    database, prepare = generated
    archive = prepare("pass2")
    LocalModel.replies[:] = [False, True]
    manifest = assess(archive, database)
    session = replace(
        load_directed_review_session_from_archive(archive.parent, manifest), project_database=database
    )
    movie = Path(session.movie_path)
    first = session.frames[0].frame_key
    save_human_classification(session, first, "cleared")
    path = save_block_draft(session, build_block_draft(session, load_human_decisions(session)))
    with closing(connect_database(database)) as db:
        revision_id = persist_dsa_editorial(db, archive.parent, manifest.parent, path)

    save_human_classification(session, first, "flagged")
    with pytest.raises(Pass2Error, match="Content decisions changed"):
        load_pass2_input(archive.parent, 1, manifest_path=manifest)
    before = database.read_bytes()
    run = run_pass2(
        archive.parent, 1, Pass2RunConfig(
            run_id="qualify", decoder="software", scdet=ScdetBoundaryConfig(threshold=Decimal(100))
        ), analyzer=BoundaryModel(), project_database=database, editorial_revision_id=revision_id,
        source_manifest_path=manifest,
    )
    assert run.status == "completed"
    legacy_edl = movie.with_suffix(".edl").read_bytes()
    with closing(open_pass2_readonly(database)) as db:
        identity, candidate = compare_pass2_workflow(db, run.output_directory)
        assert identity
        stored = candidate["workflow"]["manifest"]["database_editorial"]["pins"]
        assert stored["block_builder_revision_id"] == revision_id
        assert stored["review_event_ids"][0]
        assert [item["status"] for item in candidate["parity"]] == [
            "matched", "exact_contract_adjustment",
        ]
        interval, = candidate["intervals"]
        assert (interval["start_pts"], interval["end_pts"]) == (250, 750)
        assert interval["start_boundary"]["method"] == "vision"
        evidence = candidate["workflow"]["blocks"][0]["boundaries"]["start"]["vision"]
        attempt, = evidence["attempts"]
        assert attempt["response"]["message"]["content"] == ' {"classification":"flagged"} '
        assert all(len(value) == 64 for value in attempt["image_sha256"])
        assert interval["end_boundary"]["fallback_reference_frame_id"]
    assert database.read_bytes() == before

    artifact = next((run.output_directory / "blocks").glob("*.json"))
    original = artifact.read_bytes()
    artifact.write_bytes(original + b" ")
    with closing(open_pass2_readonly(database)) as db, pytest.raises(ValueError, match="changed"):
        compare_pass2_workflow(db, run.output_directory)
    artifact.write_bytes(original)
    with closing(connect_database(database)) as db:
        with pytest.raises(ValueError, match="comparison changed"):
            persist_pass2_workflow(db, run.output_directory, "wrong")
        assert not db.execute("SELECT 1 FROM pass2_editorial_result").fetchone()
        assert persist_pass2_workflow(db, run.output_directory, identity) == identity
        assert persist_pass2_workflow(db, run.output_directory, identity) == identity
        assert db.execute("SELECT count(*) FROM pass2_editorial_result").fetchone()[0] == 1
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            db.execute("DELETE FROM pass2_editorial_result")
        db.rollback()

    LocalModel.replies[:] = [True, True]
    later_manifest = assess(archive, database, "other-model-run")
    later = load_directed_review_session_from_archive(archive.parent, later_manifest)
    later_path = save_block_draft(later, build_block_draft(later, load_human_decisions(later)))
    with closing(connect_database(database)) as db:
        later_id = persist_dsa_editorial(db, archive.parent, later_manifest.parent, later_path)
    assert later_id != revision_id

    shutil.rmtree(archive.parent)
    copy = database.with_name("recovered.aeyes")
    shutil.copyfile(database, copy)
    database.unlink()
    with closing(open_pass2_readonly(copy)) as db:
        exported = json.loads(export_pass2_editorial_result(db, identity))
        assert exported == {**candidate, "result_id": identity}
        assert reconstruct_pass2_edl(db, identity) == "00:00:00.250 00:00:00.750 0\n"
        destination = copy.with_suffix(".mp4")
        rendered = reconstruct_pass2_preview(db, identity, movie, destination)
        assert rendered.path == destination and destination.stat().st_size > 0
        with pytest.raises(FileExistsError):
            reconstruct_pass2_preview(db, identity, movie, destination)
        movie.unlink()
        assert reconstruct_pass2_edl(db, identity).endswith("00:00:00.750 0\n")
    assert movie.with_suffix(".edl").read_bytes() == legacy_edl


def test_pass2_shot_evidence_and_keep_only_revision(generated):
    from aeyes.analysis.directed_blocks import build_block_draft, save_block_draft
    from aeyes.analysis.pass2_orchestrator import Pass2RunConfig, run_pass2
    from aeyes.project.dsa_editorial import persist_dsa_editorial
    from aeyes.project.pass2_outputs import reconstruct_pass2_edl
    from aeyes.project.pass2_workflow import compare_pass2_workflow, persist_pass2_workflow

    database, prepare = generated
    movie = database.with_suffix(".mkv")
    subprocess.run([
        "ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi",
        "-i", "color=black:size=64x48:rate=4",
        "-vf", "drawbox=color=white:t=fill:enable='gte(n,1)'",
        "-frames:v", "8", "-c:v", "ffv1", str(movie),
    ], check=True, timeout=60)
    archive = prepare("shot", source=movie)
    LocalModel.replies[:] = [False, True]
    model_manifest = assess(archive, database)
    session = load_directed_review_session_from_archive(archive.parent, model_manifest)
    path = save_block_draft(session, build_block_draft(session, {}))
    with closing(connect_database(database)) as db:
        revision = persist_dsa_editorial(db, archive.parent, model_manifest.parent, path)

    result = run_pass2(
        archive.parent, 1, Pass2RunConfig(run_id="shot", decoder="software"),
        project_database=database, editorial_revision_id=revision,
        source_manifest_path=model_manifest,
    )
    assert result.status == "completed"
    with closing(connect_database(database)) as db:
        identity, exact = compare_pass2_workflow(db, result.output_directory)
        start = exact["intervals"][0]["start_boundary"]
        assert start["method"] == "scdet" and start["executable_pts"] == 250
        assert exact["workflow"]["blocks"][0]["boundaries"]["start"]["vision"]["attempts"] == []
        assert persist_pass2_workflow(db, result.output_directory, identity) == identity

    keep = build_block_draft(session, {}, {frame.frame_key: "keep" for frame in session.frames})
    path = save_block_draft(session, keep)
    with closing(connect_database(database)) as db:
        revision = persist_dsa_editorial(db, archive.parent, model_manifest.parent, path)
    result = run_pass2(
        archive.parent, 2, Pass2RunConfig(run_id="keep-only", decoder="software"),
        project_database=database, editorial_revision_id=revision,
        source_manifest_path=model_manifest,
    )
    assert result.status == "completed" and result.total_blocks == 0
    with closing(connect_database(database)) as db:
        identity, exact = compare_pass2_workflow(db, result.output_directory)
        assert exact["intervals"] == []
        assert persist_pass2_workflow(db, result.output_directory, identity) == identity
        assert reconstruct_pass2_edl(db, identity) == ""


@pytest.mark.parametrize("ambiguous", [False, True])
def test_hardware_writer_pins_census_and_preserves_legacy_on_rejection(generated, monkeypatch, ambiguous):
    from aeyes.project import dsa_writer
    from aeyes.video import d3d11va_occurrences, sampler

    database, prepare = generated
    builds = "fixture FFmpeg build"
    calls = []

    def census(movie):
        calls.append(movie)
        ticks = [0, 250, 500, 750, 1000, 1250, 1500, 1750]
        if ambiguous:
            ticks.insert(1, 0)
        return ticks, {
            "schema_version": 2,
            "status": "unsupported" if ambiguous else "compatible",
            "ffmpeg_build": builds,
            "stream_index": 0,
            "time_base": [1, 1000],
            "source_sampled_sha256": d3d11va_occurrences.fingerprint_file(movie).sampled_sha256,
            "start_pts": 0,
        }

    def frames(movie, schedule, decoder):
        assert decoder == "d3d11va"
        return sampler.iter_scheduled_frames(movie, schedule, "software")

    def metadata(movie, schedule, decoder):
        assert decoder == "d3d11va"
        return sampler.iter_scheduled_frame_metadata(movie, schedule, "software")

    monkeypatch.setattr(d3d11va_occurrences, "ffmpeg_build", lambda: builds)
    monkeypatch.setattr(dsa_writer, "ffmpeg_build", lambda: builds)
    monkeypatch.setattr(dsa_writer, "observe_d3d11va_occurrences", census)
    monkeypatch.setattr(directed_scene, "iter_scheduled_frames", frames)
    monkeypatch.setattr(dsa_writer, "iter_scheduled_frames", frames)
    monkeypatch.setattr(dsa_writer, "iter_scheduled_frame_metadata", metadata)

    for name, start in (("hw-first", "0"), ("hw-next", "0.5")):
        archive = prepare(name, start, decoder="d3d11va")
        run = assess(archive, database)
        assert json.loads(run.read_bytes())["status"] == "completed"
        if not ambiguous:
            assert compare(database, archive, run).frames
    assert len(calls) == 1
    with closing(connect_database(database)) as db:
        assert db.execute("SELECT count(*) FROM pass2_decode_evidence").fetchone()[0] == 1
        assert db.execute("SELECT count(*) FROM pass2_ambiguous_pts").fetchone()[0] == int(ambiguous)
        expected = [] if ambiguous else [("d3d11va",)]
        assert [tuple(row) for row in db.execute("SELECT DISTINCT decoder FROM frame_acquisition")] == expected
