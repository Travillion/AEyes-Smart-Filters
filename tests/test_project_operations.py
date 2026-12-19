from __future__ import annotations

import sqlite3
from datetime import datetime, timezone

import pytest

from aeyes.project import (
    OperationConflictError,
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
    start = datetime(2026, 12, 19, 12, 0, tzinfo=timezone.utc)
    lease = claim_operation(connection, "op", "worker-a", lease_seconds=60, now=start)
    assert lease.attempt_number == 1
    assert lease.lease_expires_at == "2026-12-19T12:01:00.000000Z"

    renewed = heartbeat_operation(
        connection, "op", "worker-a", lease_seconds=90,
        now=datetime(2026, 12, 19, 12, 0, 30, tzinfo=timezone.utc),
    )
    assert renewed.lease_expires_at == "2026-12-19T12:02:00.000000Z"
    finish_operation(
        connection, "op", "worker-a", "completed",
        now=datetime(2026, 12, 19, 12, 1, tzinfo=timezone.utc),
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
    start = datetime(2026, 12, 19, 12, 0, tzinfo=timezone.utc)
    claim_operation(connection, "op", "worker-a", lease_seconds=30, now=start)
    expired_at = datetime(2026, 12, 19, 12, 1, tzinfo=timezone.utc)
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
    start = datetime(2026, 12, 19, 12, 0, tzinfo=timezone.utc)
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
        now=datetime(2026, 12, 19, 12, 0, tzinfo=timezone.utc),
    )
    assert connection.in_transaction
    connection.rollback()
    assert connection.execute("SELECT count(*) FROM project").fetchone()[0] == 0
    connection.close()
