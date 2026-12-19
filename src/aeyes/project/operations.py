"""Transactional worker-lease operations for project execution records."""
from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone


class OperationConflictError(RuntimeError):
    """Raised when an operation cannot make the requested compare-and-swap transition."""


@dataclass(frozen=True, slots=True)
class OperationLease:
    operation_id: str
    worker_id: str
    attempt_number: int
    heartbeat_at: str
    lease_expires_at: str


def _utc_timestamp(value: datetime | None) -> datetime:
    timestamp = value or datetime.now(timezone.utc)
    if timestamp.tzinfo is None or timestamp.utcoffset() is None:
        raise ValueError("timestamps must be timezone-aware")
    return timestamp.astimezone(timezone.utc)


def _format_timestamp(value: datetime) -> str:
    return value.isoformat(timespec="microseconds").replace("+00:00", "Z")


@contextmanager
def _savepoint(connection: sqlite3.Connection) -> Iterator[None]:
    """Keep service writes atomic without committing a caller-owned transaction."""
    name = "aeyes_operation_service"
    connection.execute(f"SAVEPOINT {name}")
    try:
        yield
    except BaseException:
        connection.execute(f"ROLLBACK TO SAVEPOINT {name}")
        connection.execute(f"RELEASE SAVEPOINT {name}")
        raise
    else:
        connection.execute(f"RELEASE SAVEPOINT {name}")


def claim_operation(
    connection: sqlite3.Connection,
    operation_id: str,
    worker_id: str,
    *,
    lease_seconds: int = 60,
    now: datetime | None = None,
    resume_validated: bool = False,
) -> OperationLease:
    """Claim queued work, or resume interrupted work after explicit checkpoint validation."""
    if not operation_id or not operation_id.strip():
        raise ValueError("operation_id must be non-empty")
    if not worker_id or not worker_id.strip():
        raise ValueError("worker_id must be non-empty")
    if isinstance(lease_seconds, bool) or not isinstance(lease_seconds, int) or lease_seconds <= 0:
        raise ValueError("lease_seconds must be a positive integer")

    current = _utc_timestamp(now)
    heartbeat = _format_timestamp(current)
    expires = _format_timestamp(current + timedelta(seconds=lease_seconds))

    with _savepoint(connection):
        cursor = connection.execute(
            """UPDATE project_operation
               SET status='running', lease_owner=?, lease_expires_at=?, heartbeat_at=?,
                   started_at=COALESCE(started_at, ?), completed_at=NULL,
                   attempt_number=attempt_number + CASE WHEN status='interrupted' THEN 1 ELSE 0 END
               WHERE operation_id=?
                 AND (status='queued' OR (status='interrupted' AND ?=1))""",
            (worker_id, expires, heartbeat, heartbeat, operation_id, int(resume_validated)),
        )
        if cursor.rowcount != 1:
            row = connection.execute(
                "SELECT status FROM project_operation WHERE operation_id=?",
                (operation_id,),
            ).fetchone()
            if row is None:
                raise OperationConflictError(f"operation {operation_id!r} does not exist")
            if row[0] == "interrupted" and not resume_validated:
                raise OperationConflictError(
                    "interrupted operation requires explicit checkpoint validation before resume"
                )
            raise OperationConflictError(
                f"operation {operation_id!r} cannot be claimed from status {row[0]!r}"
            )
        attempt_number = connection.execute(
            "SELECT attempt_number FROM project_operation WHERE operation_id=?",
            (operation_id,),
        ).fetchone()[0]

    return OperationLease(operation_id, worker_id, attempt_number, heartbeat, expires)


def heartbeat_operation(
    connection: sqlite3.Connection,
    operation_id: str,
    worker_id: str,
    *,
    lease_seconds: int = 60,
    now: datetime | None = None,
) -> OperationLease:
    """Renew a worker lease only while the same owner holds an unexpired lease."""
    if not worker_id or not worker_id.strip():
        raise ValueError("worker_id must be non-empty")
    if isinstance(lease_seconds, bool) or not isinstance(lease_seconds, int) or lease_seconds <= 0:
        raise ValueError("lease_seconds must be a positive integer")

    current = _utc_timestamp(now)
    heartbeat = _format_timestamp(current)
    expires = _format_timestamp(current + timedelta(seconds=lease_seconds))

    with _savepoint(connection):
        cursor = connection.execute(
            """UPDATE project_operation
               SET heartbeat_at=?, lease_expires_at=?
               WHERE operation_id=? AND status='running' AND lease_owner=?
                 AND julianday(lease_expires_at)>julianday(?)
                 AND julianday(heartbeat_at)<=julianday(?)""",
            (heartbeat, expires, operation_id, worker_id, heartbeat, heartbeat),
        )
        if cursor.rowcount != 1:
            raise OperationConflictError(
                "operation heartbeat rejected: worker does not hold an unexpired lease"
            )
        attempt_number = connection.execute(
            "SELECT attempt_number FROM project_operation WHERE operation_id=?",
            (operation_id,),
        ).fetchone()[0]

    return OperationLease(operation_id, worker_id, attempt_number, heartbeat, expires)


def finish_operation(
    connection: sqlite3.Connection,
    operation_id: str,
    worker_id: str,
    outcome: str,
    *,
    now: datetime | None = None,
) -> None:
    """Finish or interrupt an operation held by the calling worker."""
    if outcome not in {"completed", "failed", "cancelled", "interrupted"}:
        raise ValueError("outcome must be completed, failed, cancelled, or interrupted")
    if not worker_id or not worker_id.strip():
        raise ValueError("worker_id must be non-empty")

    timestamp = _format_timestamp(_utc_timestamp(now))
    completed_at = None if outcome == "interrupted" else timestamp

    with _savepoint(connection):
        cursor = connection.execute(
            """UPDATE project_operation
               SET status=?, lease_owner=NULL, lease_expires_at=NULL, heartbeat_at=NULL,
                   completed_at=?
               WHERE operation_id=? AND status='running' AND lease_owner=?
                 AND julianday(lease_expires_at)>julianday(?)
                 AND julianday(heartbeat_at)<=julianday(?)""",
            (outcome, completed_at, operation_id, worker_id, timestamp, timestamp),
        )
        if cursor.rowcount != 1:
            raise OperationConflictError(
                "operation finish rejected: worker does not hold an unexpired lease"
            )


def interrupt_expired_operation(
    connection: sqlite3.Connection,
    operation_id: str,
    *,
    now: datetime | None = None,
) -> bool:
    """Explicitly mark an expired running operation interrupted; never resumes it."""
    timestamp = _format_timestamp(_utc_timestamp(now))
    with _savepoint(connection):
        cursor = connection.execute(
            """UPDATE project_operation
               SET status='interrupted', lease_owner=NULL, lease_expires_at=NULL,
                   heartbeat_at=NULL, completed_at=NULL
               WHERE operation_id=? AND status='running'
                 AND julianday(lease_expires_at)<=julianday(?)""",
            (operation_id, timestamp),
        )
        return cursor.rowcount == 1
