from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import stat
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from aeyes.project import (
    PASS2_CUT_INTERVAL_EXPORT_HANDLER_SPEC,
    PASS2_CUT_INTERVAL_EXPORT_RECIPE_TYPE,
    SCHEMA_VERSION,
    TRUSTED_HANDLER_SPECS,
    OperationConflictError,
    assess_reconstruction_cleanup,
    block_builder_hash,
    build_pass2_cut_interval_export,
    build_reconstruction_output,
    claim_operation,
    cleanup_reconstruction,
    connect_database,
    finish_operation,
    frame_set_hash,
    handoff_hash,
    initialize_database,
    initialize_path,
    pass2_config_hash,
    pass2_result_hash,
    plan_reconstruction,
    prepare_reconstruction,
    publish_reconstruction,
    range_selection_hash,
    recover_reconstruction,
    register_reconstruction,
    stage_reconstruction,
    verify_database,
)


def test_initializes_schema_and_enables_foreign_keys():
    connection = sqlite3.connect(":memory:")
    initialize_database(connection)
    assert connection.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    assert connection.execute("SELECT version FROM schema_migration").fetchone()[0] == 1
    assert connection.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    assert connection.execute("PRAGMA foreign_key_check").fetchall() == []
    connection.close()


def test_schema_version_is_exported():
    assert SCHEMA_VERSION == 1


def test_refuses_nonempty_database():
    connection = sqlite3.connect(":memory:")
    connection.execute("CREATE TABLE existing(value)")
    with pytest.raises(sqlite3.DatabaseError, match="already contains"):
        initialize_database(connection)
    connection.close()


def test_refuses_active_caller_transaction_without_committing_it():
    connection = sqlite3.connect(":memory:")
    connection.execute("CREATE TABLE caller_work(value)")
    connection.execute("INSERT INTO caller_work VALUES (1)")
    with pytest.raises(sqlite3.ProgrammingError, match="active caller transaction"):
        initialize_database(connection)
    assert connection.in_transaction
    assert connection.execute("SELECT value FROM caller_work").fetchone()[0] == 1
    connection.rollback()
    connection.close()


def test_connect_database_enables_foreign_keys(tmp_path):
    path = tmp_path / "project with spaces.aeyes"
    connection = connect_database(path)
    assert connection.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    connection.close()


def test_initialize_path_reopens_cleanly(tmp_path):
    path = tmp_path / "project with spaces.aeyes"
    initialize_path(path)
    connection = connect_database(path)
    assert connection.execute("SELECT version FROM schema_migration").fetchone()[0] == 1
    assert connection.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    connection.close()


def test_sealed_frame_set_membership_is_immutable():
    connection = sqlite3.connect(":memory:")
    initialize_database(connection)
    connection.execute("INSERT INTO project(project_id,format_version,name) VALUES ('p',1,'Movie')")
    connection.execute("INSERT INTO source_media_revision(source_revision_id,project_id,revision_number,original_path,file_size,verification_status) VALUES ('s','p',1,'movie.mkv',1,'verified')")
    connection.execute("INSERT INTO video_stream(stream_id,source_revision_id,stream_index,time_base_num,time_base_den) VALUES ('v','s',0,1,1000)")
    connection.execute("INSERT INTO canonical_frame(frame_id,project_id,source_revision_id,stream_id,pts) VALUES ('f','p','s','v',0)")
    connection.execute("INSERT INTO frame_set(frame_set_id,project_id,source_revision_id,purpose) VALUES ('fs','p','s','dsa_input')")
    connection.execute("INSERT INTO frame_set_member(frame_set_id,ordinal,frame_id) VALUES ('fs',0,'f')")
    connection.execute("UPDATE frame_set SET member_count=1,semantic_hash='hash',status='sealed' WHERE frame_set_id='fs'")
    with pytest.raises(sqlite3.IntegrityError, match="draft set"):
        connection.execute("INSERT INTO frame_set_member(frame_set_id,ordinal,frame_id) VALUES ('fs',1,'f2')")
    connection.close()



def _insert_minimal_source(connection, *, source_id="s", stream_id="v"):
    connection.execute(
        "INSERT INTO project(project_id,format_version,name) VALUES ('p',1,'Movie')"
    )
    connection.execute(
        """INSERT INTO source_media_revision(
               source_revision_id,project_id,revision_number,original_path,file_size,verification_status
           ) VALUES (?, 'p', 1, 'movie.mkv', 1, 'verified')""",
        (source_id,),
    )
    connection.execute(
        """INSERT INTO video_stream(
               stream_id,source_revision_id,stream_index,time_base_num,time_base_den
           ) VALUES (?, ?, 0, 1, 1000)""",
        (stream_id, source_id),
    )


def test_canonical_frame_cannot_mix_stream_and_source_revision():
    connection = sqlite3.connect(":memory:")
    initialize_database(connection)
    _insert_minimal_source(connection)
    connection.execute(
        """INSERT INTO source_media_revision(
               source_revision_id,project_id,revision_number,original_path,file_size,verification_status
           ) VALUES ('s2','p',2,'movie-remux.mkv',1,'verified')"""
    )
    with pytest.raises(sqlite3.IntegrityError, match="ownership mismatch"):
        connection.execute(
            """INSERT INTO canonical_frame(
                   frame_id,project_id,source_revision_id,stream_id,pts
               ) VALUES ('bad','p','s2','v',10)"""
        )
    connection.close()


def test_video_stream_rational_metadata_must_be_complete():
    connection = sqlite3.connect(":memory:")
    initialize_database(connection)
    _insert_minimal_source(connection)
    with pytest.raises(sqlite3.IntegrityError):
        connection.execute(
            """INSERT INTO video_stream(
                   stream_id,source_revision_id,stream_index,time_base_num,time_base_den,
                   avg_rate_num,avg_rate_den
               ) VALUES ('bad-rate','s',1,1,1000,24,NULL)"""
        )
    connection.close()


def test_pass1_scan_rejects_wrong_frame_set_purpose():
    connection = sqlite3.connect(":memory:")
    initialize_database(connection)
    _insert_minimal_source(connection)
    connection.execute(
        """INSERT INTO canonical_frame(
               frame_id,project_id,source_revision_id,stream_id,pts
           ) VALUES ('f','p','s','v',0)"""
    )
    connection.execute(
        "INSERT INTO taxonomy(taxonomy_id,name) VALUES ('tax','Taxonomy')"
    )
    connection.execute(
        """INSERT INTO taxonomy_revision(
               taxonomy_revision_id,taxonomy_id,revision_number,definition_json
           ) VALUES ('tax-r1','tax',1,'{}')"""
    )
    connection.execute(
        "INSERT INTO pass1_scan_profile(profile_id,project_id,name) VALUES ('profile','p','Profile')"
    )
    connection.execute(
        """INSERT INTO pass1_scan_profile_revision(
               profile_revision_id,profile_id,revision_number,taxonomy_revision_id,configuration_json
           ) VALUES ('profile-r1','profile',1,'tax-r1','{}')"""
    )
    connection.execute(
        """INSERT INTO frame_set(
               frame_set_id,project_id,source_revision_id,purpose
           ) VALUES ('fs','p','s','dsa_input')"""
    )
    connection.execute("UPDATE frame_set SET member_count=0,semantic_hash='hash',status='sealed'")
    with pytest.raises(sqlite3.IntegrityError, match="pass1_window_input frame set"):
        connection.execute(
            """INSERT INTO pass1_scan(
                   pass1_scan_id,project_id,source_revision_id,profile_revision_id,input_frame_set_id
               ) VALUES ('scan','p','s','profile-r1','fs')"""
        )
    connection.close()

def test_project_operation_lease_and_transition_lifecycle():
    connection = sqlite3.connect(":memory:")
    initialize_database(connection)
    connection.execute(
        "INSERT INTO project(project_id,format_version,name) VALUES ('p',1,'Movie')"
    )
    connection.execute(
        """INSERT INTO project_operation(operation_id,project_id,operation_type,status)
           VALUES ('op','p','frame_acquisition','queued')"""
    )
    with pytest.raises(sqlite3.IntegrityError, match="valid worker lease"):
        connection.execute(
            "UPDATE project_operation SET status='running' WHERE operation_id='op'"
        )
    connection.execute(
        """UPDATE project_operation SET status='running',lease_owner='worker-a',
               lease_expires_at='2026-12-19T13:00:00Z',
               heartbeat_at='2026-12-19T12:00:00Z',
               started_at='2026-12-19T12:00:00Z'
           WHERE operation_id='op'"""
    )
    connection.execute(
        """UPDATE project_operation SET status='interrupted',lease_owner=NULL,
               lease_expires_at=NULL,heartbeat_at=NULL
           WHERE operation_id='op'"""
    )
    connection.execute(
        """UPDATE project_operation SET status='running',attempt_number=2,
               lease_owner='worker-b',lease_expires_at='2026-12-19T14:00:00Z',
               heartbeat_at='2026-12-19T13:00:00Z'
           WHERE operation_id='op'"""
    )
    connection.execute(
        """UPDATE project_operation SET status='completed',lease_owner=NULL,
               lease_expires_at=NULL,heartbeat_at=NULL,
               completed_at='2026-12-19T13:30:00Z'
           WHERE operation_id='op'"""
    )
    with pytest.raises(sqlite3.IntegrityError, match="terminal project operation is immutable"):
        connection.execute(
            """UPDATE project_operation SET status='running',lease_owner='worker-c',
                   lease_expires_at='2026-12-19T15:00:00Z',
                   heartbeat_at='2026-12-19T14:00:00Z'
               WHERE operation_id='op'"""
        )
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        connection.execute("DELETE FROM project_operation WHERE operation_id='op'")
    connection.close()

def _insert_dsa_model_run_fixture(connection, *, include_model_run=True):
    _insert_minimal_source(connection)
    connection.execute(
        """INSERT INTO canonical_frame(
               frame_id,project_id,source_revision_id,stream_id,pts
           ) VALUES ('f','p','s','v',0)"""
    )
    connection.execute(
        """INSERT INTO frame_set(
               frame_set_id,project_id,source_revision_id,purpose
           ) VALUES ('fs','p','s','dsa_input')"""
    )
    connection.execute(
        "INSERT INTO frame_set_member(frame_set_id,ordinal,frame_id) VALUES ('fs',0,'f')"
    )
    connection.execute(
        """UPDATE frame_set SET member_count=1,semantic_hash='frame-set-hash',
               status='sealed' WHERE frame_set_id='fs'"""
    )
    connection.execute(
        "INSERT INTO dsa_target(target_id,project_id,name) VALUES ('target','p','Target')"
    )
    connection.execute(
        """INSERT INTO dsa_target_revision(
               target_revision_id,target_id,revision_number,prompt
           ) VALUES ('target-r1','target',1,'Find the target')"""
    )
    connection.execute(
        """INSERT INTO dsa_request(
               dsa_request_id,project_id,source_revision_id,target_revision_id,input_frame_set_id
           ) VALUES ('request','p','s','target-r1','fs')"""
    )
    if include_model_run:
        connection.execute(
            """INSERT INTO model_run(
                   model_run_id,project_id,source_revision_id,workflow_type,
                   input_frame_set_id,dsa_request_id,target_revision_id,model_name
               ) VALUES ('run','p','s','dsa','fs','request','target-r1','test-model')"""
        )


def test_model_run_cannot_complete_without_every_input_frame_assessed():
    connection = sqlite3.connect(":memory:")
    initialize_database(connection)
    _insert_dsa_model_run_fixture(connection)
    connection.execute("UPDATE model_run SET status='running' WHERE model_run_id='run'")
    assert connection.execute(
        "SELECT status FROM dsa_request WHERE dsa_request_id='request'"
    ).fetchone()[0] == "running"
    with pytest.raises(sqlite3.IntegrityError, match="must match its model run"):
        connection.execute(
            "UPDATE dsa_request SET status='failed' WHERE dsa_request_id='request'"
        )
    with pytest.raises(sqlite3.IntegrityError, match="completed coverage for every input"):
        connection.execute(
            """UPDATE model_run SET status='completed',
                   completed_at='2026-12-19T12:00:00Z' WHERE model_run_id='run'"""
        )
    connection.execute(
        """UPDATE model_run SET status='failed',
               completed_at='2026-12-19T12:00:00Z' WHERE model_run_id='run'"""
    )
    assert connection.execute(
        "SELECT status FROM dsa_request WHERE dsa_request_id='request'"
    ).fetchone()[0] == "failed"
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        connection.execute("DELETE FROM model_run WHERE model_run_id='run'")
    connection.close()


def test_model_run_identity_and_terminal_status_are_immutable():
    connection = sqlite3.connect(":memory:")
    initialize_database(connection)
    _insert_dsa_model_run_fixture(connection)
    with pytest.raises(sqlite3.IntegrityError, match="identity and configuration"):
        connection.execute(
            "UPDATE model_run SET model_name='different' WHERE model_run_id='run'"
        )
    connection.execute(
        """UPDATE model_run SET status='cancelled',
               completed_at='2026-12-19T12:00:00Z' WHERE model_run_id='run'"""
    )
    with pytest.raises(sqlite3.IntegrityError, match="terminal model run is immutable"):
        connection.execute("UPDATE model_run SET status='running',completed_at=NULL WHERE model_run_id='run'")
    connection.close()


def test_sealed_frame_set_header_is_immutable():
    connection = sqlite3.connect(":memory:")
    initialize_database(connection)
    _insert_dsa_model_run_fixture(connection)
    with pytest.raises(sqlite3.IntegrityError, match="sealed frame set is immutable"):
        connection.execute(
            "UPDATE frame_set SET member_count=2 WHERE frame_set_id='fs'"
        )
    connection.close()


def test_frame_acquisition_has_one_terminal_outcome():
    connection = sqlite3.connect(":memory:")
    initialize_database(connection)
    _insert_dsa_model_run_fixture(connection)
    connection.execute(
        """INSERT INTO frame_acquisition(
               acquisition_id,frame_id,source_revision_id,status
           ) VALUES ('acq','f','s','pending')"""
    )
    connection.execute(
        """UPDATE frame_acquisition SET status='acquired',actual_pts=0,decoder='pyav'
           WHERE acquisition_id='acq'"""
    )
    with pytest.raises(sqlite3.IntegrityError, match="immutable after its terminal outcome"):
        connection.execute(
            "UPDATE frame_acquisition SET actual_pts=1 WHERE acquisition_id='acq'"
        )
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        connection.execute("DELETE FROM frame_acquisition WHERE acquisition_id='acq'")
    connection.close()


def test_human_assessment_is_append_only():
    connection = sqlite3.connect(":memory:")
    initialize_database(connection)
    _insert_dsa_model_run_fixture(connection)
    connection.execute(
        """INSERT INTO review_scope(
               review_scope_id,scope_type,target_revision_id,definition_hash
           ) VALUES ('scope','dsa_target','target-r1','scope-hash')"""
    )
    connection.execute(
        """INSERT INTO human_assessment(
               human_assessment_id,frame_id,review_scope_id,decision
           ) VALUES ('human','f','scope','KEEP')"""
    )
    with pytest.raises(sqlite3.IntegrityError, match="immutable"):
        connection.execute(
            "UPDATE human_assessment SET decision='CUT' WHERE human_assessment_id='human'"
        )
    connection.close()


def test_model_invocation_is_one_terminal_attempt():
    connection = sqlite3.connect(":memory:")
    initialize_database(connection)
    _insert_dsa_model_run_fixture(connection)
    connection.execute("UPDATE model_run SET status='running'")
    connection.execute(
        """INSERT INTO model_invocation(invocation_id,model_run_id,attempt_number,status)
           VALUES ('inv','run',1,'submitted')"""
    )
    connection.execute(
        """UPDATE model_invocation SET status='invalid',response_text='{}'
           WHERE invocation_id='inv'"""
    )
    with pytest.raises(sqlite3.IntegrityError, match="single terminal transition"):
        connection.execute(
            "UPDATE model_invocation SET response_text='changed' WHERE invocation_id='inv'"
        )
    connection.close()


def _insert_pass2_fixture(connection, *, middle="CUT", extra=(), frames=None):
    _insert_minimal_source(connection)
    if frames is None:
        frames = [("before", -1, "KEEP"), ("f", 0, middle), *extra, ("f-end", len(extra) + 1, "KEEP")]
    start, end = frames[0][0], frames[-1][0]
    connection.execute(
        "INSERT INTO range_selection(range_selection_id,project_id,source_revision_id) VALUES ('rs','p','s')"
    )
    rh = range_selection_hash("p", "s", "inclusive-pts-v1", [
        {"ordinal": 0, "stream_id": "v", "start_frame_id": start, "end_frame_id": end,
             "leading_padding": 0, "trailing_padding": 0},
    ])
    connection.execute("INSERT INTO range_selection_revision VALUES ('rr','rs',1,'inclusive-pts-v1',?)", (rh,))
    for key, pts, _ in frames:
        connection.execute("INSERT INTO canonical_frame VALUES (?,'p','s','v',?)", (key, pts))
        connection.execute(
            """INSERT INTO frame_acquisition(acquisition_id,frame_id,source_revision_id,status,actual_pts)
               VALUES (?,?,'s','acquired',?)""", ("acq-" + key, key, pts),
        )
    connection.execute("INSERT INTO range_selection_entry VALUES ('re','rr',0,'v',?,?,0,0)", (start, end))
    connection.execute(
        "INSERT INTO handoff(handoff_id,project_id,source_revision_id,range_revision_id) VALUES ('h','p','s','rr')"
    )
    members = []
    decisions = []
    for i, (key, pts, decision) in enumerate(frames):
        connection.execute("INSERT INTO handoff_frame VALUES ('h',?,?,'analysis',?)", (key, "acq-"+key, i))
        connection.execute("INSERT INTO handoff_frame_range VALUES ('h',?,'re')", (key,))
        members.append({"ordinal": i, "frame_id": key, "stream_id": "v", "pts": pts,
                            "origin_type": "analysis", "range_entry_ids": ["re"]})
        decisions.append({"ordinal": i, "frame_id": key, "decision": decision})
    hh = handoff_hash("p", "s", rh, members)
    bh = block_builder_hash(hh, decisions)
    connection.execute("UPDATE handoff SET semantic_hash=?,status='ready'", (hh,))
    connection.execute("INSERT INTO block_builder_revision VALUES ('bb','h',1,'draft',NULL)")
    for key, _, decision in frames:
        connection.execute("INSERT INTO block_builder_decision VALUES (?,'bb',?,?)", ("d-"+key,key,decision))
    connection.execute("UPDATE block_builder_revision SET semantic_hash=?,status='finalized'", (bh,))
    connection.execute(
        """INSERT INTO pass2_run(
               pass2_run_id,project_id,source_revision_id,handoff_id,
               block_builder_revision_id,handoff_hash,block_builder_hash,
               configuration_json,configuration_hash
           ) VALUES ('p2','p','s','h','bb',?,?,'{}',?)""",
        (hh, bh, pass2_config_hash("p", "s", hh, bh, {})),
    )


def test_pass2_run_requires_resolved_tasks_and_result_hash_to_complete():
    connection = sqlite3.connect(":memory:")
    initialize_database(connection)
    _insert_pass2_fixture(connection)
    connection.execute(
        """INSERT INTO pass2_boundary_task(
               boundary_task_id,pass2_run_id,boundary_type,keep_frame_id,cut_frame_id,ordinal
           ) VALUES
               ('task-start','p2','start','before','f',0),
               ('task-end','p2','end','f-end','f',1)"""
    )
    connection.execute(
        "UPDATE pass2_run SET status='running',started_at='2026-12-19T12:00:00Z' WHERE pass2_run_id='p2'"
    )
    with pytest.raises(sqlite3.IntegrityError, match="unresolved boundary tasks"):
        connection.execute(
            """UPDATE pass2_run SET status='completed',result_hash='result-hash',
                   completed_at='2026-12-19T12:05:00Z' WHERE pass2_run_id='p2'"""
        )
    connection.execute(
        """INSERT INTO pass2_boundary_result(
               boundary_result_id,boundary_task_id,method,selected_frame_id
           ) VALUES ('result-start','task-start','scdet','f')"""
    )
    connection.execute(
        """INSERT INTO pass2_boundary_result(
               boundary_result_id,boundary_task_id,method,selected_frame_id
           ) VALUES ('result-end','task-end','scdet','f-end')"""
    )
    connection.execute(
        """INSERT INTO pass2_cut_interval(
               cut_interval_id,pass2_run_id,start_result_id,end_result_id,
               start_time_num,end_time_num,time_base_num,time_base_den,ordinal
           ) VALUES (?,'p2','result-start','result-end',0,1,1,1000,0)""", ("cut",)
    )
    result_hash = pass2_result_hash(
        *connection.execute("SELECT handoff_hash,block_builder_hash FROM pass2_run").fetchone(),
        [
            {
                'ordinal': 0,
                'boundary_type': 'start',
                'keep_frame_id': 'before',
                'cut_frame_id': 'f',
                'selected_frame_id': 'f',
                'selected_pts': 0,
                'method': 'scdet',
                'invocation_id': None,
            },
            {
                'ordinal': 1,
                'boundary_type': 'end',
                'keep_frame_id': 'f-end',
                'cut_frame_id': 'f',
                'selected_frame_id': 'f-end',
                'selected_pts': 1,
                'method': 'scdet',
                'invocation_id': None,
            },
        ],
        [{
            'ordinal': 0,
            'start_pts': 0,
            'end_pts': 1,
            'time_base_num': 1,
            'time_base_den': 1000,
        }],
    )
    connection.execute(
        """UPDATE pass2_run SET status='completed',result_hash=?,
               completed_at='2026-12-19T12:05:00Z' WHERE pass2_run_id='p2'""",
        (result_hash,),
    )
    with pytest.raises(sqlite3.IntegrityError, match="terminal Pass 2 run"):
        connection.execute(
            "UPDATE pass2_run SET configuration_json='{}' WHERE pass2_run_id='p2'"
        )
    connection.close()


def test_pass2_vision_boundary_requires_completed_invocation_provenance():
    connection = sqlite3.connect(":memory:")
    initialize_database(connection)
    _insert_pass2_fixture(connection)
    connection.execute(
        """INSERT INTO pass2_boundary_task(
               boundary_task_id,pass2_run_id,boundary_type,keep_frame_id,cut_frame_id,ordinal
           ) VALUES ('task','p2','start','before','f',0)"""
    )
    connection.execute(
        "UPDATE pass2_run SET status='running',started_at='2026-12-19T12:00:00Z' WHERE pass2_run_id='p2'"
    )
    with pytest.raises(sqlite3.IntegrityError, match="requires its model invocation"):
        connection.execute(
            """INSERT INTO pass2_boundary_result(
                   boundary_result_id,boundary_task_id,method,selected_frame_id
               ) VALUES ('result','task','vision','f')"""
        )
    connection.close()


def test_source_revision_identity_is_immutable_and_active_source_stays_verified():
    connection = sqlite3.connect(":memory:")
    initialize_database(connection)
    _insert_minimal_source(connection)
    connection.execute(
        "UPDATE project SET active_source_revision_id='s' WHERE project_id='p'"
    )
    with pytest.raises(sqlite3.IntegrityError, match="source revision must remain verified"):
        connection.execute(
            "UPDATE source_media_revision SET verification_status='mismatch' WHERE source_revision_id='s'"
        )
    with pytest.raises(sqlite3.IntegrityError, match="source revision identity is immutable"):
        connection.execute(
            "UPDATE source_media_revision SET file_size=2 WHERE source_revision_id='s'"
        )
    connection.close()


def test_source_location_path_is_immutable_and_location_history_is_append_only():
    connection = sqlite3.connect(":memory:")
    initialize_database(connection)
    _insert_minimal_source(connection)
    connection.execute(
        """INSERT INTO source_media_location(
               location_id,source_revision_id,path,is_current,verified_at
           ) VALUES ('loc','s','D:/Movies/movie.mkv',1,'2026-12-19T12:00:00Z')"""
    )
    with pytest.raises(sqlite3.IntegrityError, match="source location identity is immutable"):
        connection.execute(
            "UPDATE source_media_location SET path='E:/Movies/movie.mkv' WHERE location_id='loc'"
        )
    connection.execute(
        "UPDATE source_media_location SET is_current=0 WHERE location_id='loc'"
    )
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        connection.execute("DELETE FROM source_media_location WHERE location_id='loc'")
    connection.close()


def test_artifact_content_identity_is_immutable_but_availability_can_change():
    connection = sqlite3.connect(":memory:")
    initialize_database(connection)
    _insert_minimal_source(connection)
    connection.execute(
        """INSERT INTO artifact(
               artifact_id,project_id,source_revision_id,role,relative_path,byte_length
           ) VALUES ('a','p','s','frame_image','frames/f.png',10)"""
    )
    connection.execute(
        "UPDATE artifact SET availability_status='missing' WHERE artifact_id='a'"
    )
    with pytest.raises(sqlite3.IntegrityError, match="artifact identity and content metadata are immutable"):
        connection.execute(
            "UPDATE artifact SET relative_path='frames/other.png' WHERE artifact_id='a'"
        )
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        connection.execute("DELETE FROM artifact WHERE artifact_id='a'")
    connection.close()


def test_dsa_human_review_scope_must_match_frame_project():
    connection = sqlite3.connect(":memory:")
    initialize_database(connection)
    _insert_dsa_model_run_fixture(connection)
    connection.execute(
        "INSERT INTO project(project_id,format_version,name) VALUES ('p2',1,'Other Movie')"
    )
    connection.execute(
        """INSERT INTO source_media_revision(
               source_revision_id,project_id,revision_number,original_path,file_size,verification_status
           ) VALUES ('s2','p2',1,'other.mkv',1,'verified')"""
    )
    connection.execute(
        """INSERT INTO video_stream(
               stream_id,source_revision_id,stream_index,time_base_num,time_base_den
           ) VALUES ('v2','s2',0,1,1000)"""
    )
    connection.execute(
        """INSERT INTO canonical_frame(
               frame_id,project_id,source_revision_id,stream_id,pts
           ) VALUES ('f2','p2','s2','v2',0)"""
    )
    connection.execute(
        """INSERT INTO review_scope(
               review_scope_id,scope_type,target_revision_id,definition_hash
           ) VALUES ('scope','dsa_target','target-r1','scope-hash')"""
    )
    with pytest.raises(sqlite3.IntegrityError, match="must belong to frame project"):
        connection.execute(
            """INSERT INTO human_assessment(
                   human_assessment_id,frame_id,review_scope_id,decision
               ) VALUES ('human','f2','scope','KEEP')"""
        )
    connection.close()


def test_taxonomy_review_subcategory_must_belong_to_exact_category_revision():
    connection = sqlite3.connect(":memory:")
    initialize_database(connection)
    connection.execute(
        "INSERT INTO taxonomy(taxonomy_id,name) VALUES ('tax','Taxonomy')"
    )
    connection.execute(
        """INSERT INTO taxonomy_revision(
               taxonomy_revision_id,taxonomy_id,revision_number,definition_json
           ) VALUES ('tr','tax',1,'{}')"""
    )
    connection.execute(
        "INSERT INTO taxonomy_category(category_id,taxonomy_revision_id,name) VALUES ('c1','tr','Category 1')"
    )
    connection.execute(
        "INSERT INTO taxonomy_category(category_id,taxonomy_revision_id,name) VALUES ('c2','tr','Category 2')"
    )
    connection.execute(
        "INSERT INTO taxonomy_subcategory(subcategory_id,category_id,name) VALUES ('sub1','c1','Subcategory')"
    )
    with pytest.raises(sqlite3.IntegrityError, match="exact category and taxonomy revision"):
        connection.execute(
            """INSERT INTO review_scope(
                   review_scope_id,scope_type,taxonomy_revision_id,category_id,subcategory_id,definition_hash
               ) VALUES ('scope','taxonomy','tr','c2','sub1','scope-hash')"""
        )
    connection.close()


def test_review_scope_rejects_mixed_dsa_and_taxonomy_dimensions():
    connection = sqlite3.connect(":memory:")
    initialize_database(connection)
    _insert_dsa_model_run_fixture(connection)
    connection.execute(
        "INSERT INTO taxonomy(taxonomy_id,name) VALUES ('tax','Taxonomy')"
    )
    connection.execute(
        """INSERT INTO taxonomy_revision(
               taxonomy_revision_id,taxonomy_id,revision_number,definition_json
           ) VALUES ('tr','tax',1,'{}')"""
    )
    with pytest.raises(sqlite3.IntegrityError, match="only an exact target revision"):
        connection.execute(
            """INSERT INTO review_scope(
                   review_scope_id,scope_type,target_revision_id,taxonomy_revision_id,definition_hash
               ) VALUES ('scope','dsa_target','target-r1','tr','scope-hash')"""
        )
    connection.close()


def test_current_source_location_requires_verification_timestamp():
    connection = sqlite3.connect(":memory:")
    initialize_database(connection)
    _insert_minimal_source(connection)
    with pytest.raises(sqlite3.IntegrityError, match="requires a verification timestamp"):
        connection.execute(
            """INSERT INTO source_media_location(
                   location_id,source_revision_id,path,is_current
               ) VALUES ('loc','s','D:/Movies/movie.mkv',1)"""
        )
    connection.close()


def test_current_source_location_prevents_source_revision_becoming_unverified():
    connection = sqlite3.connect(":memory:")
    initialize_database(connection)
    _insert_minimal_source(connection)
    connection.execute(
        """INSERT INTO source_media_location(
               location_id,source_revision_id,path,is_current,verified_at
           ) VALUES ('loc','s','D:/Movies/movie.mkv',1,'2026-12-19T12:00:00Z')"""
    )
    with pytest.raises(sqlite3.IntegrityError, match="must remain verified"):
        connection.execute(
            "UPDATE source_media_revision SET verification_status='mismatch' WHERE source_revision_id='s'"
        )
    connection.execute(
        "UPDATE source_media_location SET is_current=0 WHERE location_id='loc'"
    )
    connection.execute(
        "UPDATE source_media_revision SET verification_status='mismatch' WHERE source_revision_id='s'"
    )
    connection.close()


def test_dsa_request_without_model_run_cannot_claim_execution_state():
    connection = sqlite3.connect(":memory:")
    initialize_database(connection)
    _insert_dsa_model_run_fixture(connection, include_model_run=False)
    with pytest.raises(sqlite3.IntegrityError, match="without a model run may only fail or cancel"):
        connection.execute(
            "UPDATE dsa_request SET status='running' WHERE dsa_request_id='request'"
        )
    connection.close()


def test_pass1_scan_is_pinned_to_model_run_and_status_stays_synchronized():
    connection = sqlite3.connect(":memory:")
    initialize_database(connection)
    _insert_minimal_source(connection)
    connection.execute(
        """INSERT INTO canonical_frame(
               frame_id,project_id,source_revision_id,stream_id,pts
           ) VALUES ('f','p','s','v',0)"""
    )
    connection.execute(
        """INSERT INTO frame_set(frame_set_id,project_id,source_revision_id,purpose)
           VALUES ('fs','p','s','pass1_window_input')"""
    )
    connection.execute(
        "INSERT INTO frame_set_member(frame_set_id,ordinal,frame_id) VALUES ('fs',0,'f')"
    )
    connection.execute(
        """UPDATE frame_set SET member_count=1,semantic_hash='pass1-hash',
               status='sealed' WHERE frame_set_id='fs'"""
    )
    connection.execute("INSERT INTO taxonomy(taxonomy_id,name) VALUES ('tax','Taxonomy')")
    connection.execute(
        """INSERT INTO taxonomy_revision(
               taxonomy_revision_id,taxonomy_id,revision_number,definition_json
           ) VALUES ('tax-r1','tax',1,'{}')"""
    )
    connection.execute(
        "INSERT INTO pass1_scan_profile(profile_id,project_id,name) VALUES ('profile','p','Profile')"
    )
    connection.execute(
        """INSERT INTO pass1_scan_profile_revision(
               profile_revision_id,profile_id,revision_number,taxonomy_revision_id,configuration_json
           ) VALUES ('profile-r1','profile',1,'tax-r1','{}')"""
    )
    connection.execute(
        """INSERT INTO pass1_scan(
               pass1_scan_id,project_id,source_revision_id,profile_revision_id,input_frame_set_id
           ) VALUES ('scan','p','s','profile-r1','fs')"""
    )
    connection.execute(
        """INSERT INTO model_run(
               model_run_id,project_id,source_revision_id,workflow_type,input_frame_set_id,
               pass1_scan_id,profile_revision_id,model_name
           ) VALUES ('run','p','s','pass1','fs','scan','profile-r1','test-model')"""
    )
    connection.execute("UPDATE model_run SET status='running' WHERE model_run_id='run'")
    assert connection.execute(
        "SELECT status FROM pass1_scan WHERE pass1_scan_id='scan'"
    ).fetchone()[0] == "running"
    connection.execute(
        """UPDATE model_run SET status='failed',completed_at='2026-12-19T12:00:00Z'
           WHERE model_run_id='run'"""
    )
    assert connection.execute(
        "SELECT status FROM pass1_scan WHERE pass1_scan_id='scan'"
    ).fetchone()[0] == "failed"
    with pytest.raises(sqlite3.IntegrityError, match="invalid Pass 1 scan status transition"):
        connection.execute(
            "UPDATE pass1_scan SET status='cancelled' WHERE pass1_scan_id='scan'"
        )
    connection.close()


def _completed_export_run(interval_id="cut", *, end_method="scdet"):
    connection = sqlite3.connect(":memory:")
    initialize_database(connection)
    _insert_pass2_fixture(connection)
    connection.execute(
        """INSERT INTO pass2_boundary_task(
               boundary_task_id,pass2_run_id,boundary_type,keep_frame_id,cut_frame_id,ordinal
           ) VALUES
               ('task-start','p2','start','before','f',0),
               ('task-end','p2','end','f-end','f',1)"""
    )
    connection.execute(
        "UPDATE pass2_run SET status='running',started_at='2026-12-19T12:00:00Z' WHERE pass2_run_id='p2'"
    )
    connection.execute(
        """INSERT INTO pass2_boundary_result(
               boundary_result_id,boundary_task_id,method,selected_frame_id
           ) VALUES ('result-start','task-start','scdet','f')"""
    )
    connection.execute(
        """INSERT INTO pass2_boundary_result(
               boundary_result_id,boundary_task_id,method,selected_frame_id
           ) VALUES ('result-end','task-end',?,'f-end')""", (end_method,)
    )
    connection.execute(
        """INSERT INTO pass2_cut_interval(
               cut_interval_id,pass2_run_id,start_result_id,end_result_id,
               start_time_num,end_time_num,time_base_num,time_base_den,ordinal
           ) VALUES (?,'p2','result-start','result-end',0,1,1,1000,0)""", (interval_id,)
    )
    result_hash = pass2_result_hash(
        *connection.execute("SELECT handoff_hash,block_builder_hash FROM pass2_run").fetchone(),
        [
            {
                "ordinal": 0, "boundary_type": "start",
                "keep_frame_id": "before", "cut_frame_id": "f",
                "selected_frame_id": "f", "selected_pts": 0,
                "method": "scdet", "invocation_id": None,
            },
            {
                "ordinal": 1, "boundary_type": "end",
                "keep_frame_id": "f-end", "cut_frame_id": "f",
                "selected_frame_id": "f-end", "selected_pts": 1,
                "method": end_method, "invocation_id": None,
            },
        ],
        [{
            "ordinal": 0, "start_pts": 0, "end_pts": 1,
            "time_base_num": 1, "time_base_den": 1000,
        }],
    )
    connection.execute(
        """UPDATE pass2_run SET status='completed',result_hash=?,
               completed_at='2026-12-19T12:05:00Z' WHERE pass2_run_id='p2'""",
        (result_hash,),
    )

    return connection, result_hash


def test_pass2_cut_interval_export_is_canonical_exact_and_read_only(tmp_path):
    connection, result_hash = _completed_export_run()
    before = connection.execute(
        "SELECT status,result_hash FROM pass2_run WHERE pass2_run_id='p2'"
    ).fetchone()
    payload = build_pass2_cut_interval_export(connection, "p2", result_hash)
    decoded = json.loads(payload)
    interval = decoded["intervals"][0]
    assert payload.endswith(b"\n")
    assert build_pass2_cut_interval_export(connection, "p2", result_hash) == payload
    assert PASS2_CUT_INTERVAL_EXPORT_RECIPE_TYPE == "pass2.cut_intervals.json.v1"
    assert PASS2_CUT_INTERVAL_EXPORT_HANDLER_SPEC.database_input_kinds == ("pass2_run",)
    assert decoded["schema"] == "aeyes.pass2-cut-intervals"
    assert decoded["schema_version"] == 1
    assert decoded["result_hash"] == result_hash
    connection.execute(
        """INSERT INTO artifact(
               artifact_id,project_id,role,relative_path,media_type,availability_status
           ) VALUES (
               'export','p','pass2.cut_intervals.export',
               'exports/pass2/cuts.json','application/json','missing'
           )"""
    )
    connection.execute(
        """INSERT INTO reconstruction_recipe(
               recipe_id,output_artifact_id,recipe_type,configuration_json
           ) VALUES ('recipe','export',?,?)""",
        (
            PASS2_CUT_INTERVAL_EXPORT_RECIPE_TYPE,
            json.dumps({
                "schema_version": 1,
                "database_inputs": [{
                    "kind": "pass2_run",
                    "id": "p2",
                    "semantic_hash": result_hash,
                }],
                "parameters": {},
            }),
        ),
    )
    plan = plan_reconstruction(
        connection,
        "p",
        asset_root=tmp_path,
        handlers={
            PASS2_CUT_INTERVAL_EXPORT_RECIPE_TYPE:
                PASS2_CUT_INTERVAL_EXPORT_HANDLER_SPEC,
        },
    )
    assert plan.items[0].status == "ready"
    assert plan.items[0].database_dependencies == ("pass2_run:p2",)
    assert interval["start_time_seconds"] == {"numerator": 0, "denominator": 1}
    assert interval["end_time_seconds"] == {"numerator": 1, "denominator": 1000}
    assert interval["time_base"] == {"numerator": 1, "denominator": 1000}
    with pytest.raises(ValueError, match="pinned input hash"):
        build_pass2_cut_interval_export(connection, "p2", "stale-result-hash")
    assert connection.execute(
        "SELECT status,result_hash FROM pass2_run WHERE pass2_run_id='p2'"
    ).fetchone() == before

    # Simulate a damaged historical interval after checking the SQL guard.
    connection.execute(
        """INSERT INTO pass2_run(
               pass2_run_id,project_id,source_revision_id,handoff_id,
               block_builder_revision_id,handoff_hash,block_builder_hash,
               configuration_json,configuration_hash
           ) SELECT 'p2-bad-timestamp',project_id,source_revision_id,handoff_id,
                    block_builder_revision_id,handoff_hash,block_builder_hash,
                    configuration_json,configuration_hash
             FROM pass2_run WHERE pass2_run_id='p2'"""
    )
    connection.execute(
        """INSERT INTO pass2_boundary_task(
               boundary_task_id,pass2_run_id,boundary_type,keep_frame_id,cut_frame_id,ordinal
           ) VALUES
               ('task-time-start','p2-bad-timestamp','start','before','f',0),
               ('task-time-end','p2-bad-timestamp','end','f-end','f',1)"""
    )
    connection.execute(
        """UPDATE pass2_run SET status='running',started_at='2026-12-19T13:00:00Z'
           WHERE pass2_run_id='p2-bad-timestamp'"""
    )
    connection.execute(
        """INSERT INTO pass2_boundary_result(
               boundary_result_id,boundary_task_id,method,selected_frame_id
           ) VALUES
               ('result-time-start','task-time-start','scdet','f'),
               ('result-time-end','task-time-end','scdet','f-end')"""
    )
    with pytest.raises(sqlite3.IntegrityError, match="timestamps must match"):
        connection.execute("INSERT INTO pass2_cut_interval VALUES ('bad','p2-bad-timestamp',"
                           "'result-time-start','result-time-end',0,2,1,1000,0)")
    connection.execute("DROP TRIGGER pass2_interval_editorial_scope")
    connection.execute("DROP TRIGGER pass2_complete_editorial_scope")
    connection.execute(
        """INSERT INTO pass2_cut_interval(
               cut_interval_id,pass2_run_id,start_result_id,end_result_id,
               start_time_num,end_time_num,time_base_num,time_base_den,ordinal
           ) VALUES (
               'cut-bad-timestamp','p2-bad-timestamp','result-time-start',
               'result-time-end',0,2,1,1000,0
           )"""
    )
    bad_timestamp_hash = pass2_result_hash(
        *connection.execute("SELECT handoff_hash,block_builder_hash FROM pass2_run").fetchone(),
        [
            {
                "ordinal": 0, "boundary_type": "start",
                "keep_frame_id": "before", "cut_frame_id": "f",
                "selected_frame_id": "f", "selected_pts": 0,
                "method": "scdet", "invocation_id": None,
            },
            {
                "ordinal": 1, "boundary_type": "end",
                "keep_frame_id": "f-end", "cut_frame_id": "f",
                "selected_frame_id": "f-end", "selected_pts": 1,
                "method": "scdet", "invocation_id": None,
            },
        ],
        [{
            "ordinal": 0, "start_pts": 0, "end_pts": 2,
            "time_base_num": 1, "time_base_den": 1000,
        }],
    )
    connection.execute(
        """UPDATE pass2_run SET status='completed',result_hash=?,
               completed_at='2026-12-19T13:05:00Z' WHERE pass2_run_id='p2-bad-timestamp'""",
        (bad_timestamp_hash,),
    )
    with pytest.raises(ValueError, match="timestamps must match"):
        build_pass2_cut_interval_export(
            connection, "p2-bad-timestamp", bad_timestamp_hash
        )
    connection.close()


def test_pass2_cut_interval_export_rejects_incomplete_runs():
    connection = sqlite3.connect(":memory:")
    initialize_database(connection)
    _insert_pass2_fixture(connection)
    with pytest.raises(ValueError, match="completed run"):
        build_pass2_cut_interval_export(connection, "p2", "pinned-hash")
    with pytest.raises(ValueError, match="does not exist"):
        build_pass2_cut_interval_export(connection, "missing", "pinned-hash")
    connection.close()


def _export_recipe(*, kind=PASS2_CUT_INTERVAL_EXPORT_RECIPE_TYPE, role="pass2.cut_intervals.export",
                   media="application/json", source=None, count=1, extra="", pin=None):
    connection, digest = _completed_export_run()
    if source == "other":
        connection.execute(
            """INSERT INTO source_media_revision(
                   source_revision_id,project_id,revision_number,original_path,file_size,verification_status
               ) VALUES ('other','p',2,'other.mkv',2,'verified')"""
        )
    connection.execute(
        """INSERT INTO artifact(artifact_id,project_id,role,relative_path,media_type,source_revision_id)
           VALUES ('out','p',?,'cuts.json',?,?)""", (role, media, source),
    )
    config = json.dumps({
        "schema_version": 1,
        "database_inputs": [{"kind": "pass2_run", "id": "p2", "semantic_hash": pin or digest}] * count,
        "parameters": {},
    })
    connection.execute(
        """INSERT INTO reconstruction_recipe(recipe_id,output_artifact_id,recipe_type,configuration_json)
           VALUES ('r','out',?,?)""", (kind, config[:-1] + extra + "}"),
    )
    connection.commit()
    return connection, digest


def test_dispatch_replans_without_writes(tmp_path):
    connection, digest = _export_recipe(source="s")
    connection.execute("PRAGMA query_only=ON")
    before = connection.total_changes
    output = build_reconstruction_output(connection, "p", "r", "out", asset_root=tmp_path)
    assert output.payload == build_pass2_cut_interval_export(connection, "p2", digest)
    assert output.context.source_revision_id == "s"
    assert output.context.result_hash == digest
    assert output.role == "pass2.cut_intervals.export"
    assert output.media_type == "application/json"
    assert not list(tmp_path.iterdir())
    assert connection.total_changes == before
    assert not connection.in_transaction
    with pytest.raises(TypeError):
        TRUSTED_HANDLER_SPECS["other"] = PASS2_CUT_INTERVAL_EXPORT_HANDLER_SPEC
    with pytest.raises(ValueError, match="do not match"):
        build_reconstruction_output(connection, "p", "r", "other", asset_root=tmp_path)
    (tmp_path / "cuts.json").write_bytes(output.payload)
    with pytest.raises(ValueError, match="not ready"):
        build_reconstruction_output(connection, "p", "r", "out", asset_root=tmp_path)
    assert not connection.in_transaction
    connection.close()


@pytest.mark.parametrize("options,reason", [
    ({"kind": "os.system"}, "unregistered"),
    ({"extra": ',"command":"run"'}, "not ready"),
    ({"extra": ',"parameters":{"path":"../output"}'}, "not ready"),
    ({"extra": ',"parameters":{}'}, "duplicate"),
    ({"count": 0}, "exactly one"),
    ({"count": 2}, "exactly one"),
    ({"pin": "stale"}, "not ready"),
    ({"role": "evidence"}, "role"),
    ({"source": "other"}, "source revision"),
    ({"media": "text/plain"}, "media type"),
])
def test_dispatch_rejects_untrusted_recipe(tmp_path, options, reason):
    connection, _ = _export_recipe(**options)
    with pytest.raises(ValueError, match=reason):
        build_reconstruction_output(connection, "p", "r", "out", asset_root=tmp_path)
    assert not connection.in_transaction
    assert not list(tmp_path.iterdir())
    connection.close()


def test_dispatch_rejects_new_dependency_and_preserves_transaction(tmp_path):
    connection, _ = _export_recipe()
    plan = plan_reconstruction(connection, "p", asset_root=tmp_path, handlers=TRUSTED_HANDLER_SPECS)
    assert plan.ready_count == 1
    connection.execute(
        """INSERT INTO artifact(artifact_id,project_id,role,relative_path)
           VALUES ('dep','p','cache','dep.bin')"""
    )
    with pytest.raises(sqlite3.IntegrityError, match="dependencies"):
        connection.execute("INSERT INTO artifact_dependency VALUES ('r','dep')")
    connection.execute("DROP TRIGGER dependency_scope")
    connection.execute("INSERT INTO artifact_dependency VALUES ('r','dep')")
    with pytest.raises(ValueError, match="fresh transaction"):
        build_reconstruction_output(connection, "p", "r", "out", asset_root=tmp_path)
    assert connection.in_transaction
    connection.commit()
    with pytest.raises(ValueError, match="not ready"):
        build_reconstruction_output(connection, "p", "r", "out", asset_root=tmp_path)
    (tmp_path / "dep.bin").write_bytes(b"unexpected")
    with pytest.raises(ValueError, match="artifact dependencies"):
        build_reconstruction_output(connection, "p", "r", "out", asset_root=tmp_path)
    connection.close()


def test_dispatch_rechecks_pin_after_planning(tmp_path):
    connection, _ = _export_recipe()
    plan = plan_reconstruction(connection, "p", asset_root=tmp_path, handlers=TRUSTED_HANDLER_SPECS)
    assert plan.ready_count == 1
    # Simulate a damaged project in this isolated in-memory fixture.
    connection.execute("DROP TRIGGER pass2_run_terminal_update_guard")
    connection.execute("DROP TRIGGER pass2_run_identity_guard")
    connection.execute("UPDATE pass2_run SET result_hash='changed' WHERE pass2_run_id='p2'")
    connection.commit()
    with pytest.raises(ValueError, match="semantic hash"):
        build_reconstruction_output(connection, "p", "r", "out", asset_root=tmp_path)
    connection.close()


def _prepare_stage(root):
    connection, _ = _export_recipe()
    lease = prepare_reconstruction(connection, "p", "r", "worker", asset_root=root)
    return connection, lease


def _phase(connection):
    return json.loads(connection.execute("SELECT state_json FROM project_operation").fetchone()[0])


def test_stage_verifies_reopened_export_without_publishing(tmp_path):
    connection, lease = _prepare_stage(tmp_path)
    assert _phase(connection)["phase"] == "prepared"
    connection.row_factory = sqlite3.Row
    verified = stage_reconstruction(connection, lease, asset_root=tmp_path)
    assert not connection.in_transaction
    assert verified == _phase(connection)
    assert verified["phase"] == "verified"
    assert verified["output_artifact_id"] != "out"
    assert verified["staging_path"] == f".staging/{lease.operation_id}/1/payload.tmp"
    path = tmp_path / verified["staging_path"]
    payload = path.read_bytes()
    assert payload == build_pass2_cut_interval_export(connection, "p2", json.loads(payload)["result_hash"])
    assert verified["byte_length"] == len(payload)
    assert verified["sha256"] == hashlib.sha256(payload).hexdigest()
    assert not (tmp_path / verified["relative_path"]).exists()
    assert not (tmp_path / "cuts.json").exists()
    assert connection.execute("SELECT status FROM project_operation").fetchone()[0] == "running"
    assert connection.execute("SELECT count(*) FROM artifact").fetchone()[0] == 1
    assert connection.execute("SELECT count(*) FROM reconstruction_recipe").fetchone()[0] == 1
    if os.name == "posix":
        assert path.stat().st_mode & 0o077 == 0
        assert path.parent.stat().st_mode & 0o077 == 0
    with pytest.raises(OperationConflictError):
        stage_reconstruction(connection, lease, asset_root=tmp_path)
    second = prepare_reconstruction(connection, "p", "r", "worker", asset_root=tmp_path)
    other = stage_reconstruction(connection, second, asset_root=tmp_path)
    assert other["staging_path"] != verified["staging_path"]
    assert other["sha256"] == verified["sha256"]
    connection.close()


@pytest.mark.parametrize("case", ["owner", "expired", "interrupted", "resumed"])
def test_stage_requires_live_initial_lease(tmp_path, monkeypatch, case):
    from aeyes.project import reconstruction_staging as staging

    connection, lease = _prepare_stage(tmp_path)
    if case == "owner":
        lease = replace(lease, worker_id="other")
    elif case == "expired":
        future = datetime.now(UTC) + timedelta(hours=1)
        monkeypatch.setattr(staging, "_utc_timestamp", lambda _: future)
    else:
        finish_operation(connection, lease.operation_id, lease.worker_id, "interrupted")
        if case == "resumed":
            with pytest.raises(OperationConflictError):
                claim_operation(connection, lease.operation_id, "worker", resume_validated=True)
    monkeypatch.setattr(staging, "_dispatch", lambda *a, **kw: pytest.fail("unexpected dispatch"))
    with pytest.raises(OperationConflictError):
        stage_reconstruction(connection, lease, asset_root=tmp_path)
    assert not list(tmp_path.iterdir())
    assert _phase(connection)["phase"] == "prepared"
    connection.close()


def test_lease_expires_during_generation(tmp_path, monkeypatch):
    from aeyes.project import reconstruction_staging as staging

    connection, lease = _prepare_stage(tmp_path)
    dispatch = staging._dispatch

    def expire(*args, **kwargs):
        output = dispatch(*args, **kwargs)
        future = datetime.now(UTC) + timedelta(hours=1)
        monkeypatch.setattr(staging, "_utc_timestamp", lambda _: future)
        return output

    monkeypatch.setattr(staging, "_dispatch", expire)
    with pytest.raises(OperationConflictError):
        stage_reconstruction(connection, lease, asset_root=tmp_path)
    assert not list(tmp_path.iterdir())
    assert _phase(connection)["phase"] == "prepared"
    connection.close()


@pytest.mark.parametrize("case", ["empty", "oversized", "media", "json", "version", "pts", "extra"])
def test_stage_rejects_malformed_handler_output(tmp_path, monkeypatch, case):
    from aeyes.project import reconstruction_staging as staging

    connection, lease = _prepare_stage(tmp_path)
    dispatch = staging._dispatch

    def malformed(*args, **kwargs):
        output = dispatch(*args, **kwargs)
        if case == "media":
            return replace(output, media_type="text/csv")
        if case == "oversized":
            monkeypatch.setattr(staging, "MAX_EXPORT_BYTES", len(output.payload) - 1)
            return output
        if case in {"empty", "json"}:
            return replace(output, payload=b"" if case == "empty" else b"{")
        value = json.loads(output.payload)
        if case == "version":
            value["schema_version"] = True
        elif case == "pts":
            value["intervals"][0]["start_pts"] = 1
        else:
            value["path"] = "../other"
        payload = json.dumps(value, sort_keys=True, separators=(",", ":")).encode() + b"\n"
        return replace(output, payload=payload)

    monkeypatch.setattr(staging, "_dispatch", malformed)
    with pytest.raises(ValueError):
        stage_reconstruction(connection, lease, asset_root=tmp_path)
    state = _phase(connection)
    assert not connection.in_transaction
    if case in {"empty", "oversized", "media"}:
        assert state["phase"] == "prepared"
        assert not list(tmp_path.iterdir())
    else:
        assert state["phase"] == "staged"
        assert state["sha256"] is None and state["byte_length"] is None
    connection.close()


@pytest.mark.parametrize("case", ["tamper", "truncate", "interrupt", "expire"])
def test_stage_failure_after_staged_commit(tmp_path, monkeypatch, case):
    from aeyes.project import reconstruction_staging as staging

    connection, lease = _prepare_stage(tmp_path)
    path = tmp_path / _phase(connection)["staging_path"]
    active = staging._active

    def after_commit(db, worker, expected=None):
        if expected and expected["phase"] == "staged":
            if case == "tamper":
                path.write_bytes(b"!" + path.read_bytes()[1:])
            elif case == "truncate":
                path.write_bytes(b"short")
            elif case == "interrupt":
                raise InterruptedError("simulated crash")
            else:
                future = datetime.now(UTC) + timedelta(hours=1)
                monkeypatch.setattr(staging, "_utc_timestamp", lambda _: future)
        return active(db, worker, expected)

    monkeypatch.setattr(staging, "_active", after_commit)
    error = {"interrupt": InterruptedError, "expire": OperationConflictError}.get(case, ValueError)
    with pytest.raises(error):
        stage_reconstruction(connection, lease, asset_root=tmp_path)
    assert not connection.in_transaction
    assert path.is_file()
    assert _phase(connection)["phase"] == "staged"
    assert _phase(connection)["sha256"] is None
    connection.close()


def test_stage_never_overwrites_collision(tmp_path):
    connection, lease = _prepare_stage(tmp_path)
    path = tmp_path / _phase(connection)["staging_path"]
    (tmp_path / ".staging").mkdir(mode=0o700)
    path.parent.mkdir(parents=True)
    path.write_bytes(b"preserve")
    with pytest.raises((FileExistsError, PermissionError)):
        stage_reconstruction(connection, lease, asset_root=tmp_path)
    assert path.read_bytes() == b"preserve"
    assert _phase(connection)["phase"] == "prepared"
    connection.close()


@pytest.mark.parametrize("path", [
    "../payload.tmp", "/payload.tmp", r"\\host\share\payload.tmp",
    ".staging/other/1/payload.tmp", ".staging/{op}/2/payload.tmp", ".staging/{op}/1/CON",
])
def test_stage_rejects_unsafe_staging_checkpoint(tmp_path, path):
    connection, lease = _prepare_stage(tmp_path)
    state = _phase(connection)
    state["staging_path"] = path.format(op=lease.operation_id)
    connection.execute("UPDATE project_operation SET state_json=?", (json.dumps(state),))
    connection.commit()
    with pytest.raises(ValueError):
        stage_reconstruction(connection, lease, asset_root=tmp_path)
    assert not list(tmp_path.iterdir())
    connection.close()


@pytest.mark.parametrize("root_link", [True, False])
def test_stage_rejects_symlink_or_junction(tmp_path, root_link):
    connection, lease = _prepare_stage(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    link = tmp_path / ("alias" if root_link else ".staging")
    if os.name == "nt":
        import _winapi

        _winapi.CreateJunction(str(outside), str(link))
    else:
        link.symlink_to(outside, target_is_directory=True)
    with pytest.raises((OSError, ValueError)):
        stage_reconstruction(connection, lease, asset_root=link if root_link else tmp_path)
    assert not list(outside.iterdir())
    assert _phase(connection)["phase"] == "prepared"
    connection.close()


def test_failed_fsync_leaves_prepared_attempt(tmp_path, monkeypatch):
    connection, lease = _prepare_stage(tmp_path)

    flush = os.fsync

    def fail(fd):
        if stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError("flush failure")
        flush(fd)

    monkeypatch.setattr(os, "fsync", fail)
    with pytest.raises(OSError, match="flush failure"):
        stage_reconstruction(connection, lease, asset_root=tmp_path)
    assert _phase(connection)["phase"] == "prepared"
    assert (tmp_path / _phase(connection)["staging_path"]).exists()
    assert not connection.in_transaction
    connection.close()


def test_stage_payload_create_is_exclusive(tmp_path, monkeypatch):
    from aeyes.project.staging_files import _Directory

    connection, lease = _prepare_stage(tmp_path)
    path = tmp_path / _phase(connection)["staging_path"]
    payload = _Directory.payload

    def collide(directory, *, create):
        if create:
            path.write_bytes(b"concurrent writer")
        return payload(directory, create=create)

    monkeypatch.setattr(_Directory, "payload", collide)
    with pytest.raises(FileExistsError):
        stage_reconstruction(connection, lease, asset_root=tmp_path)
    assert _phase(connection)["phase"] == "prepared"
    assert path.read_bytes() == b"concurrent writer"
    connection.close()


def test_stage_defends_against_edit_during_schema_check(tmp_path, monkeypatch):
    from aeyes.project import reconstruction_staging as staging

    connection, lease = _prepare_stage(tmp_path)
    path = tmp_path / _phase(connection)["staging_path"]
    verify = staging._verify_export

    def edit(db, context, data):
        verify(db, context, data)
        path.write_bytes(b"!" + data[1:])

    monkeypatch.setattr(staging, "_verify_export", edit)
    # Windows denies the write through the pinned handle. POSIX detects the edit.
    with pytest.raises((PermissionError, ValueError)):
        stage_reconstruction(connection, lease, asset_root=tmp_path)
    assert _phase(connection)["phase"] == "staged"
    assert _phase(connection)["sha256"] is None
    connection.close()


def test_stage_checkpoint_fails_if_lease_expires_during_flush(tmp_path, monkeypatch):
    from aeyes.project import operations

    connection, lease = _prepare_stage(tmp_path)
    flush = os.fsync

    def expire(fd):
        flush(fd)
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return
        future = datetime.now(UTC) + timedelta(hours=1)
        monkeypatch.setattr(operations, "_utc_timestamp", lambda _: future)

    monkeypatch.setattr(os, "fsync", expire)
    with pytest.raises(OperationConflictError, match="expired"):
        stage_reconstruction(connection, lease, asset_root=tmp_path)
    assert _phase(connection)["phase"] == "prepared"
    assert (tmp_path / _phase(connection)["staging_path"]).is_file()
    assert not connection.in_transaction
    connection.close()


def _verified_export(root):
    db, lease = _prepare_stage(root)
    verified = stage_reconstruction(db, lease, asset_root=root)
    return db, lease, verified, root / verified["staging_path"], root / verified["relative_path"]


def test_publication_reopens_independent_file_and_stops_at_published(tmp_path):
    db, lease, verified, source, destination = _verified_export(tmp_path)
    data = source.read_bytes()
    published = publish_reconstruction(db, lease, verified, asset_root=tmp_path)
    assert published == _phase(db) == dict(verified, phase="published")
    assert destination == tmp_path / "exports" / "pass2" / (verified["output_artifact_id"] + ".json")
    assert destination.read_bytes() == data
    assert not destination.samefile(source)
    assert hashlib.sha256(data).hexdigest() == published["sha256"]
    assert len(data) == published["byte_length"]
    assert not db.in_transaction
    assert db.execute("SELECT status FROM project_operation").fetchone()[0] == "running"
    assert db.execute("SELECT artifact_id FROM artifact").fetchall() == [("out",)]
    assert db.execute("SELECT count(*) FROM reconstruction_recipe").fetchone()[0] == 1
    assert not (tmp_path / "cuts.json").exists()
    with pytest.raises(OperationConflictError):
        publish_reconstruction(db, lease, verified, asset_root=tmp_path)
    source.write_bytes(b"later change")
    assert destination.read_bytes() == data
    db.close()


@pytest.mark.parametrize("case", ["owner", "expired", "interrupted", "phase", "path", "pin", "dependency"])
def test_publication_rechecks_lease_checkpoint_and_recipe(tmp_path, monkeypatch, case):
    from aeyes.project import reconstruction_staging as staging

    db, lease, verified, source, destination = _verified_export(tmp_path)
    if case == "owner":
        lease = replace(lease, worker_id="wrong")
    elif case == "expired":
        future = datetime.now(UTC) + timedelta(hours=1)
        monkeypatch.setattr(staging, "_utc_timestamp", lambda _: future)
    elif case == "interrupted":
        finish_operation(db, lease.operation_id, lease.worker_id, "interrupted")
    elif case in {"phase", "path"}:
        changed = dict(verified, relative_path="other.json")
        if case == "phase":
            changed = dict(verified, phase="staged", byte_length=None, sha256=None)
        db.execute("UPDATE project_operation SET state_json=?", (json.dumps(changed),))
    elif case == "pin":
        db.execute("DROP TRIGGER pass2_run_terminal_update_guard")
        db.execute("DROP TRIGGER pass2_run_identity_guard")
        db.execute("UPDATE pass2_run SET result_hash='stale'")
    else:
        db.execute(
            """INSERT INTO artifact(artifact_id,project_id,role,relative_path)
               VALUES ('dep','p','cache','dep.bin')"""
        )
        db.execute("DROP TRIGGER dependency_scope")
        db.execute("INSERT INTO artifact_dependency VALUES ('r','dep')")
    db.commit()
    before = _phase(db)
    error = ValueError if case in {"pin", "dependency"} else OperationConflictError
    with pytest.raises(error):
        publish_reconstruction(db, lease, verified, asset_root=tmp_path)
    assert source.is_file() and not destination.exists()
    assert not (tmp_path / "other.json").exists()
    assert _phase(db) == before
    db.close()


@pytest.mark.parametrize("change", ["replace", "truncate", "digest", "link", "move"])
def test_publication_rejects_changed_staging(tmp_path, change):
    db, lease, verified, source, destination = _verified_export(tmp_path)
    data = source.read_bytes()
    if change == "replace":
        source.rename(source.with_suffix(".old"))
        source.write_bytes(data)
    elif change == "truncate":
        source.write_bytes(data[:-1])
    elif change == "digest":
        source.write_bytes(b"x" + data[1:])
    elif change == "link":
        os.link(source, tmp_path / "alias")
    else:
        old = source.parent.with_name("moved")
        source.parent.rename(old)
        source.parent.mkdir(mode=0o700)
        (old / source.name).rename(source)
    with pytest.raises(PermissionError if os.name == "nt" and change == "move" else ValueError):
        publish_reconstruction(db, lease, verified, asset_root=tmp_path)
    assert not destination.exists()
    assert _phase(db) == verified
    db.close()


@pytest.mark.parametrize("part", ["exports", "pass2", "attempt"])
def test_publication_rejects_directory_links(tmp_path, part):
    db, lease, verified, source, destination = _verified_export(tmp_path)
    outside = tmp_path / "outside"
    if part == "attempt":
        link = source.parent
        link.rename(outside)
    else:
        outside.mkdir()
        link = destination.parent if part == "pass2" else tmp_path / "exports"
        link.parent.mkdir(exist_ok=True)
    before = list(outside.iterdir())
    if os.name == "nt":
        import _winapi

        _winapi.CreateJunction(str(outside), str(link))
    else:
        link.symlink_to(outside, target_is_directory=True)
    with pytest.raises((ValueError, OSError)):
        publish_reconstruction(db, lease, verified, asset_root=tmp_path)
    assert list(outside.iterdir()) == before
    assert _phase(db) == verified
    db.close()


@pytest.mark.parametrize("late", [False, True])
def test_publication_never_clobbers_a_competing_creator(tmp_path, monkeypatch, late):
    from concurrent.futures import ThreadPoolExecutor

    from aeyes.project import reconstruction_publication as publication

    db, lease, verified, source, destination = _verified_export(tmp_path)
    install = publication._install

    def race(candidate, target, name):
        with ThreadPoolExecutor(max_workers=1) as pool:
            pool.submit(destination.write_bytes, b"competitor").result()
        install(candidate, target, name)

    if late:
        monkeypatch.setattr(publication, "_install", race)
    else:
        destination.parent.mkdir(parents=True)
        destination.write_bytes(b"competitor")
    with pytest.raises(OSError):
        publish_reconstruction(db, lease, verified, asset_root=tmp_path)
    assert destination.read_bytes() == b"competitor"
    assert source.is_file() and _phase(db) == verified
    db.close()


@pytest.mark.parametrize("failure", ["unsupported", "reopen", "checkpoint"])
def test_publication_failure_preserves_recovery_evidence(tmp_path, monkeypatch, failure):
    from aeyes.project import reconstruction_publication as publication

    db, lease, verified, source, destination = _verified_export(tmp_path)

    def fail(*args, **kwargs):
        raise OSError("injected publication failure")

    hook = {
        "unsupported": "_install", "reopen": "_reopen",
        "checkpoint": "advance_reconstruction_checkpoint",
    }[failure]
    with monkeypatch.context() as patch:
        patch.setattr(publication, hook, fail)
        with pytest.raises(OSError, match="injected publication failure"):
            publish_reconstruction(db, lease, verified, asset_root=tmp_path)
    assert not db.in_transaction
    assert _phase(db) == verified and source.is_file()
    if failure == "unsupported":
        assert not destination.exists()
    else:
        assert destination.read_bytes() == source.read_bytes()
        # Even identical bytes do not authorize adoption after a crash.
        with pytest.raises(OSError):
            publish_reconstruction(db, lease, verified, asset_root=tmp_path)
        assert _phase(db) == verified
    db.close()


def test_two_native_publishers_compete_for_one_name(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from aeyes.project import reconstruction_publication as publication
    from aeyes.project.staging_files import pinned_root

    barrier = Barrier(2)
    with pinned_root(tmp_path) as tree:
        target = tree.exports()
        attempts = [tree.attempt(key, 1, create=True) for key in ("first", "second")]

        def compete(index):
            data = bytes([index]) * 8192
            with publication._candidate(attempts[index]) as candidate:
                candidate.write(data)
                candidate.flush()
                os.fsync(candidate.fileno())
                barrier.wait(timeout=10)
                try:
                    publication._install(candidate, target, "contest.json")
                except OSError:
                    return None
                return data

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(compete, (0, 1)))
        assert results.count(None) == 1
        assert (target.path / "contest.json").read_bytes() == next(x for x in results if x)


def test_publication_lost_lease_after_install_never_advances(tmp_path, monkeypatch):
    from aeyes.project import reconstruction_publication as publication
    from aeyes.project import reconstruction_staging as staging

    db, lease, verified, source, destination = _verified_export(tmp_path)
    install = publication._install

    def expire(*args):
        install(*args)
        future = datetime.now(UTC) + timedelta(hours=1)
        monkeypatch.setattr(staging, "_utc_timestamp", lambda _: future)

    monkeypatch.setattr(publication, "_install", expire)
    with pytest.raises(OperationConflictError):
        publish_reconstruction(db, lease, verified, asset_root=tmp_path)
    assert _phase(db) == verified
    assert not db.in_transaction
    assert destination.read_bytes() == source.read_bytes()
    db.close()


def test_publication_content_change_during_checkpoint_rolls_back(tmp_path, monkeypatch):
    from aeyes.project import reconstruction_publication as publication

    db, lease, verified, source, destination = _verified_export(tmp_path)
    advance = publication.advance_reconstruction_checkpoint

    def change(*args):
        advance(*args)
        assert _phase(db)["phase"] == "published"
        destination.write_bytes(b"x" * verified["byte_length"])

    monkeypatch.setattr(publication, "advance_reconstruction_checkpoint", change)
    # The publishing handle denies the edit on Windows. Linux detects it before COMMIT.
    with pytest.raises((ValueError, PermissionError)) as failure:
        publish_reconstruction(db, lease, verified, asset_root=tmp_path)
    assert lease.operation_id in failure.value.__notes__[0]
    assert _phase(db) == verified
    assert source.exists() and destination.exists()
    db.close()


def test_publication_rejects_checkpoint_without_live_identity(tmp_path):
    db, lease, verified, source, destination = _verified_export(tmp_path)
    with pytest.raises(TypeError, match="original staging result"):
        publish_reconstruction(db, lease, _phase(db), asset_root=tmp_path)
    verified["relative_path"] = "untrusted.json"
    with pytest.raises(OperationConflictError):
        publish_reconstruction(db, lease, verified, asset_root=tmp_path)
    assert source.is_file() and not destination.exists()
    assert not (tmp_path / "untrusted.json").exists()
    db.close()


def _published_export(root):
    db, lease, verified, source, destination = _verified_export(root)
    published = publish_reconstruction(db, lease, verified, asset_root=root)
    return db, lease, published, source, destination


def _registration_rows(db):
    return tuple(
        db.execute(f"SELECT * FROM {table} ORDER BY rowid").fetchall()
        for table in ("artifact", "reconstruction_recipe", "artifact_dependency", "project_operation")
    )


def test_registration_completes_lifecycle_and_preserves_history(tmp_path):
    db, lease, published, stage, path = _published_export(tmp_path)
    before = _registration_rows(db)
    registered = register_reconstruction(db, lease, published, asset_root=tmp_path)
    assert not db.in_transaction
    assert _phase(db) == registered == dict(published, phase="registered")
    assert db.execute(
        """SELECT status,lease_owner,lease_expires_at,heartbeat_at,completed_at IS NOT NULL
           FROM project_operation"""
    ).fetchone() == ("completed", None, None, None, 1)
    assert db.execute(
        """SELECT project_id,source_revision_id,role,relative_path,media_type,byte_length,
                  sha256,availability_status FROM artifact WHERE artifact_id=?""",
        (published["output_artifact_id"],),
    ).fetchone() == (
        "p", "s", "pass2.cut_intervals.export", path.relative_to(tmp_path).as_posix(),
        "application/json", len(path.read_bytes()), hashlib.sha256(path.read_bytes()).hexdigest(),
        "available",
    )
    artifacts, recipes, edges, _ = _registration_rows(db)
    assert artifacts[:-1] == before[0]
    assert recipes[:-1] == before[1]
    assert registered["recipe_id"] == recipes[0][0] == "r"
    assert recipes[1][0] != "r" and recipes[1][1] == published["output_artifact_id"]
    assert recipes[1][2:4] == recipes[0][2:4]
    assert edges == []
    assert stage.read_bytes() == path.read_bytes()
    with pytest.raises(OperationConflictError):
        register_reconstruction(db, lease, published, asset_root=tmp_path)
    # A subsequent independent rebuild appends history, including for identical bytes.
    lease2 = prepare_reconstruction(db, "p", "r", "worker", asset_root=tmp_path)
    verified2 = stage_reconstruction(db, lease2, asset_root=tmp_path)
    published2 = publish_reconstruction(db, lease2, verified2, asset_root=tmp_path)
    register_reconstruction(db, lease2, published2, asset_root=tmp_path)
    after = _registration_rows(db)
    assert after[0][:-1] == artifacts and after[1][:-1] == recipes
    assert path.read_bytes() == (tmp_path / published2["relative_path"]).read_bytes()
    assert db.execute("PRAGMA foreign_key_check").fetchall() == []
    db.close()


@pytest.mark.parametrize("step", [
    "AFTER INSERT ON artifact",
    "AFTER INSERT ON reconstruction_recipe",
    "AFTER UPDATE OF state_json ON project_operation",
    "AFTER UPDATE OF status ON project_operation WHEN NEW.status='completed'",
])
def test_registration_rolls_back_every_step(tmp_path, step):
    db, lease, published, stage, path = _published_export(tmp_path)
    before = _registration_rows(db)
    db.execute(f"""CREATE TEMP TRIGGER inject {step}
                   BEGIN SELECT RAISE(ABORT, 'injected failure'); END""")
    with pytest.raises(sqlite3.IntegrityError, match="injected failure"):
        register_reconstruction(db, lease, published, asset_root=tmp_path)
    assert not db.in_transaction and _registration_rows(db) == before
    assert _phase(db) == published
    assert stage.is_file() and path.is_file()
    db.close()


@pytest.mark.parametrize("case", ["wrong", "stale", "expired", "interrupted", "during", "phase", "id"])
def test_registration_checks_live_lease_and_exact_checkpoint(tmp_path, monkeypatch, case):
    from aeyes.project import operations, reconstruction_registration

    db, lease, published, _, _ = _published_export(tmp_path)
    future = datetime.now(UTC) + timedelta(hours=1)
    if case == "wrong":
        lease = replace(lease, worker_id="competing")
    elif case == "stale":
        lease = replace(lease, attempt_number=2)
    elif case == "expired":
        from aeyes.project import reconstruction_staging

        monkeypatch.setattr(reconstruction_staging, "_utc_timestamp", lambda _: future)
    elif case == "interrupted":
        finish_operation(db, lease.operation_id, lease.worker_id, "interrupted")
    elif case == "during":
        advance = reconstruction_registration.advance_reconstruction_checkpoint

        def expire(*args):
            advance(*args)
            monkeypatch.setattr(operations, "_utc_timestamp", lambda _: future)

        monkeypatch.setattr(reconstruction_registration, "advance_reconstruction_checkpoint", expire)
    else:
        changed = dict(published, phase="verified")
        if case == "id":
            changed = dict(published, output_artifact_id="a" * 32)
        db.execute("UPDATE project_operation SET state_json=?", (json.dumps(changed),))
        db.commit()
    before = _registration_rows(db)
    with pytest.raises(OperationConflictError):
        register_reconstruction(db, lease, published, asset_root=tmp_path)
    assert _registration_rows(db) == before
    db.close()


@pytest.mark.parametrize("case", ["missing", "digest", "short", "same_bytes", "alias", "parent"])
def test_registration_rejects_missing_or_changed_publication(tmp_path, case):
    db, lease, published, stage, path = _published_export(tmp_path)
    data = path.read_bytes()
    if case in {"same_bytes", "missing"}:
        path.rename(path.with_suffix(".moved"))
        if case == "same_bytes":
            path.write_bytes(data)
    elif case == "digest":
        path.write_bytes(b"x" + data[1:])
    elif case == "short":
        path.write_bytes(data[:-1])
    elif case == "alias":
        os.link(path, tmp_path / "alias")
    else:
        old = path.parent.with_name("old")
        path.parent.rename(old)
        path.parent.mkdir()
        (old / path.name).rename(path)
    before = _registration_rows(db)
    with pytest.raises((ValueError, OSError)):
        register_reconstruction(db, lease, published, asset_root=tmp_path)
    assert _registration_rows(db) == before and stage.is_file()
    db.close()


@pytest.mark.parametrize("case", ["foreign", "dependency", "pin", "role", "media", "duplicate"])
def test_registration_rechecks_provenance_and_identity(tmp_path, case):
    db, lease, published, _, _ = _published_export(tmp_path)
    if case == "foreign":
        db.execute("INSERT INTO project(project_id,format_version,name) VALUES ('q',1,'Other')")
        db.execute("DROP TRIGGER artifact_identity_guard")
        db.execute("UPDATE artifact SET project_id='q' WHERE artifact_id='out'")
    elif case == "dependency":
        db.execute(
            """INSERT INTO artifact(artifact_id,project_id,role,relative_path)
               VALUES ('dep','p','cache','dep.bin')"""
        )
        db.execute("DROP TRIGGER dependency_scope")
        db.execute("INSERT INTO artifact_dependency VALUES ('r','dep')")
    elif case == "pin":
        db.execute("DROP TRIGGER pass2_run_terminal_update_guard")
        db.execute("DROP TRIGGER pass2_run_identity_guard")
        db.execute("UPDATE pass2_run SET result_hash='changed'")
    elif case == "duplicate":
        db.execute(
            """INSERT INTO artifact(artifact_id,project_id,role,relative_path)
               VALUES (?,'p','cache','other.bin')""", (published["output_artifact_id"],),
        )
    else:
        db.execute("DROP TRIGGER artifact_identity_guard")
        field = "role" if case == "role" else "media_type"
        db.execute(f"UPDATE artifact SET {field}='unexpected'")
    db.commit()
    before = _registration_rows(db)
    with pytest.raises(ValueError):
        register_reconstruction(db, lease, published, asset_root=tmp_path)
    assert _registration_rows(db) == before
    db.close()


def test_registration_serializes_competing_connections(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    db, lease, published, _, _ = _published_export(tmp_path)
    project = tmp_path / "race.aeyes"
    disk = connect_database(project)
    db.backup(disk)
    db.close()
    barrier = Barrier(2)

    def compete():
        connection = connect_database(project)
        try:
            barrier.wait(timeout=10)
            register_reconstruction(connection, lease, published, asset_root=tmp_path)
            return "registered"
        except OperationConflictError:
            return "rejected"
        finally:
            connection.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        tasks = [pool.submit(compete) for _ in range(2)]
        assert sorted(task.result() for task in tasks) == ["registered", "rejected"]
    assert _phase(disk)["phase"] == "registered"
    assert disk.execute("SELECT count(*) FROM artifact").fetchone()[0] == 2
    assert disk.execute("SELECT count(*) FROM reconstruction_recipe").fetchone()[0] == 2
    disk.close()


def _crash_at_registration_commit(path, root, after):
    class CrashConnection(sqlite3.Connection):
        armed = False

        def execute(self, sql, *args):
            if self.armed and sql == "COMMIT":
                if after:
                    super().execute(sql)
                os._exit(73)
            return super().execute(sql, *args)

    db = sqlite3.connect(path, factory=CrashConnection)
    db.execute("PRAGMA foreign_keys=ON")
    lease = prepare_reconstruction(db, "p", "r", "worker", asset_root=root)
    verified = stage_reconstruction(db, lease, asset_root=root)
    published = publish_reconstruction(db, lease, verified, asset_root=root)
    db.armed = True
    register_reconstruction(db, lease, published, asset_root=root)


@pytest.mark.parametrize("after", [False, True])
def test_registration_process_crash_commit_boundary(tmp_path, after):
    from multiprocessing import get_context

    project = tmp_path / "crash.aeyes"
    source, _ = _export_recipe()
    disk = connect_database(project)
    source.backup(disk)
    disk.close()
    source.close()
    process = get_context("spawn").Process(
        target=_crash_at_registration_commit, args=(project, tmp_path, after),
    )
    process.start()
    process.join(timeout=30)
    assert process.exitcode == 73
    db = connect_database(project)
    state = _phase(db)
    assert state["phase"] == ("registered" if after else "published")
    status = db.execute("SELECT status FROM project_operation").fetchone()[0]
    assert status == ("completed" if after else "running")
    assert db.execute("SELECT count(*) FROM artifact").fetchone()[0] == 1 + int(after)
    assert db.execute("SELECT count(*) FROM reconstruction_recipe").fetchone()[0] == 1 + int(after)
    assert (tmp_path / state["staging_path"]).is_file()
    assert (tmp_path / state["relative_path"]).is_file()
    assert db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    db.close()


def test_registration_requires_latest_heartbeat(tmp_path):
    from aeyes.project import heartbeat_operation

    db, lease, published, _, _ = _published_export(tmp_path)
    current = heartbeat_operation(db, lease.operation_id, lease.worker_id, lease_seconds=120)
    with pytest.raises(OperationConflictError, match="current lease"):
        register_reconstruction(db, lease, published, asset_root=tmp_path)
    assert _phase(db) == published
    register_reconstruction(db, current, published, asset_root=tmp_path)
    db.close()


def test_registration_tamper_during_finish_rolls_back(tmp_path, monkeypatch):
    from aeyes.project import reconstruction_registration as registration

    db, lease, published, _, path = _published_export(tmp_path)
    before = _registration_rows(db)
    finish = registration.finish_operation

    def tamper(*args, **kwargs):
        finish(*args, **kwargs)
        path.write_bytes(b"!" * published["byte_length"])

    monkeypatch.setattr(registration, "finish_operation", tamper)
    with pytest.raises((PermissionError, ValueError)):
        register_reconstruction(db, lease, published, asset_root=tmp_path)
    assert _registration_rows(db) == before
    db.close()


@pytest.mark.parametrize("case", ["stream", "builder", "result"])
def test_registration_rechecks_pass2_records_beneath_pin(tmp_path, case):
    db, lease, published, _, _ = _published_export(tmp_path)
    # Simulate damaged provenance in the isolated fixture without changing the run pin.
    if case == "stream":
        db.execute("INSERT INTO project(project_id,format_version,name) VALUES ('q',1,'Other')")
        db.execute(
            """INSERT INTO source_media_revision(
                   source_revision_id,project_id,revision_number,original_path,file_size,verification_status
               ) VALUES ('other','q',1,'other.mkv',2,'verified')"""
        )
        db.execute("DROP TRIGGER video_stream_immutable_update_guard")
        db.execute("UPDATE video_stream SET source_revision_id='other'")
    elif case == "builder":
        db.execute("DROP TRIGGER finalized_block_builder_immutable_update")
        db.execute("UPDATE block_builder_revision SET semantic_hash='different'")
    else:
        db.execute("DROP TRIGGER pass2_boundary_result_immutable_update_guard")
        db.execute("UPDATE pass2_boundary_result SET method='block_builder_fallback'")
    db.commit()
    before = _registration_rows(db)
    with pytest.raises(ValueError):
        register_reconstruction(db, lease, published, asset_root=tmp_path)
    assert _registration_rows(db) == before
    db.close()


def test_restart_evidence_distinguishes_identical_copies_and_replaced_parents(tmp_path):
    import subprocess
    import sys

    parent = tmp_path / "attempt"
    parent.mkdir()
    file = parent / "payload.tmp"
    file.write_bytes(b"same bytes")

    def observe():
        script = """
import json, os, sys
path = sys.argv[1]
d = os.stat(os.path.dirname(path))
with open(path, 'rb') as handle:
    s = os.fstat(handle.fileno())
    print(json.dumps([d.st_dev, d.st_ino, s.st_dev, s.st_ino, s.st_ctime_ns, s.st_nlink]))
"""
        return json.loads(subprocess.check_output([sys.executable, "-c", script, str(file)]))

    original = observe()
    assert original == observe()
    file.rename(parent / "original")
    file.write_bytes(b"same bytes")
    copy = observe()
    assert original[2:5] != copy[2:5]
    parent.rename(tmp_path / "old")
    parent.mkdir()
    (tmp_path / "old" / file.name).rename(file)
    assert observe()[:2] != copy[:2]
    os.link(file, parent / "alias")
    assert observe()[-1] == 2


def _crash_at_reconstruction_phase(project, root, phase):
    class CrashConnection(sqlite3.Connection):
        def execute(self, sql, *args):
            if sql != "COMMIT":
                return super().execute(sql, *args)
            checkpoint = _phase(self)
            if phase == "installed" and checkpoint["phase"] == "published":
                # The install succeeded. The published checkpoint is uncommitted.
                os._exit(71)
            result = super().execute(sql)
            if checkpoint["phase"] == phase:
                os._exit(72)
            return result

    db = sqlite3.connect(project, factory=CrashConnection)
    db.execute("PRAGMA foreign_keys=ON")
    lease = prepare_reconstruction(
        db, "p", "r", "crashing", asset_root=root, lease_seconds=3, recoverable=True,
    )
    verified = stage_reconstruction(db, lease, asset_root=root)
    published = publish_reconstruction(db, lease, verified, asset_root=root)
    register_reconstruction(db, lease, published, asset_root=root)


def _new_disk_project(root):
    project = root / "restart.aeyes"
    source, _ = _export_recipe()
    disk = connect_database(project)
    source.backup(disk)
    disk.close()
    source.close()
    return project


@pytest.mark.parametrize("phase", [
    "prepared", "staged", "verified", "installed", "published", "registered",
])
def test_explicit_recovery_after_real_process_exit(tmp_path, phase):
    import time
    from multiprocessing import get_context

    project = _new_disk_project(tmp_path)
    child = get_context("spawn").Process(
        target=_crash_at_reconstruction_phase, args=(project, tmp_path, phase),
    )
    child.start()
    child.join(timeout=30)
    assert child.exitcode == (71 if phase == "installed" else 72)
    db = connect_database(project)
    state = _phase(db)
    assert state["phase"] == ("verified" if phase == "installed" else phase)
    operation, expires = db.execute(
        "SELECT operation_id,lease_expires_at FROM project_operation"
    ).fetchone()
    before = _registration_rows(db)
    plan_reconstruction(db, "p", handlers=TRUSTED_HANDLER_SPECS, asset_root=tmp_path)
    assert _registration_rows(db) == before
    if expires:
        delay = (datetime.fromisoformat(expires) - datetime.now(UTC)).total_seconds()
        time.sleep(max(0, delay) + 0.02)

    destination = tmp_path / state["relative_path"]
    if phase == "installed":
        data = destination.read_bytes()
        assert hashlib.sha256(data).hexdigest() == state["sha256"]
        with pytest.raises(FileExistsError):
            recover_reconstruction(db, "p", operation, "new", asset_root=tmp_path)
        assert _registration_rows(db) == before and destination.read_bytes() == data
        db.close()
        return

    result = recover_reconstruction(db, "p", operation, "new", asset_root=tmp_path)
    if phase in {"prepared", "staged", "verified"}:
        assert result.lease.attempt_number == 2
        assert not destination.exists()
        if phase == "prepared":
            assert result.action == "resume_staging"
            verified = stage_reconstruction(db, result.lease, asset_root=tmp_path)
            assert verified["staging_path"] == f".staging/{operation}/2/payload.tmp"
        else:
            assert result.action == "resume_publication"
            verified = result.checkpoint
            assert verified["staging_path"] == state["staging_path"]
        published = publish_reconstruction(db, result.lease, verified, asset_root=tmp_path)
        register_reconstruction(db, result.lease, published, asset_root=tmp_path)
    elif phase == "published":
        assert result.action == "registered"
    else:
        assert result.action == "already_registered" and _registration_rows(db) == before
    saved = _phase(db)
    assert saved["output_artifact_id"] == state["output_artifact_id"]
    assert saved["phase"] == "registered"
    assert (tmp_path / saved["staging_path"]).is_file()
    assert destination.is_file()
    assert db.execute("SELECT count(*) FROM artifact").fetchone()[0] == 2
    assert db.execute("SELECT count(*) FROM reconstruction_recipe").fetchone()[0] == 2
    assert db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    db.close()


def _interrupt_at(root, phase="published", *, recoverable=True):
    db, _ = _export_recipe()
    lease = prepare_reconstruction(db, "p", "r", "old", asset_root=root, recoverable=recoverable)
    if phase != "prepared":
        verified = stage_reconstruction(db, lease, asset_root=root)
        if phase == "published":
            publish_reconstruction(db, lease, verified, asset_root=root)
    finish_operation(db, lease.operation_id, "old", "interrupted")
    return db, lease.operation_id, _phase(db)


@pytest.mark.parametrize("phase", ["prepared", "verified", "published"])
def test_no_recovery_authority_from_incomplete_v1(tmp_path, phase):
    db, operation, _ = _interrupt_at(tmp_path, phase, recoverable=False)
    before = _registration_rows(db)
    with pytest.raises(OperationConflictError, match="lacks durable"):
        recover_reconstruction(db, "p", operation, "new", asset_root=tmp_path)
    assert _registration_rows(db) == before
    db.close()


@pytest.mark.parametrize("phase", ["verified", "published"])
@pytest.mark.parametrize("case", ["copy", "directory", "alias", "link", "bytes", "missing"])
def test_recovery_rejects_filesystem_substitution(tmp_path, phase, case):
    db, operation, state = _interrupt_at(tmp_path, phase)
    path = tmp_path / state["relative_path" if phase == "published" else "staging_path"]
    data = path.read_bytes()
    if case == "alias":
        os.link(path, tmp_path / "alias")
    elif case == "bytes":
        path.write_bytes(b"x" + data[1:])
    elif case in {"copy", "missing"}:
        path.rename(path.with_suffix(".original"))
        if case == "copy":
            path.write_bytes(data)
    else:
        original = path.parent.with_name("moved")
        path.parent.rename(original)
        if case == "directory":
            path.parent.mkdir(mode=0o700)
            (original / path.name).rename(path)
        elif os.name == "nt":
            import _winapi

            _winapi.CreateJunction(str(original), str(path.parent))
        else:
            path.parent.symlink_to(original, target_is_directory=True)
    before = _registration_rows(db)
    with pytest.raises((OSError, ValueError)):
        recover_reconstruction(db, "p", operation, "new", asset_root=tmp_path)
    assert _registration_rows(db) == before
    assert path.exists() == (case != "missing")
    db.close()


@pytest.mark.parametrize("case", [
    "recipe", "attempt", "duplicate", "extra", "pin", "stage_pin", "source", "conflict",
    "destination", "phase",
])
def test_recovery_preserves_diagnostics_on_conflicting_evidence(tmp_path, case):
    db, operation, state = _interrupt_at(tmp_path)
    if case == "source":
        db.execute("UPDATE source_media_revision SET verification_status='mismatch'")
    elif case == "conflict":
        db.execute(
            """INSERT INTO artifact(artifact_id,project_id,role,relative_path)
               VALUES ('conflict','p','cache',?)""", (state["relative_path"],),
        )
    elif case == "recipe":
        db.execute("DROP TRIGGER pass2_run_identity_guard")
        db.execute("DROP TRIGGER pass2_run_terminal_update_guard")
        db.execute("UPDATE pass2_run SET result_hash='different'")
    else:
        if case == "attempt":
            state["attempt_number"] = 2
        elif case == "extra":
            state["unexpected"] = True
        elif case == "stage_pin":
            state["stage_pin"] = "a" * 64
        elif case == "pin":
            state["publication_pin"] = "a" * 64
        elif case == "destination":
            state["relative_path"] = "different.json"
        elif case == "phase":
            state["phase"] = "verified"
        encoded = json.dumps(state)
        if case == "duplicate":
            encoded = encoded[:-1] + ',"phase":"published"}'
        db.execute("UPDATE project_operation SET state_json=?", (encoded,))
    db.commit()
    before = _registration_rows(db)
    with pytest.raises((OperationConflictError, ValueError)):
        recover_reconstruction(db, "p", operation, "new", asset_root=tmp_path)
    assert not db.in_transaction and _registration_rows(db) == before
    db.close()


def test_recovery_refuses_live_lease_and_occupied_prepared_directory(tmp_path):
    db, _ = _export_recipe()
    lease = prepare_reconstruction(db, "p", "r", "old", asset_root=tmp_path, recoverable=True)
    before = _registration_rows(db)
    with pytest.raises(OperationConflictError, match="active"):
        recover_reconstruction(db, "p", lease.operation_id, "new", asset_root=tmp_path)
    assert _registration_rows(db) == before
    finish_operation(db, lease.operation_id, "old", "interrupted")
    (tmp_path / ".staging").mkdir(mode=0o700)
    directory = tmp_path / ".staging" / lease.operation_id
    directory.mkdir(mode=0o700)
    before = _registration_rows(db)
    with pytest.raises((FileExistsError, PermissionError)):
        recover_reconstruction(db, "p", lease.operation_id, "new", asset_root=tmp_path)
    assert directory.is_dir() and _registration_rows(db) == before
    db.close()


def test_recovery_registration_failure_restores_interruption_and_files(tmp_path):
    db, operation, state = _interrupt_at(tmp_path)
    db.execute("""CREATE TEMP TRIGGER fail AFTER INSERT ON reconstruction_recipe
                  BEGIN SELECT RAISE(ABORT, 'registration failure'); END""")
    before = _registration_rows(db)
    with pytest.raises(sqlite3.IntegrityError, match="registration failure"):
        recover_reconstruction(db, "p", operation, "new", asset_root=tmp_path)
    assert _registration_rows(db) == before
    assert (tmp_path / state["staging_path"]).exists()
    assert (tmp_path / state["relative_path"]).exists()
    db.close()


@pytest.mark.parametrize("phase", ["verified", "published"])
def test_recovery_claim_is_serialized(tmp_path, phase):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    db, operation, state = _interrupt_at(tmp_path, phase)
    path = tmp_path / "race.aeyes"
    disk = connect_database(path)
    db.backup(disk)
    db.close()
    barrier = Barrier(2)

    def compete(worker):
        connection = connect_database(path)
        try:
            barrier.wait(timeout=10)
            return recover_reconstruction(
                connection, "p", operation, worker, asset_root=tmp_path
            ).action
        except OperationConflictError:
            return "busy"
        finally:
            connection.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        actions = sorted(pool.map(compete, ("first", "second")))
    if phase == "verified":
        assert actions == ["busy", "resume_publication"]
        assert not (tmp_path / state["relative_path"]).exists()
    else:
        assert actions == ["already_registered", "registered"]
        assert disk.execute("SELECT count(*) FROM artifact").fetchone()[0] == 2
    assert _phase(disk)["attempt_number"] == 2
    disk.close()


def test_reconciliation_of_completed_v1_ignores_cache_loss(tmp_path):
    db, lease, published, _, path = _published_export(tmp_path)
    register_reconstruction(db, lease, published, asset_root=tmp_path)
    path.rename(path.with_suffix(".moved"))
    before = _registration_rows(db)
    result = recover_reconstruction(db, "p", lease.operation_id, "new", asset_root=tmp_path)
    assert result.action == "already_registered" and result.lease is None
    assert _registration_rows(db) == before and not path.exists()
    db.close()


def test_repeat_recovery_preserves_stage_namespace_and_fences_previous_attempt(tmp_path):
    db, operation, initial = _interrupt_at(tmp_path, "verified")
    first = recover_reconstruction(db, "p", operation, "same-worker", asset_root=tmp_path)
    with pytest.raises(OperationConflictError):
        finish_operation(db, operation, "same-worker", "failed")
    finish_operation(db, operation, "same-worker", "interrupted", attempt_number=first.lease.attempt_number)
    second = recover_reconstruction(db, "p", operation, "same-worker", asset_root=tmp_path)
    assert second.lease.attempt_number == 3
    assert second.checkpoint["staging_path"] == initial["staging_path"]
    with pytest.raises(OperationConflictError):
        publish_reconstruction(db, first.lease, first.checkpoint, asset_root=tmp_path)
    result = publish_reconstruction(db, second.lease, second.checkpoint, asset_root=tmp_path)
    register_reconstruction(db, second.lease, result, asset_root=tmp_path)
    db.close()


def test_recovery_rejects_changed_plan_and_competing_file_during_claim(tmp_path, monkeypatch):
    from aeyes.project import reconstruction_recovery as recovery

    db, operation, initial = _interrupt_at(tmp_path, "verified")
    before = _registration_rows(db)
    original = tmp_path / "cuts.json"
    original.write_bytes(b"restored")
    with pytest.raises(OperationConflictError, match="no longer ready"):
        recover_reconstruction(db, "p", operation, "new", asset_root=tmp_path)
    original.rename(tmp_path / "moved")
    destination = tmp_path / initial["relative_path"]
    claim = recovery.claim_operation

    def collide(*args, **kwargs):
        lease = claim(*args, **kwargs)
        destination.parent.mkdir(parents=True)
        destination.write_bytes(b"competing writer")
        return lease

    monkeypatch.setattr(recovery, "claim_operation", collide)
    with pytest.raises((FileExistsError, PermissionError)):
        recover_reconstruction(db, "p", operation, "new", asset_root=tmp_path)
    assert _registration_rows(db) == before
    assert destination.read_bytes() == b"competing writer"
    db.close()


def _cleanup_fixture(root, *, recoverable=True, disk=False):
    db = connect_database(_new_disk_project(root)) if disk else _export_recipe()[0]
    lease = prepare_reconstruction(db, "p", "r", "worker", asset_root=root, recoverable=recoverable)
    verified = stage_reconstruction(db, lease, asset_root=root)
    published = publish_reconstruction(db, lease, verified, asset_root=root)
    state = register_reconstruction(db, lease, published, asset_root=root)
    return db, lease.operation_id, root / state["staging_path"], root / state["relative_path"]


def test_cleanup_assessment_and_explicit_handle_deletion(tmp_path):
    db, operation, stage, target = _cleanup_fixture(tmp_path)
    state = _phase(db)
    db.execute("PRAGMA query_only=ON")
    before = _registration_rows(db)
    data = target.read_bytes()
    original = {p: p.lstat() for p in tmp_path.rglob("*")}
    report = assess_reconstruction_cleanup(db, "p", operation, asset_root=tmp_path)
    # Reading a file or listing a directory may advance its access time.
    assert original.keys() == set(tmp_path.rglob("*"))
    for path, info in original.items():
        current = path.lstat()
        assert os.path.samestat(info, current)
        assert (info.st_size, info.st_mtime_ns) == (current.st_size, current.st_mtime_ns)
    assert stage.read_bytes() == data
    assert report.evidence.stage_pin == state["stage_pin"]
    assert report.evidence.publication_pin == state["publication_pin"]
    assert report.evidence.sha256 == hashlib.sha256(data).hexdigest()
    assert report.evidence.artifact_id == state["output_artifact_id"]
    assert report.evidence.staging_path == state["staging_path"]
    assert report.evidence.published_path == state["relative_path"]
    assert not report.removed_files
    db.execute("PRAGMA query_only=OFF")
    result = cleanup_reconstruction(db, "p", operation, asset_root=tmp_path)
    again = cleanup_reconstruction(db, "p", operation, asset_root=tmp_path)
    if os.name == "nt":
        assert report.eligible_files == (state["staging_path"],), report
        assert result.removed_files == report.eligible_files, result
        assert again.status == "absent"
        assert not stage.exists()
    else:
        assert result == again == report
        assert not report.eligible_files and "handle-only" in report.blocked[0].reason
        assert stage.read_bytes() == data
    assert stage.parent.is_dir() and not again.removed_files
    assert target.read_bytes() == data and os.path.samestat(original[target], target.stat())
    assert _registration_rows(db) == before and not db.in_transaction
    db.close()


@pytest.mark.parametrize("phase", ["prepared", "verified", "published", "v1"])
def test_cleanup_requires_completed_v2(tmp_path, phase):
    if phase == "v1":
        db, operation, stage, _ = _cleanup_fixture(tmp_path, recoverable=False)
    else:
        db, operation, state = _interrupt_at(tmp_path, phase)
        stage = tmp_path / state["staging_path"]
    before = _registration_rows(db)
    paths = set(tmp_path.rglob("*"))
    result = cleanup_reconstruction(db, "p", operation, asset_root=tmp_path)
    assert result.status == "blocked" and result.evidence is None
    assert result.blocked[0].path == stage.relative_to(tmp_path).as_posix()
    assert _registration_rows(db) == before and paths == set(tmp_path.rglob("*"))
    db.close()


@pytest.mark.parametrize("case", [
    "missing", "bytes", "directory", "junction", "hard_link", "identical_copy",
])
@pytest.mark.parametrize("published", [True, False])
def test_cleanup_requires_original_objects(tmp_path, case, published):
    db, operation, stage, target = _cleanup_fixture(tmp_path)
    path = target if published else stage
    data = path.read_bytes()
    moved = tmp_path / "preserved"
    if case == "hard_link":
        os.link(path, moved)
    elif case == "bytes":
        path.write_bytes(b"X" + data[1:])
    elif case in ("missing", "identical_copy"):
        path.rename(moved)
        if case == "identical_copy":
            path.write_bytes(data)
    else:
        path.parent.rename(moved)
        if case == "directory":
            path.parent.mkdir(mode=0o700)
            (moved / path.name).rename(path)
        elif os.name == "nt":
            import _winapi

            _winapi.CreateJunction(str(moved), str(path.parent))
        else:
            path.parent.symlink_to(moved, target_is_directory=True)
    before = set(tmp_path.rglob("*"))
    result = cleanup_reconstruction(db, "p", operation, asset_root=tmp_path)
    assert result.status == ("absent" if case == "missing" and not published else "blocked")
    assert result.blocked and not result.evidence and not result.removed_files
    assert set(tmp_path.rglob("*")) == before
    assert stage.exists() or (case == "missing" and not published)
    db.close()


@pytest.mark.parametrize("case", ["sibling", "publish.tmp", "foreign", "both"])
def test_cleanup_lists_unknown_entries_without_removing_them(tmp_path, case):
    db, operation, stage, target = _cleanup_fixture(tmp_path)
    paths = []
    if case in ("sibling", "both"):
        paths.append(stage.parent.parent / "2")
        paths[-1].mkdir()
        (paths[-1] / "payload.tmp").write_bytes(b"preserve")
    if case != "sibling":
        paths.append(stage.parent / case)
        paths[-1].write_bytes(b"unknown")
    report = assess_reconstruction_cleanup(db, "p", operation, asset_root=tmp_path)
    assert {x.path for x in report.blocked} == {p.relative_to(tmp_path).as_posix() for p in paths}
    assert report == cleanup_reconstruction(db, "p", operation, asset_root=tmp_path)
    assert all(p.exists() for p in paths) and stage.read_bytes() == target.read_bytes()
    db.close()


@pytest.mark.parametrize("case", [
    "available", "completion", "lease", "recipe", "checkpoint", "source", "artifact", "foreign",
])
def test_cleanup_conflicting_registry_and_provenance(tmp_path, case):
    db, operation, stage, target = _cleanup_fixture(tmp_path)
    # Simulate a damaged database in this private fixture only.
    db.setconfig(sqlite3.SQLITE_DBCONFIG_ENABLE_TRIGGER, False)
    if case == "available":
        db.execute("UPDATE artifact SET availability_status='missing' WHERE artifact_id!='out'")
    elif case == "completion":
        db.execute("UPDATE project_operation SET completed_at=NULL")
    elif case == "lease":
        db.execute("UPDATE project_operation SET lease_owner='another'")
    elif case == "recipe":
        db.execute("UPDATE reconstruction_recipe SET configuration_json='{}' WHERE recipe_id!='r'")
    elif case == "checkpoint":
        state = dict(_phase(db), stage_pin="e" * 64)
        db.execute("UPDATE project_operation SET state_json=?", (json.dumps(state),))
    elif case == "source":
        db.execute("INSERT INTO source_media_location(location_id,source_revision_id,path) "
                   "VALUES ('loc','s',?)", (str(stage),))
    elif case == "artifact":
        db.execute("INSERT INTO artifact(artifact_id,project_id,role,relative_path) "
                   "VALUES ('history','p','analysis',?)", (_phase(db)["staging_path"],))
    db.commit()
    db.setconfig(sqlite3.SQLITE_DBCONFIG_ENABLE_TRIGGER, True)
    before = _registration_rows(db)
    result = cleanup_reconstruction(
        db, "other" if case == "foreign" else "p", operation, asset_root=tmp_path,
    )
    assert result.status == "blocked" and result.blocked and result.evidence is None
    assert stage.read_bytes() == target.read_bytes() and _registration_rows(db) == before
    db.close()


def test_cleanup_rejects_uncommitted_or_dirty_reads(tmp_path):
    db, operation, stage, target = _cleanup_fixture(tmp_path)
    db.execute("BEGIN")
    with pytest.raises(ValueError, match="idle"):
        cleanup_reconstruction(db, "p", operation, asset_root=tmp_path)
    assert db.in_transaction
    db.rollback()
    db.execute("PRAGMA read_uncommitted=ON")
    with pytest.raises(ValueError, match="committed"):
        cleanup_reconstruction(db, "p", operation, asset_root=tmp_path)
    assert stage.read_bytes() == target.read_bytes()
    db.close()


def test_cleanup_checks_original_attempt_after_recovery(tmp_path):
    db, operation, state = _interrupt_at(tmp_path, "published")
    recover_reconstruction(db, "p", operation, "new", asset_root=tmp_path)
    result = cleanup_reconstruction(db, "p", operation, asset_root=tmp_path)
    assert result.evidence.staging_attempt == 1 and result.evidence.completed_attempt == 2
    assert result.staging_path == state["staging_path"]
    assert result.status == ("removed" if os.name == "nt" else "blocked")
    db.close()


def test_competing_cleanup_requests(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    db, operation, stage, target = _cleanup_fixture(tmp_path, disk=True)
    before = _registration_rows(db)
    barrier = Barrier(2)

    def request(_):
        connection = connect_database(tmp_path / "restart.aeyes")
        try:
            barrier.wait(timeout=10)
            return cleanup_reconstruction(connection, "p", operation, asset_root=tmp_path)
        finally:
            connection.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        reports = list(pool.map(request, range(2)))
    assert sum(len(r.removed_files) for r in reports) == int(os.name == "nt"), reports
    assert stage.exists() == (os.name != "nt")
    assert target.is_file() and _registration_rows(db) == before
    db.close()


@pytest.mark.skipif(os.name != "nt", reason="NTFS disposition and stream checks")
@pytest.mark.parametrize("case", ["stream", "changed", "pinned", "unavailable", "registry", "destination", "other"])
def test_cleanup_revalidates_before_ntfs_disposition(tmp_path, case, monkeypatch):
    from aeyes.project import reconstruction_cleanup as cleanup
    from aeyes.project import windows_staging as native

    db, operation, stage, target = _cleanup_fixture(tmp_path)
    moved = tmp_path / "keep"
    assess = cleanup.assess_reconstruction_cleanup
    delete = native.delete_payload

    def intervene(*args, **kwargs):
        report = assess(*args, **kwargs)
        assert report.eligible_files
        if case == "changed":
            stage.rename(moved)
            stage.write_bytes(target.read_bytes())
        if case == "registry":
            db.execute("UPDATE artifact SET availability_status='corrupt' WHERE artifact_id!='out'")
            db.commit()
        if case == "destination":
            target.rename(moved)
            target.write_bytes(stage.read_bytes())
        if case == "other":
            (stage.parent / "unknown").write_bytes(b"do not remove")
        if case == "stream":
            with open(str(stage) + ":evidence", "wb") as stream:
                stream.write(b"preserve")
        return report

    def at_disposition(payload):
        if case != "pinned":
            assert case == "unavailable"
            raise OSError("unsupported disposition")
        for path in (stage, target, stage.parent, stage.parent.parent, target.parent):
            with pytest.raises(OSError):
                path.rename(moved)
        delete(payload)

    monkeypatch.setattr(cleanup, "assess_reconstruction_cleanup", intervene)
    monkeypatch.setattr(native, "delete_payload", at_disposition)
    result = cleanup_reconstruction(db, "p", operation, asset_root=tmp_path)
    assert result.status == ("removed" if case == "pinned" else "blocked"), result
    assert target.is_file() and stage.exists() == (case != "pinned")
    db.close()


def _crash_cleanup(root, operation, after):
    from aeyes.project import windows_staging as native

    delete = native.delete_payload

    def interrupt(payload):
        if after:
            delete(payload)
        os._exit(74)

    native.delete_payload = interrupt
    db = connect_database(root / "restart.aeyes")
    cleanup_reconstruction(db, "p", operation, asset_root=root)


@pytest.mark.skipif(os.name != "nt", reason="actual NTFS handle deletion")
@pytest.mark.parametrize("after", [False, True])
def test_cleanup_process_restart(tmp_path, after):
    from multiprocessing import get_context

    db, operation, stage, target = _cleanup_fixture(tmp_path, disk=True)
    before = _registration_rows(db)
    db.close()
    child = get_context("spawn").Process(target=_crash_cleanup, args=(tmp_path, operation, after))
    child.start()
    child.join(timeout=30)
    assert child.exitcode == 74
    assert stage.exists() != after
    db = connect_database(tmp_path / "restart.aeyes")
    result = cleanup_reconstruction(db, "p", operation, asset_root=tmp_path)
    assert result.status == ("absent" if after else "removed"), result
    assert not stage.exists() and target.is_file() and _registration_rows(db) == before
    db.close()


@pytest.mark.parametrize("published", [True, False])
def test_cleanup_rejects_file_symlinks(tmp_path, published):
    db, operation, stage, target = _cleanup_fixture(tmp_path)
    path = target if published else stage
    original = tmp_path / "original"
    path.rename(original)
    try:
        path.symlink_to(original)
    except OSError as error:
        db.close()
        if getattr(error, "winerror", None) == 1314:
            pytest.skip("Windows runner lacks symlink privilege. Junction tests run separately.")
        raise
    result = cleanup_reconstruction(db, "p", operation, asset_root=tmp_path)
    assert result.status == "blocked" and result.evidence is None
    assert path.is_symlink() and stage.read_bytes() == original.read_bytes()
    db.close()


def test_cleanup_scoped_to_one_operation_and_root(tmp_path):
    db, operation, stage, target = _cleanup_fixture(tmp_path)
    other = prepare_reconstruction(db, "p", "r", "other", asset_root=tmp_path, recoverable=True)
    verified = stage_reconstruction(db, other, asset_root=tmp_path)
    sibling = tmp_path / verified["staging_path"]
    data = sibling.read_bytes()
    wrong = tmp_path / "wrong"
    wrong.mkdir()
    result = cleanup_reconstruction(db, "p", operation, asset_root=wrong)
    assert result.status == "blocked" and stage.exists() and not list(wrong.iterdir())
    assert cleanup_reconstruction(db, "p", other.operation_id, asset_root=tmp_path).status == "blocked"
    result = cleanup_reconstruction(db, "p", operation, asset_root=tmp_path)
    assert result.status == ("removed" if os.name == "nt" else "blocked"), result
    assert sibling.read_bytes() == target.read_bytes() == data
    db.close()


@pytest.mark.skipif(os.name != "nt", reason="Win32 path normalization")
def test_cleanup_blocks_alias_of_historical_locator(tmp_path):
    db, operation, stage, target = _cleanup_fixture(tmp_path)
    db.execute(
        "INSERT INTO source_media_location(location_id,source_revision_id,path) VALUES ('old','s',?)",
        ("\\\\?\\" + str(stage) + "::$DATA",),
    )
    db.commit()
    result = cleanup_reconstruction(db, "p", operation, asset_root=tmp_path)
    assert result.status == "blocked" and "reserved" in result.blocked[0].reason
    assert stage.read_bytes() == target.read_bytes()
    db.close()

def test_history_survives_replace_and_reopen(tmp_path):
    path = tmp_path / "project.aeyes"
    db = connect_database(path)
    initialize_database(db)
    _insert_dsa_model_run_fixture(db)
    db.executescript("""
        INSERT INTO review_scope(review_scope_id,scope_type,target_revision_id,definition_hash)
        VALUES ('scope','dsa_target','target-r1','d');
        INSERT INTO human_assessment(human_assessment_id,frame_id,review_scope_id,decision)
        VALUES ('old','f','scope','FLAG');
    """)
    db.close()
    db = connect_database(path)
    try:
        assert db.execute("PRAGMA recursive_triggers").fetchone()[0] == 1
        sql = """INSERT OR REPLACE INTO human_assessment
            (human_assessment_id,frame_id,review_scope_id,decision,supersedes_assessment_id)
            VALUES (?,'f','scope','CLEAR',?)"""
        for key in ("old", "new"):
            with pytest.raises(sqlite3.IntegrityError):
                db.execute(sql, (key, None))
        db.execute(sql, ("new", "old"))
        with pytest.raises(sqlite3.IntegrityError):
            db.execute(sql, ("third", "old"))
        assert [r[0] for r in db.execute("SELECT decision FROM human_assessment ORDER BY rowid")] == [
            "FLAG", "CLEAR"
        ]
    finally:
        db.close()


def test_closed_members_and_exact_acquisition():
    db = sqlite3.connect(":memory:")
    initialize_database(db)
    _insert_dsa_model_run_fixture(db)
    db.executescript("""
        INSERT INTO project(project_id,format_version,name) VALUES('q',1,'Other');
        INSERT INTO artifact(artifact_id,project_id,relative_path,role) VALUES('foreign','q','q.png','x');
        INSERT INTO canonical_frame VALUES('extra','p','s','v',5);
        INSERT INTO frame_set(frame_set_id,project_id,source_revision_id,purpose) VALUES('d','p','s','other');
        INSERT INTO frame_set_member VALUES ('d',1,'extra');
        INSERT INTO frame_acquisition(acquisition_id,frame_id,source_revision_id,status)
        VALUES('test','extra','s','pending');
    """)
    db.execute("BEGIN")
    for sql in (
        "UPDATE frame_set_member SET frame_set_id='fs' WHERE frame_set_id='d'",
        "UPDATE dsa_target SET project_id='q'",
        "UPDATE frame_acquisition SET actual_pts=0,status='acquired' WHERE acquisition_id='test'",
        "UPDATE frame_acquisition SET artifact_id='foreign' WHERE acquisition_id='test'",
    ):
        with pytest.raises(sqlite3.IntegrityError):
            db.execute(sql)
    assert db.in_transaction
    db.rollback()


def test_all_keep_cannot_authorize_cut():
    db = sqlite3.connect(":memory:")
    initialize_database(db)
    _insert_pass2_fixture(db, middle="KEEP")
    with pytest.raises(sqlite3.IntegrityError):
        db.execute("""INSERT INTO pass2_boundary_task(
            boundary_task_id,pass2_run_id,boundary_type,keep_frame_id,cut_frame_id,ordinal
        ) VALUES ('bad','p2','start','before','f',0)""")


def test_range_membership_locked_and_recomputed_for_legacy_rows():
    from aeyes.project import database_input_hash

    db, pin = _completed_export_run()
    ancestors = (("range_selection_revision", "rr"), ("handoff", "h"),
                 ("block_builder_revision", "bb"), ("pass2_run", "p2"))
    for kind, key in ancestors:
        assert database_input_hash(db, "p", kind, key)
    sql = """INSERT INTO range_selection_entry
        SELECT 'extra',range_revision_id,1,stream_id,start_frame_id,end_frame_id,leading_padding,trailing_padding
        FROM range_selection_entry WHERE range_entry_id='re'"""
    with pytest.raises(sqlite3.IntegrityError):
        db.execute(sql)
    db.execute("DROP TRIGGER range_entry_provenance")
    db.execute(sql)
    with pytest.raises(ValueError, match="range"):
        build_pass2_cut_interval_export(db, "p2", pin)
    for kind, key in ancestors:
        with pytest.raises(ValueError, match="range"):
            database_input_hash(db, "p", kind, key)
    assert "PASS2_EDITORIAL_CONFLICT" in {f.code for f in verify_database(db).findings}


def test_pass1_clear_requires_exact_response_and_closes_findings():
    db = sqlite3.connect(":memory:")
    initialize_database(db)
    _insert_minimal_source(db)
    h = frame_set_hash("p", "s", "pass1_window_input", [{"ordinal": 0, "stream_id": "v", "pts": 0}])
    db.executescript(f"""
insert into canonical_frame values ('f','p','s','v',0);
insert into frame_acquisition(acquisition_id,frame_id,source_revision_id,status,actual_pts) values('a','f','s','acquired',0);
insert into frame_set(frame_set_id,project_id,source_revision_id,purpose) values('fs','p','s','pass1_window_input');
insert into frame_set_member values('fs',0,'f');
update frame_set set status='sealed',member_count=1,semantic_hash='{h}';
insert into taxonomy(taxonomy_id,name) values ('tx','example');
insert into taxonomy_revision values('tr','tx',1,'{{}}');
insert into taxonomy_category values ('cat','tr','violence');
insert into pass1_scan_profile values('profile','p','demo');
insert into pass1_scan_profile_revision values('pr','profile',1,'tr','{{}}');
insert into pass1_scan(pass1_scan_id,project_id,source_revision_id,profile_revision_id,input_frame_set_id) values ('scan','p','s','pr','fs');
insert into model_run(model_run_id,project_id,source_revision_id,workflow_type,input_frame_set_id,pass1_scan_id,profile_revision_id,model_name) values('run','p','s','pass1','fs','scan','pr','demo');
update model_run set status='running';
insert into model_invocation(invocation_id,model_run_id,attempt_number,status) values('i','run',1,'submitted');
insert into invocation_frame values('i1','i','f','a','assessed');
""")
    sql = "UPDATE model_invocation SET status='completed', response_text=?"
    for invalid in ("not JSON", "{}", '{"frame_assessments":[{"frame_id":"x","category_assessments":[]}]}'):
        with pytest.raises(sqlite3.IntegrityError):
            db.execute(sql, (invalid,))
    db.execute(sql, ('{"frame_assessments":[{"frame_id":"f","category_assessments":[]}]}',))
    db.execute("INSERT INTO run_frame_coverage VALUES('cv','run','f','i1','completed')")
    db.execute("UPDATE model_run SET status='completed',completed_at='2026-12-01T00:00:00Z'")
    assert verify_database(db, profile="deep").ok
    with pytest.raises(sqlite3.IntegrityError):
        db.execute("""INSERT INTO model_assessment(assessment_id,invocation_frame_id,assessment_type,category_id)
                      VALUES ('pos','i1','pass1','cat')""")


def test_result_semantics_are_distinct_from_export_bytes():
    left, pin = _completed_export_run()
    right, other = _completed_export_run("different-id")
    assert pin == other
    first = build_pass2_cut_interval_export(left, "p2", pin)
    second = build_pass2_cut_interval_export(right, "p2", other)
    assert hashlib.sha256(first).digest() != hashlib.sha256(second).digest()


@pytest.mark.parametrize("options", [{"count": 0}, {"role": "other"}, {"media": "text/plain"},
                                     {"extra": ',"parameters":{}'}, {"source": "other"}])
def test_ineligible_builtin_never_prepares_or_verifies(tmp_path, options):
    db, _ = _export_recipe(**options)
    assert not plan_reconstruction(db, "p", handlers=TRUSTED_HANDLER_SPECS, asset_root=tmp_path).ready_count
    report = verify_database(db, asset_root=tmp_path, profile="deep")
    assert not report.ok
    assert "RECONSTRUCTION_RECIPE_INPUTS_AVAILABLE" not in {f.code for f in report.findings}
    with pytest.raises(ValueError):
        prepare_reconstruction(db, "p", "r", "worker", asset_root=tmp_path)
    assert not db.execute("SELECT * FROM project_operation").fetchall()
    assert not list(tmp_path.iterdir())


def test_optional_export_loss_and_conflicting_paths(tmp_path):
    db, _ = _export_recipe()
    report = verify_database(db, asset_root=tmp_path / "absent")
    assert report.ok and any(f.code == "ASSET_ROOT_UNAVAILABLE" for f in report.findings)
    sql = """INSERT INTO artifact(artifact_id,project_id,role,relative_path)
             VALUES('alias','p','cache','CUTS.JSON')"""
    with pytest.raises(sqlite3.IntegrityError, match="locator"):
        db.execute(sql)
    db.execute("DROP TRIGGER artifact_locator_exclusive")
    db.execute(sql)
    assert not verify_database(db, asset_root=tmp_path).ok
    assert not plan_reconstruction(db, "p", handlers=TRUSTED_HANDLER_SPECS, asset_root=tmp_path).ready_count


def test_artifact_observer_rejects_hardlinks_and_redirected_roots(tmp_path):
    db, _ = _export_recipe()
    root = tmp_path / "assets"
    root.mkdir()
    data = tmp_path / "outside"
    data.write_bytes(b"test")
    os.link(data, root / "cuts.json")
    assert not verify_database(db, asset_root=root).ok
    if os.name != "nt":
        redirect = tmp_path / "redirect"
        redirect.symlink_to(root, target_is_directory=True)
        assert not verify_database(db, asset_root=redirect).ok
        assert not plan_reconstruction(db, "p", handlers=TRUSTED_HANDLER_SPECS, asset_root=redirect).ready_count


@pytest.mark.skipif(os.name != "nt", reason="Win32 DACL and junction checks")
def test_unmanaged_windows_parent_and_redirected_reader_are_blocked(tmp_path):
    import _winapi

    db, lease = _prepare_stage(tmp_path)
    parent = tmp_path / ".staging"
    parent.mkdir()
    with pytest.raises(PermissionError):
        stage_reconstruction(db, lease, asset_root=tmp_path)
    assert not list(parent.iterdir())
    alias = tmp_path / "root-alias"
    _winapi.CreateJunction(str(parent), str(alias))
    assert not verify_database(db, asset_root=alias).ok
    assert not plan_reconstruction(db, "p", handlers=TRUSTED_HANDLER_SPECS, asset_root=alias).ready_count
    db.close()


def test_replacement_cannot_reparent_owners_or_inject_foreign_drafts():
    db = sqlite3.connect(":memory:")
    initialize_database(db)
    _insert_dsa_model_run_fixture(db)
    db.execute("INSERT INTO project(project_id,format_version,name) VALUES('q',1,'Other')")
    db.execute("INSERT INTO pass1_scan_profile VALUES ('pr','p','Example')")
    for statement in (
        "INSERT OR REPLACE INTO dsa_target VALUES('target','q','moved')",
        "INSERT OR REPLACE INTO pass1_scan_profile VALUES('pr','q','moved')",
        "INSERT INTO frame_set(frame_set_id,project_id,source_revision_id,purpose) VALUES('x','q','s','other')",
        "INSERT INTO range_selection(range_selection_id,project_id,source_revision_id) VALUES('r','q','s')",
        "INSERT INTO project(project_id,format_version,name,active_source_revision_id) VALUES('k',1,'x','s')",
        "INSERT INTO project(project_id,format_version,name) VALUES(NULL,1,'x')",
    ):
        with pytest.raises(sqlite3.IntegrityError):
            db.execute(statement)
    assert db.execute("SELECT project_id FROM dsa_target").fetchone()[0] == "p"


def test_dsa_terminal_coverage_requires_exact_evidence():
    db = sqlite3.connect(":memory:")
    initialize_database(db)
    _insert_dsa_model_run_fixture(db)
    db.executescript("""
        UPDATE model_run SET status='running';
        INSERT INTO model_invocation(invocation_id,model_run_id,attempt_number,status)
            VALUES('i','run',1,'submitted');
        INSERT INTO invocation_frame VALUES('if','i','f',NULL,'pending');
    """)
    with pytest.raises(sqlite3.IntegrityError):
        db.execute("UPDATE invocation_frame SET processing_status='assessed'")
    db.execute("""INSERT INTO frame_acquisition(acquisition_id,frame_id,source_revision_id,status,actual_pts)
                  VALUES('a','f','s','acquired',0)""")
    db.execute("UPDATE invocation_frame SET processing_status='assessed',acquisition_id='a'")
    finish = "UPDATE model_invocation SET status='completed',response_text=?"
    response = '{"frame_assessments":[{"frame_id":"f","visible":true,"reason":"observed"}]}'
    with pytest.raises(sqlite3.IntegrityError):
        db.execute(finish, (response,))
    db.execute("""INSERT INTO model_assessment(assessment_id,invocation_frame_id,assessment_type,visible)
                  VALUES('a','if','dsa',1)""")
    for invalid in (response.replace("true", "1"), response.replace("true", "false"),
                    response.replace("observed", ""), response.replace("true", 'true,"visible":true')):
        with pytest.raises(sqlite3.IntegrityError):
            db.execute(finish, (invalid,))
    coverage = "INSERT INTO run_frame_coverage VALUES('cv','run','f','if','completed')"
    with pytest.raises(sqlite3.IntegrityError):
        db.execute(coverage)
    db.execute(finish, (response,))
    db.execute(coverage)
    db.execute("UPDATE model_run SET status='completed',completed_at='2026-12-20T00:00:00Z'")
    assert "MODEL_RESPONSE_INVALID" not in {f.code for f in verify_database(db).findings}


def test_completed_checkpoint_must_reconcile_after_cache_loss(tmp_path):
    db, _, _, target = _cleanup_fixture(tmp_path)
    target.rename(tmp_path / "retained")
    assert verify_database(db, asset_root=tmp_path, profile="deep").ok
    before = _registration_rows(db)
    for table in ("artifact", "reconstruction_recipe", "pass2_run", "range_selection_revision"):
        with pytest.raises(sqlite3.IntegrityError):
            db.execute(f"INSERT OR REPLACE INTO {table} SELECT * FROM {table}")
    assert _registration_rows(db) == before


def test_two_cut_blocks_cannot_cross_an_interior_keep_or_swap_results():
    db = sqlite3.connect(":memory:")
    initialize_database(db)
    _insert_pass2_fixture(db, extra=(("barrier", 1, "KEEP"), ("last", 2, "CUT")))
    task = """INSERT INTO pass2_boundary_task(
        boundary_task_id,pass2_run_id,boundary_type,keep_frame_id,cut_frame_id,ordinal
    ) VALUES (?,'p2',?,?,?,?)"""
    with pytest.raises(sqlite3.IntegrityError):
        db.execute(task, ("invalid", "start", "before", "last", 0))
    db.executemany(task, [
        ("a", "start", "before", "f", 0), ("b", "end", "barrier", "f", 1),
        ("c", "start", "barrier", "last", 2), ("d", "end", "f-end", "last", 3),
    ])
    db.execute("UPDATE pass2_run SET status='running',started_at='2026-12-20T00:00:00Z'")
    result = """INSERT INTO pass2_boundary_result(
        boundary_result_id,boundary_task_id,method,selected_frame_id
    ) VALUES (?,?,?,?)"""
    with pytest.raises(sqlite3.IntegrityError):
        db.execute(result, ("bad", "a", "block_builder_fallback", "f"))
    db.executemany(result, [
        ("ra", "a", "scdet", "f"), ("rb", "b", "block_builder_fallback", "barrier"),
        ("rc", "c", "scdet", "last"), ("rd", "d", "scdet", "f-end"),
    ])
    interval = """INSERT INTO pass2_cut_interval(
        cut_interval_id,pass2_run_id,start_result_id,end_result_id,
        start_time_num,end_time_num,time_base_num,time_base_den,ordinal
    ) VALUES (?,'p2',?,?,?,?,1,1000,?)"""
    with pytest.raises(sqlite3.IntegrityError):
        db.execute(interval, ("cross", "ra", "rd", 0, 3, 0))
    db.executemany(interval, [("first", "ra", "rb", 0, 1, 0), ("second", "rc", "rd", 2, 3, 1)])
    from aeyes.project.editorial import validate_editorial_chain

    validate_editorial_chain(db, "p2")


def test_reader_detects_replacement_while_hashing(tmp_path, monkeypatch):
    from aeyes.project.artifact_policy import observe

    target = tmp_path / "target"
    target.write_bytes(b"approved")
    digest = hashlib.file_digest

    def substitute(handle, algorithm):
        result = digest(handle, algorithm)
        target.rename(tmp_path / "prior")
        target.write_bytes(b"replaced")
        return result

    monkeypatch.setattr(hashlib, "file_digest", substitute)
    assert observe(tmp_path, target.name, digest=True)[2]
