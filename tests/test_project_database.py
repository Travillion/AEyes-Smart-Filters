from __future__ import annotations

import sqlite3

import pytest

from aeyes.project import SCHEMA_VERSION, connect_database, initialize_database, initialize_path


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


def test_model_run_rejects_wrong_frame_set_purpose():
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
               frame_set_id,project_id,source_revision_id,purpose,member_count,semantic_hash,status
           ) VALUES ('fs','p','s','dsa_input',1,'hash','sealed')"""
    )
    with pytest.raises(sqlite3.IntegrityError, match="matching workflow purpose"):
        connection.execute(
            """INSERT INTO model_run(
                   model_run_id,project_id,source_revision_id,workflow_type,input_frame_set_id,
                   profile_revision_id,model_name
               ) VALUES ('run','p','s','pass1','fs','profile-r1','test-model')"""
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
    with pytest.raises(sqlite3.IntegrityError, match="invalid project operation"):
        connection.execute(
            """UPDATE project_operation SET status='running',lease_owner='worker-c',
                   lease_expires_at='2026-12-19T15:00:00Z',
                   heartbeat_at='2026-12-19T14:00:00Z'
               WHERE operation_id='op'"""
        )
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        connection.execute("DELETE FROM project_operation WHERE operation_id='op'")
    connection.close()

def _insert_dsa_model_run_fixture(connection):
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
        """INSERT INTO model_run(
               model_run_id,project_id,source_revision_id,workflow_type,
               input_frame_set_id,target_revision_id,model_name
           ) VALUES ('run','p','s','dsa','fs','target-r1','test-model')"""
    )


def test_model_run_cannot_complete_without_every_input_frame_assessed():
    connection = sqlite3.connect(":memory:")
    initialize_database(connection)
    _insert_dsa_model_run_fixture(connection)
    connection.execute("UPDATE model_run SET status='running' WHERE model_run_id='run'")
    with pytest.raises(sqlite3.IntegrityError, match="completed coverage for every input"):
        connection.execute(
            """UPDATE model_run SET status='completed',
                   completed_at='2026-12-19T12:00:00Z' WHERE model_run_id='run'"""
        )
    connection.execute(
        """UPDATE model_run SET status='failed',
               completed_at='2026-12-19T12:00:00Z' WHERE model_run_id='run'"""
    )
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
    with pytest.raises(sqlite3.IntegrityError, match="invalid model run status"):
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
    connection.execute(
        """INSERT INTO model_invocation(invocation_id,model_run_id,attempt_number,status)
           VALUES ('inv','run',1,'submitted')"""
    )
    connection.execute(
        """UPDATE model_invocation SET status='completed',response_text='{}'
           WHERE invocation_id='inv'"""
    )
    with pytest.raises(sqlite3.IntegrityError, match="single terminal transition"):
        connection.execute(
            "UPDATE model_invocation SET response_text='changed' WHERE invocation_id='inv'"
        )
    connection.close()
