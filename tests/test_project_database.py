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
    with pytest.raises(sqlite3.IntegrityError, match="immutable"):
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
