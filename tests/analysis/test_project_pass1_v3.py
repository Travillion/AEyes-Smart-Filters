import json
import shutil
import subprocess
from contextlib import closing
from decimal import Decimal

import pytest

from aeyes.analysis.artifacts import MovieIdentity, ProcessingMetadata
from aeyes.analysis.ollama_pass1_v3 import LocalOllamaPass1V3Analyzer
from aeyes.analysis.pass1_v3_movie_orchestrator import run_pass1_v3_movie
from aeyes.analysis.pass1_v3_window_processor import Pass1V3WindowProcessor
from aeyes.analysis.review import clear_review_decision, save_review_decision
from aeyes.analysis.review_v3 import load_review_session_v3
from aeyes.analysis.selection_planner import SelectionRate, SelectionSchedule
from aeyes.analysis.window_budget import Pass1ImageBudget, derive_non_overlapping_pass1_window_plan
from aeyes.project.creation import create_project_database
from aeyes.project.database import connect_database
from aeyes.project.pass1_v3 import compare_pass1_v3, persist_pass1_v3, pin_pass1_source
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
        assert database.read_bytes() == before
        clear_review_decision(session, first.observation_id)
        assert persist_pass1_v3(db, output)["reviewed_observations"] == 1
        heads = db.execute(
            "SELECT frame_id,review_scope_id,decision,notes FROM human_assessment ORDER BY rowid"
        ).fetchall()
        assert [row[2] for row in heads] == ["keep", "reject", "WITHDRAW"]
        assert len({row[0] for row in heads}) == 1
        assert len({row[1] for row in heads}) == 2
        assert json.loads(heads[0][3])["corrected_category"] == "gore"
        assert db.execute("SELECT count(*) FROM run_frame_coverage").fetchone()[0] == 4
        assert db.execute("SELECT count(*) FROM model_assessment").fetchone()[0] == 2
        assert verify_database(db).ok
