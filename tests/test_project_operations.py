from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime

import pytest

from aeyes.project import (
    OperationConflictError,
    advance_reconstruction_checkpoint,
    claim_operation,
    finish_operation,
    heartbeat_operation,
    initialize_database,
    interrupt_expired_operation,
)


def _database_with_operation():
    connection = sqlite3.connect(":memory:")
    initialize_database(connection)
    connection.execute(
        "INSERT INTO project(project_id,format_version,name) VALUES ('p',1,'Movie')"
    )
    connection.execute(
        """INSERT INTO project_operation(operation_id,project_id,operation_type)
           VALUES ('op','p','frame_acquisition')"""
    )
    return connection


def test_claim_heartbeat_and_finish_operation():
    connection = _database_with_operation()
    start = datetime(2026, 12, 19, 12, 0, tzinfo=UTC)
    lease = claim_operation(connection, "op", "worker-a", lease_seconds=60, now=start)
    assert lease.attempt_number == 1
    assert lease.lease_expires_at == "2026-12-19T12:01:00.000000Z"

    renewed = heartbeat_operation(
        connection, "op", "worker-a", lease_seconds=90,
        now=datetime(2026, 12, 19, 12, 0, 30, tzinfo=UTC),
    )
    assert renewed.lease_expires_at == "2026-12-19T12:02:00.000000Z"
    finish_operation(
        connection, "op", "worker-a", "completed",
        now=datetime(2026, 12, 19, 12, 1, tzinfo=UTC),
    )
    row = connection.execute(
        "SELECT status,lease_owner,completed_at FROM project_operation WHERE operation_id='op'"
    ).fetchone()
    assert row == ("completed", None, "2026-12-19T12:01:00.000000Z")
    with pytest.raises(OperationConflictError):
        claim_operation(connection, "op", "worker-b", now=start)
    connection.close()


def test_expired_operation_requires_explicit_interruption_and_validated_resume():
    connection = _database_with_operation()
    start = datetime(2026, 12, 19, 12, 0, tzinfo=UTC)
    claim_operation(connection, "op", "worker-a", lease_seconds=30, now=start)
    expired_at = datetime(2026, 12, 19, 12, 1, tzinfo=UTC)
    assert interrupt_expired_operation(connection, "op", now=expired_at)
    with pytest.raises(OperationConflictError, match="checkpoint validation"):
        claim_operation(connection, "op", "worker-b", now=expired_at)
    resumed = claim_operation(
        connection, "op", "worker-b", now=expired_at, resume_validated=True
    )
    assert resumed.attempt_number == 2
    connection.close()


def test_wrong_worker_cannot_heartbeat_or_finish():
    connection = _database_with_operation()
    start = datetime(2026, 12, 19, 12, 0, tzinfo=UTC)
    claim_operation(connection, "op", "worker-a", now=start)
    with pytest.raises(OperationConflictError, match="heartbeat rejected"):
        heartbeat_operation(connection, "op", "worker-b", now=start)
    with pytest.raises(OperationConflictError, match="finish rejected"):
        finish_operation(connection, "op", "worker-b", "failed", now=start)
    connection.close()


def test_operation_service_savepoint_preserves_caller_transaction():
    connection = sqlite3.connect(":memory:")
    initialize_database(connection)
    connection.execute(
        "INSERT INTO project(project_id,format_version,name) VALUES ('p',1,'Movie')"
    )
    connection.execute(
        """INSERT INTO project_operation(operation_id,project_id,operation_type)
           VALUES ('op','p','frame_acquisition')"""
    )
    assert connection.in_transaction
    claim_operation(
        connection, "op", "worker-a",
        now=datetime(2026, 12, 19, 12, 0, tzinfo=UTC),
    )
    assert connection.in_transaction
    connection.rollback()
    assert connection.execute("SELECT count(*) FROM project").fetchone()[0] == 0
    connection.close()



def _reconstruction_checkpoint(phase="prepared"):
    return {
        "schema_version": 1,
        "kind": "artifact_reconstruction",
        "phase": phase,
        "recipe_id": "recipe-1",
        "output_artifact_id": "artifact-1",
        "relative_path": "exports/pass2/cuts.json",
        "role": "pass2.cut_intervals.export",
        "media_type": "application/json",
        "byte_length": None if phase in {"prepared", "staged"} else 123,
        "sha256": None if phase in {"prepared", "staged"} else "a" * 64,
        "staging_path": ".staging/op/1/payload.tmp",
    }


def _database_with_reconstruction_operation():
    connection = sqlite3.connect(":memory:")
    initialize_database(connection)
    connection.execute(
        "INSERT INTO project(project_id,format_version,name) VALUES ('p',1,'Movie')"
    )
    connection.execute(
        """INSERT INTO project_operation(
               operation_id,project_id,operation_type,state_json
           ) VALUES ('op','p','artifact_reconstruction.v1',?)""",
        (json.dumps(_reconstruction_checkpoint(), sort_keys=True, separators=(",", ":")),),
    )
    return connection


def test_reconstruction_checkpoint_advances_under_active_lease():
    connection = _database_with_reconstruction_operation()
    start = datetime(2026, 12, 19, 12, 0, tzinfo=UTC)
    claim_operation(connection, "op", "worker-a", now=start)

    prepared = _reconstruction_checkpoint("prepared")
    staged = _reconstruction_checkpoint("staged")
    advance_reconstruction_checkpoint(
        connection, "op", "worker-a", prepared, staged,
        now=datetime(2026, 12, 19, 12, 0, 5, tzinfo=UTC),
    )
    verified = _reconstruction_checkpoint("verified")
    advance_reconstruction_checkpoint(
        connection, "op", "worker-a", staged, verified,
        now=datetime(2026, 12, 19, 12, 0, 10, tzinfo=UTC),
    )
    stored = json.loads(connection.execute(
        "SELECT state_json FROM project_operation WHERE operation_id='op'"
    ).fetchone()[0])
    assert stored == verified
    connection.close()


def test_reconstruction_checkpoint_rejects_skipped_phase_and_path_traversal():
    connection = _database_with_reconstruction_operation()
    start = datetime(2026, 12, 19, 12, 0, tzinfo=UTC)
    claim_operation(connection, "op", "worker-a", now=start)
    prepared = _reconstruction_checkpoint("prepared")
    verified = _reconstruction_checkpoint("verified")
    with pytest.raises(ValueError, match="exactly one"):
        advance_reconstruction_checkpoint(
            connection, "op", "worker-a", prepared, verified, now=start
        )

    for unsafe_path in (
        "../outside.json", ".staging/payload.tmp", "exports/CON/cuts.json",
        "exports/cuts.json:stream", "exports/bad?.json", "exports/bad\\x01.json",
    ):
        unsafe = _reconstruction_checkpoint("prepared")
        unsafe["relative_path"] = unsafe_path
        with pytest.raises(ValueError, match="safe asset-root-relative"):
            advance_reconstruction_checkpoint(
                connection, "op", "worker-a", prepared, unsafe, now=start
            )
    for unsafe_operation_id in ("../escape", "CON", "bad?", "trailing."):
        with pytest.raises(ValueError, match="safe non-empty path component"):
            advance_reconstruction_checkpoint(
                connection, unsafe_operation_id, "worker-a", prepared,
                _reconstruction_checkpoint("staged"), now=start
            )
    connection.close()


def test_reconstruction_checkpoint_requires_current_worker_and_compare_and_swap():
    connection = _database_with_reconstruction_operation()
    start = datetime(2026, 12, 19, 12, 0, tzinfo=UTC)
    claim_operation(connection, "op", "worker-a", now=start)
    prepared = _reconstruction_checkpoint("prepared")
    staged = _reconstruction_checkpoint("staged")
    with pytest.raises(OperationConflictError, match="does not own"):
        advance_reconstruction_checkpoint(
            connection, "op", "worker-b", prepared, staged, now=start
        )
    advance_reconstruction_checkpoint(
        connection, "op", "worker-a", prepared, staged, now=start
    )
    with pytest.raises(OperationConflictError, match="stored checkpoint changed"):
        advance_reconstruction_checkpoint(
            connection, "op", "worker-a", prepared, staged, now=start
        )
    connection.close()


def test_reconstruction_checkpoint_update_preserves_outer_transaction():
    connection = _database_with_reconstruction_operation()
    connection.commit()
    start = datetime(2026, 12, 19, 12, 0, tzinfo=UTC)
    claim_operation(connection, "op", "worker-a", now=start)
    connection.commit()

    prepared = _reconstruction_checkpoint("prepared")
    staged = _reconstruction_checkpoint("staged")
    connection.execute("BEGIN")
    advance_reconstruction_checkpoint(
        connection, "op", "worker-a", prepared, staged, now=start
    )
    assert connection.in_transaction
    connection.rollback()
    row = connection.execute(
        "SELECT state_json,status FROM project_operation WHERE operation_id='op'"
    ).fetchone()
    assert json.loads(row[0]) == prepared
    assert row[1] == "running"
    connection.close()



def test_same_worker_cannot_use_prior_attempt():
    db = _database_with_operation()
    claim_operation(db, "op", "same")
    finish_operation(db, "op", "same", "interrupted")
    new = claim_operation(db, "op", "same", resume_validated=True)
    with pytest.raises(OperationConflictError):
        heartbeat_operation(db, "op", "same")
    with pytest.raises(OperationConflictError):
        finish_operation(db, "op", "same", "completed")
    heartbeat_operation(db, "op", "same", attempt_number=new.attempt_number)
    finish_operation(db, "op", "same", "completed", attempt_number=new.attempt_number)


def test_reconstruction_requires_registration_and_unique_json():
    db = _database_with_reconstruction_operation()
    claim_operation(db, "op", "worker")
    with pytest.raises(OperationConflictError, match="registration"):
        finish_operation(db, "op", "worker", "completed")
    db.execute("""UPDATE project_operation SET state_json='{"phase":"prepared",' || substr(state_json,2)""")
    with pytest.raises(OperationConflictError):
        advance_reconstruction_checkpoint(
            db, "op", "worker", _reconstruction_checkpoint("prepared"), _reconstruction_checkpoint("staged")
        )
    assert db.execute("SELECT status FROM project_operation").fetchone()[0] == "running"


def test_heartbeat_clock_sampled_after_writer_lock(tmp_path):
    import threading
    import time
    from concurrent.futures import ThreadPoolExecutor

    from aeyes.project import connect_database

    path = tmp_path / "lease.aeyes"
    db = connect_database(path)
    source = _database_with_operation()
    source.commit()
    source.backup(db)
    source.close()
    started = threading.Event()

    def renew():
        other = connect_database(path)
        try:
            other.set_trace_callback(lambda s: started.set() if "SAVEPOINT" in s else None)
            heartbeat_operation(other, "op", "same")
        finally:
            other.close()

    with ThreadPoolExecutor() as pool:
        claim_operation(db, "op", "same", lease_seconds=1)
        db.execute("BEGIN IMMEDIATE")
        future = pool.submit(renew)
        try:
            assert started.wait(5)
            time.sleep(1.1)
        finally:
            db.commit()
        with pytest.raises(OperationConflictError):
            future.result()
    db.close()
