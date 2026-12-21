"""Compare actual legacy fixtures to v1 in disposable databases."""

import hashlib
import json
import sqlite3
from contextlib import closing
from dataclasses import replace
from decimal import Decimal

import pytest

from aeyes.analysis.directed_blocks import build_block_draft
from aeyes.analysis.directed_scene import _parse_assessment
from aeyes.analysis.pass2_boundary_resolution import _fallback_boundary
from aeyes.analysis.pass2_handoff import load_pass2_input
from aeyes.analysis.pass2_kodi_edl import render_kodi_edl
from aeyes.analysis.pass2_planner import plan_pass2_boundaries
from aeyes.project.database import connect_database, initialize_database
from aeyes.project.editorial import validate_editorial_chain
from aeyes.project.verification import verify_database
from tests.analysis.test_pass1_artifacts_v3 import _artifact
from tests.analysis.test_pass2_planner import _archive
from tests.test_project_database import (
    _export_recipe,
    _insert_dsa_model_run_fixture,
    _insert_pass2_fixture,
)


def _snapshot(root):
    return {
        path.relative_to(root): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in root.rglob("*.json")
    }


@pytest.mark.parametrize("include_gap", [False, True])
def test_legacy_gap_choices_and_keep_bounded_tasks(tmp_path, include_gap):
    root, _, saved, frames = _archive(
        tmp_path, ["cleared", "flagged", "cleared", "flagged", "cleared"]
    )
    original = _snapshot(root)
    inputs = load_pass2_input(root, 1)
    if include_gap:
        draft = build_block_draft(inputs.session, {}, {frames[2]["frame_key"]: "cut"})
        inputs = replace(inputs, draft=draft)
    else:
        draft = saved
    plan = plan_pass2_boundaries(inputs)
    assert len(plan.blocks) == (1 if include_gap else 2)

    keys = {frame["frame_key"]: frame for frame in frames}
    included = set(draft.cut_frame_keys)
    with closing(connect_database(tmp_path / "comparison.aeyes")) as db:
        initialize_database(db)
        _insert_pass2_fixture(
            db,
            frames=[
                (frame["frame_id"], frame["pts"], "CUT" if key in included else "KEEP")
                for key, frame in keys.items()
            ],
        )
        assert db.execute(
            "SELECT decision FROM block_builder_decision WHERE frame_id='frame-2'"
        ).fetchone()[0] == ("CUT" if include_gap else "KEEP")
        for ordinal, task in enumerate(
            task for block in plan.blocks for task in (block.start_task, block.end_task)
        ):
            keep = keys[task.keep_reference_frame_key]
            cut = keys[task.cut_reference_frame_key]
            assert task.keep_reference_timestamp == Decimal(keep["pts"]) / 1000
            assert task.cut_reference_timestamp == Decimal(cut["pts"]) / 1000
            db.execute(
                """INSERT INTO pass2_boundary_task(
                       boundary_task_id,pass2_run_id,boundary_type,keep_frame_id,cut_frame_id,ordinal
                   ) VALUES (?,'p2',?,?,?,?)""",
                (f"task-{ordinal}", task.side.value, keep["frame_id"], cut["frame_id"], ordinal),
            )
        db.execute("UPDATE pass2_run SET status='running',started_at='2026-12-20T00:00:00Z'")
        start = plan.blocks[0].start_task
        seconds, reason = _fallback_boundary(start)
        assert seconds == start.keep_reference_timestamp and reason == "defaulted_to_keep"
        with pytest.raises(sqlite3.IntegrityError):
            db.execute(
                "INSERT INTO pass2_boundary_result VALUES ('r','task-0','block_builder_fallback','frame-0',NULL)"
            )
        for index, block in enumerate(plan.blocks):
            end = block.end_task
            assert _fallback_boundary(end) == (end.keep_reference_timestamp, "defaulted_to_keep")
            cut = keys[block.start_task.cut_reference_frame_key]
            keep = keys[end.keep_reference_frame_key]
            db.executemany(
                "INSERT INTO pass2_boundary_result VALUES (?,?,?,?,NULL)",
                [
                    (f"start-{index}", f"task-{2 * index}", "scdet", cut["frame_id"]),
                    (
                        f"end-{index}",
                        f"task-{2 * index + 1}",
                        "block_builder_fallback",
                        keep["frame_id"],
                    ),
                ],
            )
            db.execute(
                "INSERT INTO pass2_cut_interval VALUES (?,'p2',?,?,?,?,1,1000,?)",
                (
                    f"interval-{index}",
                    f"start-{index}",
                    f"end-{index}",
                    cut["pts"],
                    keep["pts"],
                    index,
                ),
            )
        validate_editorial_chain(db, "p2")
    assert _snapshot(root) == original


def test_legacy_all_cut_scene_edge_has_no_database_keep_reference(tmp_path):
    root, _, _, frames = _archive(tmp_path, ["flagged", "flagged"])
    original = _snapshot(root)
    [block] = plan_pass2_boundaries(load_pass2_input(root, 1)).blocks
    assert block.start_task.keep_reference_frame_key is None
    assert _fallback_boundary(block.end_task) == (Decimal(10), "defaulted_to_range_limit")
    with closing(connect_database(tmp_path / "comparison.aeyes")) as db:
        initialize_database(db)
        _insert_pass2_fixture(
            db, frames=[(frame["frame_id"], frame["pts"], "CUT") for frame in frames]
        )
        with pytest.raises(sqlite3.IntegrityError):
            db.execute(
                """INSERT INTO pass2_boundary_task(boundary_task_id,pass2_run_id,boundary_type,
                         keep_frame_id,cut_frame_id) VALUES ('t','p2','start',NULL,'frame-0')"""
            )
    assert _snapshot(root) == original


def test_pass1_fixture_preserves_empty_target_and_request_local_ids():
    payload = _artifact().to_dict()
    raw = json.loads(payload["raw_response"])["frame_assessments"]
    assert raw[0] == {"frame_id": "F001", "category_assessments": []}
    assert raw[1]["category_assessments"][0]["category"] == "gore"
    assert payload["input_manifest"]["images"][-1] == {"role": "target", "frame_id": "F002"}
    assert payload["submitted_frames"][-1]["source_frame_index"] == 23


def test_kodi_quantization_and_merging_cannot_supply_exact_database_intervals():
    separate = [(Decimal("1.0001"), Decimal("2.0001")), (Decimal("2.0002"), Decimal("3.0001"))]
    merged = [(Decimal(1), Decimal(3))]
    assert render_kodi_edl(separate) == render_kodi_edl(merged) == "00:00:01.000 00:00:03.000 0\n"


def test_missing_derived_export_preserves_registered_editorial_semantics(tmp_path):
    db, _ = _export_recipe()
    with closing(db):
        before = db.execute("SELECT * FROM block_builder_decision ORDER BY frame_id").fetchall()
        report = verify_database(db, asset_root=tmp_path / "removed")
        assert report.ok
        assert "ASSET_ROOT_UNAVAILABLE" in {finding.code for finding in report.findings}
        assert (
            db.execute("SELECT * FROM block_builder_decision ORDER BY frame_id").fetchall()
            == before
        )


def test_dsa_conflicting_runs_preserve_independent_review_history(tmp_path):
    with closing(connect_database(tmp_path / "comparison.aeyes")) as db:
        initialize_database(db)
        _insert_dsa_model_run_fixture(db)
        db.executescript("""
            INSERT INTO frame_acquisition(acquisition_id,frame_id,source_revision_id,status,actual_pts)
            VALUES('a','f','s','acquired',0);
            INSERT INTO review_scope(review_scope_id,scope_type,target_revision_id,definition_hash)
            VALUES ('scope','dsa_target','target-r1','scope-hash');
            INSERT INTO human_assessment(human_assessment_id,frame_id,review_scope_id,decision)
            VALUES ('observed','f','scope','FLAG');
            INSERT INTO dsa_request(
                dsa_request_id,project_id,source_revision_id,target_revision_id,input_frame_set_id
            ) VALUES ('second','p','s','target-r1','fs');
            INSERT INTO model_run(
                model_run_id,project_id,source_revision_id,workflow_type,input_frame_set_id,
                dsa_request_id,target_revision_id,model_name
            ) VALUES ('later','p','s','dsa','fs','second','target-r1','test-model');
        """)
        for run, visible in (("run", True), ("later", False)):
            response = json.dumps(
                {
                    "frame_assessments": [
                        {"frame_id": "f", "visible": visible, "reason": "Synthetic observation"}
                    ]
                }
            )
            [parsed] = _parse_assessment(response, ["f"])
            db.execute("UPDATE model_run SET status='running' WHERE model_run_id=?", (run,))
            db.execute(
                """INSERT INTO model_invocation(invocation_id,model_run_id,attempt_number,status)
                   VALUES(?,?,1,'submitted')""",
                (run, run),
            )
            db.execute("INSERT INTO invocation_frame VALUES(?,?,'f','a','assessed')", (run, run))
            db.execute(
                """INSERT INTO model_assessment(assessment_id,invocation_frame_id,assessment_type,visible)
                   VALUES(?,?,'dsa',?)""",
                (run, run, parsed["visible"]),
            )
            finish = "UPDATE model_invocation SET status='completed',response_text=? WHERE invocation_id=?"
            opaque = response.replace('"f"', '"F001"')
            assert _parse_assessment(opaque, ["F001"])[0]["visible"] is visible
            with pytest.raises(sqlite3.IntegrityError):
                db.execute(finish, (opaque, run))
            db.execute(finish, (response, run))
            db.execute(
                "INSERT INTO run_frame_coverage VALUES(?,?,'f',?,'completed')", (run, run, run)
            )
            db.execute(
                "UPDATE model_run SET status='completed',completed_at=? WHERE model_run_id=?",
                ("2026-12-20T00:00:00Z", run),
            )
        assert db.execute("SELECT decision FROM human_assessment").fetchone()[0] == "FLAG"
        db.execute("""
            INSERT INTO human_assessment(human_assessment_id,frame_id,review_scope_id,decision,
                                         supersedes_assessment_id)
            VALUES ('corrected','f','scope','CLEAR','observed')
        """)
        assert [
            row[0] for row in db.execute("SELECT decision FROM human_assessment ORDER BY rowid")
        ] == ["FLAG", "CLEAR"]
        assert db.execute("SELECT count(*) FROM run_frame_coverage").fetchone()[0] == 2


def test_directed_review_snapshot_replaces_and_withdraws_classification(tmp_path):
    from aeyes.analysis.directed_review import (
        archive_decisions_path,
        clear_human_classification,
        load_human_decisions,
        save_human_classification,
    )

    root, _, _, frames = _archive(tmp_path, ["cleared", "flagged", "cleared"])
    session = load_pass2_input(root, 1).session
    original = _snapshot(root)
    key = frames[1]["frame_key"]
    save_human_classification(session, key, "cleared")
    assert load_human_decisions(session)[key].classification == "cleared"
    save_human_classification(session, key, "flagged")
    latest = json.loads(archive_decisions_path(session).read_text(encoding="utf-8"))
    assert latest["decisions"][key]["classification"] == "flagged"
    assert set(latest["decisions"][key]) == {"classification", "updated_at"}
    clear_human_classification(session, key)
    assert key not in load_human_decisions(session)
    after = _snapshot(root)
    assert all(after[path] == digest for path, digest in original.items())
