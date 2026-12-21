"""Compare actual legacy fixtures to v1 in disposable databases."""

import hashlib
import json
import sqlite3
from contextlib import closing
from dataclasses import replace
from decimal import Decimal
from fractions import Fraction

import pytest

from aeyes.analysis.directed_blocks import build_block_draft, save_block_draft
from aeyes.analysis.directed_review import (
    archive_decisions_path,
    clear_human_classification,
    effective_classification,
    load_human_decisions,
    save_human_classification,
)
from aeyes.analysis.directed_scene import _parse_assessment
from aeyes.analysis.pass2_boundary_resolution import _fallback_boundary
from aeyes.analysis.pass2_handoff import load_pass2_input
from aeyes.analysis.pass2_kodi_edl import render_kodi_edl
from aeyes.analysis.pass2_planner import plan_pass2_boundaries
from aeyes.analysis.review import (
    clear_review_decision,
    load_review_decisions,
    load_review_session,
    save_review_decision,
)
from aeyes.project.database import connect_database, initialize_database
from aeyes.project.editorial import validate_editorial_chain
from aeyes.project.semantics import frame_set_hash
from aeyes.project.verification import (
    LegacyResponseTarget,
    compare_legacy_response,
    verify_database,
)
from tests.analysis.test_pass1_artifacts_v3 import _artifact, write_pass1_v3_window_artifact
from tests.analysis.test_pass2_planner import _archive
from tests.analysis.test_review_v3 import _Analyzer, _run_context, _run_pass1
from tests.test_project_database import (
    _export_recipe,
    _insert_dsa_model_run_fixture,
    _insert_minimal_source,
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


def test_block_revision_preserves_explicit_keep_with_identical_cut_geometry(tmp_path):
    root, _, _, frames = _archive(tmp_path, ["cleared", "flagged", "cleared", "flagged", "cleared"])
    first = load_pass2_input(root, 1)
    key = frames[2]["frame_key"]
    explicit = build_block_draft(first.session, {}, {key: "keep"})
    path = save_block_draft(first.session, explicit)
    snapshot = _snapshot(root)
    second = load_pass2_input(root, 2)
    assert first.revision_sha256 != second.revision_sha256
    assert first.draft.decision_fingerprint == second.draft.decision_fingerprint
    assert first.draft.cut_frame_keys == second.draft.cut_frame_keys
    assert first.draft.keep_frame_keys == second.draft.keep_frame_keys
    assert not first.draft.frames[2].editorial_override
    assert second.draft.frames[2].editorial_override
    assert json.loads(path.read_bytes())["editorial_overrides"] == {key: "keep"}
    assert _snapshot(root) == snapshot


def test_pass2_requested_envelope_and_actual_reference_are_distinct(tmp_path):
    root, _, _, _ = _archive(tmp_path, ["cleared", "flagged", "cleared"])
    snapshot = _snapshot(root)
    inputs = load_pass2_input(root, 1)
    # Inject a decoding delay at each requested sample without modifying either manifest.
    frames = tuple(
        replace(frame, actual_timestamp=frame.requested_timestamp + Decimal("0.02"),
                pts=frame.pts + 20)
        for frame in inputs.session.frames
    )
    [plan] = plan_pass2_boundaries(replace(inputs, session=replace(inputs.session, frames=frames))).blocks
    assert (plan.start_task.envelope.start, plan.start_task.envelope.end) == (Decimal(0), Decimal(1))
    assert (plan.end_task.envelope.start, plan.end_task.envelope.end) == (Decimal(1), Decimal(2))
    assert plan.start_task.cut_reference_timestamp == Decimal("1.02")
    assert _fallback_boundary(plan.start_task) == (Decimal("0.02"), "defaulted_to_keep")
    assert _fallback_boundary(plan.end_task) == (Decimal("2.02"), "defaulted_to_keep")
    assert not plan.end_task.envelope.contains(Decimal("2.02"))
    assert _snapshot(root) == snapshot


def test_pass1_fixture_preserves_empty_target_and_request_local_ids():
    payload = _artifact().to_dict()
    raw = json.loads(payload["raw_response"])["frame_assessments"]
    assert raw[0] == {"frame_id": "F001", "category_assessments": []}
    assert raw[1]["category_assessments"][0]["category"] == "gore"
    assert payload["input_manifest"]["images"][-1] == {"role": "target", "frame_id": "F002"}
    assert payload["submitted_frames"][-1]["source_frame_index"] == 23


def test_compare_pass1_response_with_original_taxonomy_and_acquisitions(tmp_path):
    artifact = _artifact()
    path = write_pass1_v3_window_artifact(tmp_path, artifact)
    original = _snapshot(tmp_path)
    payload = json.loads(path.read_bytes())
    assert payload["input_manifest"]["images"] == [
        {"role": "target", "frame_id": f"F00{index}"} for index in (1, 2)
    ]
    base = Fraction(1, 1000)
    targets = [
        LegacyResponseTarget("F001", "a1", 17, base, Fraction("1.25")),
        LegacyResponseTarget("F002", "a2", 23, base, Fraction("4.5")),
    ]
    with closing(connect_database(tmp_path / "comparison.aeyes")) as db:
        initialize_database(db)
        _insert_minimal_source(db)
        db.executescript("""
            INSERT INTO canonical_frame VALUES ('f1','p','s','v',17), ('f2','p','s','v',23);
            INSERT INTO frame_acquisition(acquisition_id,frame_id,source_revision_id,
                requested_time_num,requested_time_den,actual_pts,status)
                VALUES ('a1','f1','s',5,4,17,'acquired'), ('a2','f2','s',9,2,23,'acquired');
            INSERT INTO frame_set(frame_set_id,project_id,source_revision_id,purpose)
                VALUES ('fs','p','s','pass1_window_input');
            INSERT INTO frame_set_member VALUES ('fs',0,'f1'), ('fs',1,'f2');
        """)
        digest = frame_set_hash("p", "s", "pass1_window_input", [
            {"ordinal": index, "stream_id": "v", "pts": target.pts}
            for index, target in enumerate(targets)
        ])
        db.execute("UPDATE frame_set SET status='sealed', member_count=2, semantic_hash=?", (digest,))
        db.executescript("""
            INSERT INTO taxonomy(taxonomy_id,name) VALUES ('tx','AEyes');
            INSERT INTO taxonomy_revision VALUES ('tr','tx',1,'{}');
            INSERT INTO taxonomy_category VALUES ('g','tr','gore');
            INSERT INTO pass1_scan_profile VALUES ('profile','p','Test');
            INSERT INTO pass1_scan_profile_revision VALUES ('pr','profile',1,'tr','{}');
            INSERT INTO pass1_scan(pass1_scan_id,project_id,source_revision_id,
                profile_revision_id,input_frame_set_id) VALUES ('scan','p','s','pr','fs');
            INSERT INTO model_run(model_run_id,project_id,source_revision_id,workflow_type,
                input_frame_set_id,pass1_scan_id,profile_revision_id,model_name)
                VALUES ('run','p','s','pass1','fs','scan','pr','test');
            UPDATE model_run SET status='running';
            INSERT INTO model_invocation(invocation_id,model_run_id,attempt_number,status)
                VALUES ('i','run',1,'submitted');
            INSERT INTO invocation_frame VALUES
                ('i1','i','f1','a1','assessed'), ('i2','i','f2','a2','assessed');
            INSERT INTO model_assessment(assessment_id,invocation_frame_id,assessment_type,category_id)
                VALUES ('finding','i2','pass1','g');
        """)
        raw = payload["raw_response"]
        statement = "UPDATE model_invocation SET status='completed',response_text=?"
        with pytest.raises(sqlite3.IntegrityError, match="response mapping"):
            db.execute(statement, (raw,))
        db.execute(statement, (raw.replace('"F001"', '"f1"').replace('"F002"', '"f2"'),))
        db.commit()
        db.execute("PRAGMA query_only=ON")
        before = db.total_changes
        kwargs = {"source_revision_id": "s", "stream_id": "v", "targets": targets}
        compare_legacy_response(db, "i", response_text=raw, **kwargs)
        for changed in (
            raw.replace('"gore"', '"Gore"'),
            raw.replace('"suspicious"', '"qualifying"'),
            raw.replace('"Possible injury', '"Visible injury'),
            raw.replace('"F001"', '"F002"'),
            raw.replace('"category":"gore"', '"category":"nudity","category":"gore"'),
        ):
            with pytest.raises(ValueError):
                compare_legacy_response(db, "i", response_text=changed, **kwargs)
        assert db.total_changes == before
        assert not db.in_transaction
    assert _snapshot(tmp_path) == original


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
            INSERT INTO frame_acquisition(acquisition_id,frame_id,source_revision_id,status,actual_pts,
                                          requested_time_num,requested_time_den)
            VALUES ('a','f','s','acquired',0,0,1), ('later-a','f','s','acquired',0,1,1000);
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
        for run, visible, acquisition, requested in (
            ("run", True, "a", Fraction(0)),
            ("later", False, "later-a", Fraction(1, 1000)),
        ):
            response = json.dumps(
                {
                    "frame_assessments": [
                        {"frame_id": "f", "visible": visible, "reason": "Synthetic observation"}
                    ]
                }
            )
            [parsed] = _parse_assessment(response, ["f"])
            db.execute("UPDATE model_run SET status='running' WHERE model_run_id=?", (run,))
            db.executemany(
                """INSERT INTO model_invocation(invocation_id,model_run_id,attempt_number,status,
                                                request_json)
                   VALUES(?,?,?,'submitted',?)""",
                [
                    (f"{run}-retry", run, 1, '{"batch_index":0,"session_number":1,"attempt_number":1}'),
                    (run, run, 2, '{"batch_index":0,"session_number":2,"attempt_number":2}'),
                ],
            )
            malformed = '  {"frame_assessments": [\n'
            db.execute(
                "UPDATE model_invocation SET status='invalid',response_text=? WHERE invocation_id=?",
                (malformed, f"{run}-retry"),
            )
            db.execute(
                "INSERT INTO invocation_frame VALUES(?,?,'f',?,'assessed')", (run, run, acquisition)
            )
            with pytest.raises(sqlite3.IntegrityError, match="UNIQUE"):
                db.execute(
                    "INSERT INTO invocation_frame VALUES('duplicate',?,'f',?,'assessed')",
                    (run, acquisition),
                )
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
            target = LegacyResponseTarget("F001", acquisition, 0, Fraction(1, 1000), requested)
            compare_legacy_response(
                db, run, source_revision_id="s", stream_id="v", response_text=opaque, targets=[target]
            )
            with pytest.raises(ValueError, match="differs from the stored response"):
                compare_legacy_response(
                    db, run, source_revision_id="s", stream_id="v",
                    response_text=opaque.replace("true" if visible else "false", str(int(visible))),
                    targets=[target],
                )
            with pytest.raises(ValueError, match="does not match the acquisition"):
                compare_legacy_response(
                    db, run, source_revision_id="s", stream_id="v", response_text=opaque,
                    targets=[replace(target, requested_time=Fraction(123))],
                )
            assert db.execute(
                "SELECT response_text FROM model_invocation WHERE invocation_id=?", (f"{run}-retry",)
            ).fetchone()[0] == malformed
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
    root, _, _, frames = _archive(tmp_path, ["cleared", "flagged", "cleared"])
    session = load_pass2_input(root, 1).session
    original = _snapshot(root)
    key = frames[1]["frame_key"]
    save_human_classification(session, key, "cleared")
    assert load_human_decisions(session)[key].classification == "cleared"
    assert effective_classification(session.frames[1], load_human_decisions(session)) == "cleared"
    save_human_classification(session, key, "flagged")
    latest = json.loads(archive_decisions_path(session).read_text(encoding="utf-8"))
    assert latest["decisions"][key]["classification"] == "flagged"
    assert set(latest["decisions"][key]) == {"classification", "updated_at"}
    clear_human_classification(session, key)
    assert key not in load_human_decisions(session)
    assert effective_classification(session.frames[1], load_human_decisions(session)) == "flagged"
    after = _snapshot(root)
    assert all(after[path] == digest for path, digest in original.items())


def test_overlapping_archives_keep_conflicting_flags_local(tmp_path):
    left, _, _, _ = _archive(tmp_path / "left", ["cleared", "flagged", "cleared"])
    right, _, _, _ = _archive(tmp_path / "right", ["cleared", "flagged", "cleared"])
    left_session, right_session = (load_pass2_input(root, 1).session for root in (left, right))
    left_frame, right_frame = (session.frames[1] for session in (left_session, right_session))
    assert left_frame.frame_key == right_frame.frame_key
    save_human_classification(left_session, left_frame.frame_key, "flagged")
    save_human_classification(right_session, right_frame.frame_key, "cleared")
    assert effective_classification(left_frame, load_human_decisions(left_session)) == "flagged"
    assert effective_classification(right_frame, load_human_decisions(right_session)) == "cleared"


def test_pass1_category_correction_and_withdrawal_are_observation_local(tmp_path):
    context = _run_context(tmp_path, analyzer=_Analyzer())
    _run_pass1(context)
    run = context[3]
    original = _snapshot(run)
    session = load_review_session(run)
    first = session.items[0].timestamp
    items = {item.category: item for item in session.items if item.timestamp == first}
    nudity, gore = items["nudity"].observation_id, items["gore"].observation_id
    reject = save_review_decision(session, gore, "reject", note="Reject original gore observation")
    correct = save_review_decision(session, nudity, "keep", corrected_category="gore")
    assert load_review_decisions(session) == {nudity: correct, gore: reject}
    assert {item.observation_id: item.category for item in session.items}[nudity] == "nudity"
    assert clear_review_decision(session, nudity)
    assert load_review_decisions(session) == {gore: reject}
    after = _snapshot(run)
    assert all(after[path] == digest for path, digest in original.items())
