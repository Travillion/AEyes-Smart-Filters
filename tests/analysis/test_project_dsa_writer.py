import json
import shutil
import sqlite3
import subprocess
import sys
from contextlib import closing
from dataclasses import replace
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

    def prepare(name, start="0", source=movie, qualify_database=True):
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
            source, spec, tmp_path / name, fps=2, decoder="software",
            qualify_database=qualify_database,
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
