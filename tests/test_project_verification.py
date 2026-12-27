from __future__ import annotations

import json
import sqlite3

from aeyes.project import initialize_database
from aeyes.project.verification import verify_database


def test_clean_empty_project_database_verifies_without_writes():
    connection = sqlite3.connect(":memory:")
    initialize_database(connection)
    before = connection.total_changes
    report = verify_database(connection)
    assert report.ok
    assert connection.total_changes == before
    assert report.to_dict()["profile"] == "standard"
    connection.close()


def test_verifier_reports_missing_schema_table_without_mutating_database():
    connection = sqlite3.connect(":memory:")
    initialize_database(connection)
    connection.execute("DROP TABLE schema_migration")
    connection.commit()
    before = connection.total_changes
    report = verify_database(connection)
    assert not report.ok
    assert any(item.code == "SCHEMA_TABLE_MISSING" for item in report.findings)
    assert connection.total_changes == before
    connection.close()


def test_verifier_rejects_unknown_profile():
    connection = sqlite3.connect(":memory:")
    initialize_database(connection)
    try:
        verify_database(connection, profile="repair")
    except ValueError as exc:
        assert "profile" in str(exc)
    else:
        raise AssertionError("unknown profile was accepted")
    connection.close()


def test_verifier_detects_frame_set_hash_mismatch():
    connection = sqlite3.connect(":memory:")
    initialize_database(connection)
    connection.execute(
        "INSERT INTO project(project_id,format_version,name) VALUES ('p',1,'Movie')"
    )
    connection.execute(
        """INSERT INTO source_media_revision(
               source_revision_id,project_id,revision_number,original_path,file_size,verification_status
           ) VALUES ('s','p',1,'movie.mkv',1,'verified')"""
    )
    connection.execute(
        """INSERT INTO video_stream(
               stream_id,source_revision_id,stream_index,time_base_num,time_base_den
           ) VALUES ('v','s',0,1,1000)"""
    )
    connection.execute(
        """INSERT INTO canonical_frame(
               frame_id,project_id,source_revision_id,stream_id,pts
           ) VALUES ('f','p','s','v',10)"""
    )
    connection.execute(
        """INSERT INTO frame_set(frame_set_id,project_id,source_revision_id,purpose)
           VALUES ('fs','p','s','dsa_input')"""
    )
    connection.execute(
        "INSERT INTO frame_set_member(frame_set_id,ordinal,frame_id) VALUES ('fs',0,'f')"
    )
    connection.execute(
        "UPDATE frame_set SET member_count=1,semantic_hash='incorrect',status='sealed' WHERE frame_set_id='fs'"
    )
    connection.commit()
    report = verify_database(connection)
    assert any(item.code == "FRAME_SET_HASH_MISMATCH" for item in report.findings)
    connection.close()


def test_verifier_rejects_artifact_path_traversal(tmp_path):
    connection = sqlite3.connect(":memory:")
    initialize_database(connection)
    connection.execute(
        "INSERT INTO project(project_id,format_version,name) VALUES ('p',1,'Movie')"
    )
    connection.execute(
        """INSERT INTO artifact(
               artifact_id,project_id,role,relative_path,byte_length
           ) VALUES ('a','p','frame_image','../outside.png',10)"""
    )
    connection.commit()
    report = verify_database(connection, asset_root=tmp_path)
    assert any(item.code == "ARTIFACT_PATH_INVALID" for item in report.findings)
    connection.close()


def test_verifier_reports_invalid_operation_lease_timestamp():
    connection = sqlite3.connect(":memory:")
    initialize_database(connection)
    connection.execute(
        "INSERT INTO project(project_id,format_version,name) VALUES ('p',1,'Movie')"
    )
    connection.execute(
        """INSERT INTO project_operation(operation_id,project_id,operation_type)
           VALUES ('op','p','test')"""
    )
    connection.execute(
        """UPDATE project_operation SET status='running',lease_owner='worker',
               lease_expires_at='not-a-date',heartbeat_at='2026-12-19T12:00:00Z',
               started_at='2026-12-19T11:00:00Z' WHERE operation_id='op'"""
    )
    report = verify_database(connection)
    assert any(item.code == "OPERATION_LEASE_TIMESTAMP_INVALID" for item in report.findings)
    connection.close()


def test_verifier_reports_mixed_review_scope_dimensions():
    connection = sqlite3.connect(":memory:")
    initialize_database(connection)
    connection.execute(
        "INSERT INTO project(project_id,format_version,name) VALUES ('p',1,'Movie')"
    )
    connection.execute(
        """INSERT INTO source_media_revision(
               source_revision_id,project_id,revision_number,original_path,file_size,verification_status
           ) VALUES ('s','p',1,'movie.mkv',1,'verified')"""
    )
    connection.execute(
        "INSERT INTO dsa_target(target_id,project_id,name) VALUES ('target','p','Target')"
    )
    connection.execute(
        """INSERT INTO dsa_target_revision(
               target_revision_id,target_id,revision_number,prompt
           ) VALUES ('target-r1','target',1,'Find target')"""
    )
    connection.execute(
        "INSERT INTO taxonomy(taxonomy_id,name) VALUES ('tax','Taxonomy')"
    )
    connection.execute(
        """INSERT INTO taxonomy_revision(
               taxonomy_revision_id,taxonomy_id,revision_number,definition_json
           ) VALUES ('tax-r1','tax',1,'{}')"""
    )
    connection.execute("DROP TRIGGER review_scope_insert_guard")
    connection.execute(
        """INSERT INTO review_scope(
               review_scope_id,scope_type,target_revision_id,taxonomy_revision_id,definition_hash
           ) VALUES ('bad-scope','dsa_target','target-r1','tax-r1','hash')"""
    )
    report = verify_database(connection)
    assert any(item.code == "REVIEW_SCOPE_INVALID" for item in report.findings)
    connection.close()


def test_missing_asset_root_is_only_an_error_when_artifacts_exist(tmp_path):
    connection = sqlite3.connect(":memory:")
    initialize_database(connection)
    connection.execute(
        "INSERT INTO project(project_id,format_version,name) VALUES ('p',1,'Movie')"
    )
    clean_report = verify_database(connection, asset_root=tmp_path / "missing.assets")
    assert clean_report.ok
    assert not any(item.code == "ASSET_ROOT_UNAVAILABLE" for item in clean_report.findings)

    connection.execute(
        """INSERT INTO artifact(
               artifact_id,project_id,role,relative_path,byte_length
           ) VALUES ('a','p','frame_image','frames/frame.png',10)"""
    )
    report = verify_database(connection, asset_root=tmp_path / "missing.assets")
    assert not report.ok
    assert any(item.code == "ASSET_ROOT_UNAVAILABLE" for item in report.findings)
    connection.close()



def test_verifier_reports_stale_artifact_availability_status(tmp_path):
    connection = sqlite3.connect(":memory:")
    initialize_database(connection)
    connection.execute(
        "INSERT INTO project(project_id,format_version,name) VALUES ('p',1,'Movie')"
    )
    assets = tmp_path / "Movie.assets"
    from aeyes.project.staging_files import pinned_root

    assets.mkdir()
    with pinned_root(assets) as tree:
        tree._open(assets / "frames", tree.root, create=True, shared=True)
    payload = b"frame bytes"
    (assets / "frames" / "frame.png").write_bytes(payload)
    connection.execute(
        """INSERT INTO artifact(
               artifact_id,project_id,role,relative_path,byte_length,availability_status
           ) VALUES ('a','p','frame_image','frames/frame.png',?,'unknown')""",
        (len(payload),),
    )
    report = verify_database(connection, asset_root=assets)
    finding = next(
        item for item in report.findings
        if item.code == "ARTIFACT_AVAILABILITY_STATUS_STALE"
    )
    assert finding.subject_id == "a"
    assert finding.expected == "available"
    assert finding.actual == "unknown"
    connection.close()


def test_verifier_reports_missing_artifact_status_mismatch(tmp_path):
    connection = sqlite3.connect(":memory:")
    initialize_database(connection)
    connection.execute(
        "INSERT INTO project(project_id,format_version,name) VALUES ('p',1,'Movie')"
    )
    assets = tmp_path / "Movie.assets"
    assets.mkdir()
    connection.execute(
        """INSERT INTO artifact(
               artifact_id,project_id,role,relative_path,byte_length,availability_status
           ) VALUES ('a','p','frame_image','frames/missing.png',10,'available')"""
    )
    report = verify_database(connection, asset_root=assets)
    codes = {item.code for item in report.findings}
    assert "ARTIFACT_MISSING" in codes
    assert "ARTIFACT_AVAILABILITY_STATUS_STALE" in codes
    connection.close()


def test_verifier_detects_reconstruction_dependency_cycle(tmp_path):
    connection = sqlite3.connect(":memory:")
    initialize_database(connection)
    connection.execute(
        "INSERT INTO project(project_id,format_version,name) VALUES ('p',1,'Movie')"
    )
    connection.execute("DROP TRIGGER artifact_dependency_cycle_guard")
    connection.executemany(
        """INSERT INTO artifact(artifact_id,project_id,role,relative_path)
           VALUES (?, 'p', 'derived', ?)""",
        (("a", "a.json"), ("b", "b.json")),
    )
    connection.executemany(
        """INSERT INTO reconstruction_recipe(
               recipe_id,output_artifact_id,recipe_type,configuration_json
           ) VALUES (?, ?, 'json_export', '{}')""",
        (("recipe-a", "a"), ("recipe-b", "b")),
    )
    connection.executemany(
        """INSERT INTO artifact_dependency(recipe_id,input_artifact_id)
           VALUES (?, ?)""",
        (("recipe-a", "b"), ("recipe-b", "a")),
    )
    report = verify_database(connection, asset_root=tmp_path)
    assert any(
        item.code == "RECONSTRUCTION_DEPENDENCY_CYCLE"
        for item in report.findings
    )
    connection.close()


def test_verifier_checks_reconstruction_recipe_configuration_and_input_availability(tmp_path):
    connection = sqlite3.connect(":memory:")
    initialize_database(connection)
    connection.execute(
        "INSERT INTO project(project_id,format_version,name) VALUES ('p',1,'Movie')"
    )
    assets = tmp_path / "Movie.assets"
    assets.mkdir()
    (assets / "input.json").write_text("{}", encoding="utf-8")
    connection.execute(
        """INSERT INTO artifact(
               artifact_id,project_id,role,relative_path,byte_length,availability_status
           ) VALUES ('input','p','source_data','input.json',2,'available')"""
    )
    connection.execute(
        """INSERT INTO artifact(
               artifact_id,project_id,role,relative_path,availability_status
           ) VALUES ('output','p','report','output.json','missing')"""
    )
    connection.execute(
        """INSERT INTO reconstruction_recipe(
               recipe_id,output_artifact_id,recipe_type,configuration_json
           ) VALUES ('bad-recipe','output','json_export','{invalid')"""
    )
    connection.execute(
        """INSERT INTO reconstruction_recipe(
               recipe_id,output_artifact_id,recipe_type,configuration_json
           ) VALUES ('good-recipe','output','json_export','{}')"""
    )
    connection.execute(
        """INSERT INTO artifact_dependency(recipe_id,input_artifact_id)
           VALUES ('good-recipe','input')"""
    )
    report = verify_database(connection, asset_root=assets)
    codes = {item.code for item in report.findings}
    assert "RECONSTRUCTION_RECIPE_CONFIG_INVALID" in codes
    assert "RECONSTRUCTION_RECIPE_INPUTS_AVAILABLE" in codes
    connection.close()



def test_verifier_detects_active_source_revision_from_another_project():
    connection = sqlite3.connect(":memory:")
    initialize_database(connection)
    connection.execute(
        "INSERT INTO project(project_id,format_version,name) VALUES ('p1',1,'Movie 1')"
    )
    connection.execute(
        "INSERT INTO project(project_id,format_version,name) VALUES ('p2',1,'Movie 2')"
    )
    connection.execute(
        """INSERT INTO source_media_revision(
               source_revision_id,project_id,revision_number,original_path,file_size,verification_status
           ) VALUES ('s2','p2',1,'movie-2.mkv',1,'verified')"""
    )
    connection.execute("DROP TRIGGER project_active_source_verified_insert")
    connection.execute(
        "UPDATE project SET active_source_revision_id='s2' WHERE project_id='p1'"
    )
    report = verify_database(connection)
    finding = next(
        item for item in report.findings
        if item.code == "PROJECT_ACTIVE_SOURCE_INVALID"
    )
    assert finding.subject_id == "p1"
    connection.close()


def test_verifier_detects_frame_acquisition_from_another_source_revision():
    connection = sqlite3.connect(":memory:")
    initialize_database(connection)
    connection.execute(
        "INSERT INTO project(project_id,format_version,name) VALUES ('p',1,'Movie')"
    )
    connection.executemany(
        """INSERT INTO source_media_revision(
               source_revision_id,project_id,revision_number,original_path,file_size,verification_status
           ) VALUES (?, 'p', ?, ?, 1, 'verified')""",
        (("s1", 1, "movie-v1.mkv"), ("s2", 2, "movie-v2.mkv")),
    )
    connection.execute(
        """INSERT INTO video_stream(
               stream_id,source_revision_id,stream_index,time_base_num,time_base_den
           ) VALUES ('v1','s1',0,1,1000)"""
    )
    connection.execute(
        """INSERT INTO canonical_frame(
               frame_id,project_id,source_revision_id,stream_id,pts
           ) VALUES ('f1','p','s1','v1',10)"""
    )
    connection.execute("DROP TRIGGER frame_acquisition_identity_guard")
    connection.execute(
        """INSERT INTO frame_acquisition(
               acquisition_id,frame_id,source_revision_id,status
           ) VALUES ('a1','f1','s2','pending')"""
    )
    report = verify_database(connection)
    finding = next(
        item for item in report.findings
        if item.code == "FRAME_ACQUISITION_SOURCE_MISMATCH"
    )
    assert finding.subject_id == "a1"
    assert finding.expected == "s1"
    assert finding.actual == "s2"
    connection.close()



def _database_with_recipe(*, output_status="missing", input_status=None, recipe_type="json_export", config=None):
    connection = sqlite3.connect(":memory:")
    initialize_database(connection)
    connection.execute(
        "INSERT INTO project(project_id,format_version,name) VALUES ('p',1,'Movie')"
    )
    connection.execute(
        """INSERT INTO artifact(
               artifact_id,project_id,role,relative_path,availability_status
           ) VALUES ('output','p','report','output.json',?)""",
        (output_status,),
    )
    if input_status is not None:
        connection.execute(
            """INSERT INTO artifact(
                   artifact_id,project_id,role,relative_path,availability_status
               ) VALUES ('input','p','source_data','input.json',?)""",
            (input_status,),
        )
    connection.execute(
        """INSERT INTO reconstruction_recipe(
               recipe_id,output_artifact_id,recipe_type,configuration_json
           ) VALUES ('recipe','output',?,?)""",
        (
            recipe_type,
            config if config is not None else
            '{"schema_version":1,"database_inputs":[],"parameters":{}}',
        ),
    )
    if input_status is not None:
        connection.execute(
            "INSERT INTO artifact_dependency(recipe_id,input_artifact_id) VALUES ('recipe','input')"
        )
    return connection


def test_reconstruction_planner_returns_ready_without_mutating_database():
    from aeyes.project import RecipeHandlerSpec, plan_reconstruction

    connection = _database_with_recipe(input_status="available")
    before = connection.total_changes
    plan = plan_reconstruction(
        connection, "p",
        handlers={"json_export": RecipeHandlerSpec()},
    )
    assert plan.items[0].status == "ready"
    assert plan.ready_count == 1
    assert connection.total_changes == before
    connection.close()


def test_reconstruction_planner_reports_already_available_output():
    from aeyes.project import RecipeHandlerSpec, plan_reconstruction

    connection = _database_with_recipe(output_status="available")
    plan = plan_reconstruction(
        connection, "p",
        handlers={"json_export": RecipeHandlerSpec()},
    )
    assert plan.items[0].status == "already_available"
    connection.close()


def test_reconstruction_planner_blocks_missing_artifact_inputs():
    from aeyes.project import RecipeHandlerSpec, plan_reconstruction

    connection = _database_with_recipe(input_status="missing")
    plan = plan_reconstruction(
        connection, "p",
        handlers={"json_export": RecipeHandlerSpec()},
    )
    assert plan.items[0].status == "blocked"
    assert any("is missing" in reason for reason in plan.items[0].reasons)
    connection.close()


def test_reconstruction_planner_marks_unregistered_recipe_type_unsupported():
    from aeyes.project import plan_reconstruction

    connection = _database_with_recipe()
    plan = plan_reconstruction(connection, "p")
    assert plan.items[0].status == "unsupported"
    connection.close()


def test_reconstruction_planner_checks_toolchain_capabilities():
    from aeyes.project import RecipeHandlerSpec, plan_reconstruction

    connection = _database_with_recipe()
    plan = plan_reconstruction(
        connection, "p",
        handlers={"json_export": RecipeHandlerSpec(required_tools=("ffmpeg",))},
    )
    assert plan.items[0].status == "blocked"
    assert plan.items[0].missing_tools == ("ffmpeg",)
    connection.close()


def test_reconstruction_planner_validates_database_native_input_hashes():
    from aeyes.project import RecipeHandlerSpec, database_input_hash, plan_reconstruction

    connection = sqlite3.connect(":memory:")
    initialize_database(connection)
    connection.execute(
        "INSERT INTO project(project_id,format_version,name) VALUES ('p',1,'Movie')"
    )
    connection.execute(
        """INSERT INTO source_media_revision(
               source_revision_id,project_id,revision_number,original_path,file_size,
               sampled_fingerprint,fingerprint_algorithm,verification_status
           ) VALUES ('source','p',1,'movie.mkv',100,'fingerprint','sampled-sha256-v1','verified')"""
    )
    pinned_hash = database_input_hash(connection, "p", "source_revision", "source")
    good_config = json.dumps({
        "schema_version": 1,
        "database_inputs": [{
            "kind": "source_revision", "id": "source", "semantic_hash": pinned_hash,
        }],
        "parameters": {},
    })
    bad_config = json.dumps({
        "schema_version": 1,
        "database_inputs": [{
            "kind": "source_revision", "id": "source", "semantic_hash": "0" * 64,
        }],
        "parameters": {},
    })
    connection.executemany(
        """INSERT INTO artifact(
               artifact_id,project_id,role,relative_path,availability_status
           ) VALUES (?, 'p','report',?,'missing')""",
        (("good-output", "good.json"), ("bad-output", "bad.json")),
    )
    connection.executemany(
        """INSERT INTO reconstruction_recipe(
               recipe_id,output_artifact_id,recipe_type,configuration_json
           ) VALUES (?, ?, 'json_export', ?)""",
        (("good-recipe", "good-output", good_config), ("bad-recipe", "bad-output", bad_config)),
    )
    plan = plan_reconstruction(
        connection, "p",
        handlers={"json_export": RecipeHandlerSpec(database_input_kinds=("source_revision",))},
    )
    statuses = {item.recipe_id: item.status for item in plan.items}
    assert statuses == {"bad-recipe": "blocked", "good-recipe": "ready"}
    bad = next(item for item in plan.items if item.recipe_id == "bad-recipe")
    assert any("semantic hash does not match" in reason for reason in bad.reasons)
    connection.close()


def test_reconstruction_planner_rejects_unapproved_configuration_keys():
    from aeyes.project import RecipeHandlerSpec, plan_reconstruction

    connection = _database_with_recipe(
        config='{"schema_version":1,"command":"do-not-run","parameters":{}}'
    )
    plan = plan_reconstruction(
        connection, "p",
        handlers={"json_export": RecipeHandlerSpec()},
    )
    assert plan.items[0].status == "unsupported"
    assert any("unknown top-level keys" in reason for reason in plan.items[0].reasons)
    connection.close()



def test_reconstruction_planner_blocks_unknown_output_availability():
    from aeyes.project import RecipeHandlerSpec, plan_reconstruction

    connection = _database_with_recipe(output_status="unknown")
    plan = plan_reconstruction(
        connection, "p",
        handlers={"json_export": RecipeHandlerSpec()},
    )
    assert plan.items[0].status == "blocked"
    assert any("provide asset_root" in reason for reason in plan.items[0].reasons)
    connection.close()


def test_reconstruction_planner_resolves_missing_dependencies_recursively():
    from aeyes.project import RecipeHandlerSpec, plan_reconstruction

    connection = sqlite3.connect(":memory:")
    initialize_database(connection)
    connection.execute(
        "INSERT INTO project(project_id,format_version,name) VALUES ('p',1,'Movie')"
    )
    connection.executemany(
        """INSERT INTO artifact(
               artifact_id,project_id,role,relative_path,availability_status
           ) VALUES (?, 'p','report',?,'missing')""",
        (("outer", "outer.json"), ("inner", "inner.json")),
    )
    connection.executemany(
        """INSERT INTO reconstruction_recipe(
               recipe_id,output_artifact_id,recipe_type,configuration_json
           ) VALUES (?, ?, 'json_export', '{"schema_version":1,"parameters":{}}')""",
        (("outer-recipe", "outer"), ("inner-recipe", "inner")),
    )
    connection.execute(
        "INSERT INTO artifact_dependency(recipe_id,input_artifact_id) VALUES ('outer-recipe','inner')"
    )
    plan = plan_reconstruction(
        connection, "p",
        handlers={"json_export": RecipeHandlerSpec()},
    )
    assert {item.recipe_id: item.status for item in plan.items} == {
        "inner-recipe": "ready",
        "outer-recipe": "ready",
    }
    connection.close()


def test_reconstruction_planner_marks_all_cycle_members_unsupported():
    from aeyes.project import RecipeHandlerSpec, plan_reconstruction

    connection = sqlite3.connect(":memory:")
    initialize_database(connection)
    connection.execute(
        "INSERT INTO project(project_id,format_version,name) VALUES ('p',1,'Movie')"
    )
    connection.executemany(
        """INSERT INTO artifact(
               artifact_id,project_id,role,relative_path,availability_status
           ) VALUES (?, 'p','report',?,'missing')""",
        (("a", "a.json"), ("b", "b.json")),
    )
    connection.executemany(
        """INSERT INTO reconstruction_recipe(
               recipe_id,output_artifact_id,recipe_type,configuration_json
           ) VALUES (?, ?, 'json_export', '{"schema_version":1,"parameters":{}}')""",
        (("recipe-a", "a"), ("recipe-b", "b")),
    )
    connection.execute("DROP TRIGGER artifact_dependency_cycle_guard")
    connection.executemany(
        "INSERT INTO artifact_dependency(recipe_id,input_artifact_id) VALUES (?, ?)",
        (("recipe-a", "b"), ("recipe-b", "a")),
    )
    plan = plan_reconstruction(
        connection, "p",
        handlers={"json_export": RecipeHandlerSpec()},
    )
    assert {item.status for item in plan.items} == {"unsupported"}
    connection.close()



def test_database_input_hash_helper_returns_pinned_source_revision_hash():
    from aeyes.project import database_input_hash
    from aeyes.project.hashing import semantic_sha256

    connection = sqlite3.connect(":memory:")
    initialize_database(connection)
    connection.execute(
        "INSERT INTO project(project_id,format_version,name) VALUES ('p',1,'Movie')"
    )
    connection.execute(
        """INSERT INTO source_media_revision(
               source_revision_id,project_id,revision_number,original_path,file_size,
               sampled_fingerprint,fingerprint_algorithm,verification_status
           ) VALUES ('source','p',1,'movie.mkv',100,'fingerprint','sampled-sha256-v1','verified')"""
    )
    expected = semantic_sha256(
        "reconstruction-input:source-revision:v1",
        {
            "source_revision_id": "source", "project_id": "p", "file_size": 100,
            "sampled_fingerprint": "fingerprint", "fingerprint_algorithm": "sampled-sha256-v1",
            "full_sha256": None, "duration_num": None, "duration_den": None,
        },
    )
    assert database_input_hash(connection, "p", "source_revision", "source") == expected
    connection.close()



def test_verifier_detects_missing_required_trigger():
    connection = sqlite3.connect(":memory:")
    initialize_database(connection)
    connection.execute("DROP TRIGGER model_run_completion_guard")
    report = verify_database(connection)
    finding = next(
        item for item in report.findings
        if item.code == "SCHEMA_TRIGGER_MISSING"
    )
    assert finding.subject_id == "model_run_completion_guard"
    connection.close()


def test_verifier_detects_missing_required_explicit_index():
    connection = sqlite3.connect(":memory:")
    initialize_database(connection)
    connection.execute("DROP INDEX one_current_source_location")
    report = verify_database(connection)
    finding = next(
        item for item in report.findings
        if item.code == "SCHEMA_INDEX_MISSING"
    )
    assert finding.subject_id == "one_current_source_location"
    connection.close()


def test_verifier_detects_missing_critical_schema_column():
    connection = sqlite3.connect(":memory:")
    initialize_database(connection)
    connection.execute("ALTER TABLE project DROP COLUMN settings_json")
    report = verify_database(connection)
    finding = next(
        item for item in report.findings
        if item.code == "SCHEMA_COLUMN_MISSING"
    )
    assert finding.subject_id == "project.settings_json"
    connection.close()



def test_verifier_detects_human_assessment_supersession_cycle():
    connection = sqlite3.connect(":memory:")
    initialize_database(connection)
    connection.execute(
        "INSERT INTO project(project_id,format_version,name) VALUES ('p',1,'Movie')"
    )
    connection.execute(
        """INSERT INTO source_media_revision(
               source_revision_id,project_id,revision_number,original_path,file_size,verification_status
           ) VALUES ('s','p',1,'movie.mkv',1,'verified')"""
    )
    connection.execute(
        """INSERT INTO video_stream(
               stream_id,source_revision_id,stream_index,time_base_num,time_base_den
           ) VALUES ('v','s',0,1,1000)"""
    )
    connection.execute(
        """INSERT INTO canonical_frame(
               frame_id,project_id,source_revision_id,stream_id,pts
           ) VALUES ('f','p','s','v',1)"""
    )
    connection.execute("INSERT INTO taxonomy(taxonomy_id,name) VALUES ('t','Taxonomy')")
    connection.execute(
        """INSERT INTO taxonomy_revision(taxonomy_revision_id,taxonomy_id,revision_number,definition_json)
           VALUES ('tr','t',1,'{}')"""
    )
    connection.execute(
        """INSERT INTO review_scope(
               review_scope_id,scope_type,taxonomy_revision_id,definition_hash
           ) VALUES ('scope','taxonomy','tr','scope-hash')"""
    )
    connection.execute(
        """INSERT INTO human_assessment(
               human_assessment_id,frame_id,review_scope_id,decision
           ) VALUES ('h','f','scope','reject')"""
    )
    connection.execute("DROP TRIGGER human_assessment_immutable_update_guard")
    connection.execute(
        "UPDATE human_assessment SET supersedes_assessment_id='h' WHERE human_assessment_id='h'"
    )
    report = verify_database(connection)
    assert any(
        item.code == "HUMAN_ASSESSMENT_SUPERSESSION_CYCLE"
        for item in report.findings
    )
    connection.close()


def test_schema_definition_and_movie_readiness_are_distinct():
    db = sqlite3.connect(":memory:")
    initialize_database(db)
    assert not verify_database(db).movie_ready
    db.execute("DROP TRIGGER model_run_completion_guard")
    db.execute("CREATE TRIGGER model_run_completion_guard BEFORE INSERT ON project BEGIN SELECT 1; END")
    assert "SCHEMA_TRIGGER_CHANGED" in {f.code for f in verify_database(db).findings}
    db.execute("ALTER TABLE model_run RENAME COLUMN completed_at TO broken")
    assert "SCHEMA_COLUMN_MISSING" in {f.code for f in verify_database(db).findings}


def test_legacy_open_protects_without_persistent_upgrade(tmp_path):
    from aeyes.project.database import connect_database, schema_text

    path = tmp_path / "original.aeyes"
    db = sqlite3.connect(path)
    db.executescript(schema_text().partition("-- Supplemental v1 write guards.")[0])
    db.execute("INSERT INTO schema_migration(version,description) VALUES (1,'legacy')")
    db.commit()
    db.close()
    before = path.read_bytes()
    db = connect_database(path)
    try:
        assert db.execute("SELECT count(*) FROM sqlite_temp_master WHERE name='protect_review_replacement'").fetchone()[0]
        report = verify_database(db)
        assert report.ok and any(f.code == "SCHEMA_LEGACY_GUARDS" for f in report.findings)
    finally:
        db.close()
    assert path.read_bytes() == before


def test_wal_report_preserves_snapshot(tmp_path):
    from aeyes.project import connect_database, report_database

    path = tmp_path / "movie.aeyes"
    db = connect_database(path)
    initialize_database(db)
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("INSERT INTO project(project_id,format_version,name) VALUES('p',1,'test')")
    db.commit()
    other = connect_database(path)

    def interleave(statement):
        if "FROM artifact GROUP BY role" in statement:
            other.execute("""INSERT INTO artifact(artifact_id,project_id,role,relative_path)
                             VALUES('a','p','frame','a.png')""")
            other.commit()

    db.set_trace_callback(interleave)
    before = report_database(db)["artifacts"]
    db.set_trace_callback(None)
    assert before["total"] == 0 and not before["by_role"]
    assert report_database(db)["artifacts"]["total"] == 1
    assert not db.in_transaction
    db.close()
    other.close()


def test_long_graph_is_iterative_and_batched():
    from aeyes.project import RecipeHandlerSpec, plan_reconstruction

    db = sqlite3.connect(":memory:")
    initialize_database(db)
    db.execute("INSERT INTO project(project_id,format_version,name) VALUES('p',1,'test')")
    for i in range(1050):
        db.execute("""INSERT INTO artifact(artifact_id,project_id,role,relative_path,availability_status)
                      VALUES(?,'p','cache',?,'missing')""", (str(i), f"{i}.json"))
        db.execute("""INSERT INTO reconstruction_recipe(recipe_id,output_artifact_id,recipe_type,configuration_json)
                      VALUES(?,?,'example','{"schema_version":1}')""", (str(i), str(i)))
        if i:
            db.execute("INSERT INTO artifact_dependency VALUES(?,?)", (str(i - 1), str(i)))
    queries = []
    db.set_trace_callback(queries.append)
    plan = plan_reconstruction(db, "p", handlers={"example": RecipeHandlerSpec()})
    assert len(queries) < 10
    assert db.in_transaction and plan.ready_count == 1050
    db.set_trace_callback(None)
    assert verify_database(db).ok
    db.rollback()
    db.close()
