"""Transactional worker-lease operations for project execution records."""

from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import PurePosixPath, PureWindowsPath

from .hashing import unique_object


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
    timestamp = value or datetime.now(UTC)
    if timestamp.tzinfo is None or timestamp.utcoffset() is None:
        raise ValueError("timestamps must be timezone-aware")
    return timestamp.astimezone(UTC)


def _format_timestamp(value: datetime) -> str:
    return value.isoformat(timespec="microseconds").replace("+00:00", "Z")


@contextmanager
def _savepoint(connection: sqlite3.Connection) -> Iterator[None]:
    """Keep service writes atomic without committing a caller-owned transaction."""
    name = "aeyes_operation_service"
    connection.execute(f"SAVEPOINT {name}")
    try:
        # Acquire the SQLite writer reservation before sampling wall time.
        # Unlike BEGIN IMMEDIATE this also works inside an outer transaction.
        connection.execute("UPDATE project_operation SET status=status WHERE 0")
        yield
    except BaseException:
        connection.execute(f"ROLLBACK TO SAVEPOINT {name}")
        connection.execute(f"RELEASE SAVEPOINT {name}")
        raise
    else:
        connection.execute(f"RELEASE SAVEPOINT {name}")


_RECONSTRUCTION_PHASES = {
    "prepared": "staged",
    "staged": "verified",
    "verified": "published",
    "published": "registered",
}
_RECOVERY_KEYS = {"attempt_number", "origin_pin", "stage_pin", "publication_pin"}
_RECONSTRUCTION_CHECKPOINT_KEYS = {
    "schema_version", "kind", "phase", "recipe_id", "output_artifact_id",
    "relative_path", "role", "media_type", "byte_length", "sha256", "staging_path",
}


def _safe_windows_path_component(value: str) -> bool:
    return (
        bool(value) and "/" not in value
        and not any(ord(character) < 32 or character in '<>:"\\\\|?*' for character in value)
        and not value.endswith((".", " "))
        and not PureWindowsPath(value).is_reserved()
    )


def _validate_reconstruction_checkpoint(
    checkpoint: Mapping[str, object],
    *,
    operation_id: str,
    attempt_number: int,
) -> dict[str, object]:
    if not isinstance(checkpoint, Mapping) or not checkpoint:
        raise ValueError("reconstruction checkpoint has an invalid shape")
    value = dict(checkpoint)
    version = value.get("schema_version")
    keys = _RECONSTRUCTION_CHECKPOINT_KEYS
    if version == 2:
        keys = keys | _RECOVERY_KEYS
    if set(value) != keys:
        raise ValueError("reconstruction checkpoint has an invalid shape")
    if type(version) is not int or version not in (1, 2):
        raise ValueError("unsupported reconstruction checkpoint schema version")
    if value["kind"] != "artifact_reconstruction":
        raise ValueError("checkpoint kind must be artifact_reconstruction")
    phase = value["phase"]
    if not isinstance(phase, str) or (phase not in _RECONSTRUCTION_PHASES and phase != "registered"):
        raise ValueError("invalid reconstruction checkpoint phase")
    for key in ("recipe_id", "output_artifact_id", "relative_path", "role", "media_type", "staging_path"):
        field = value[key]
        if not isinstance(field, str) or not field or field.strip() != field or "\x00" in field:
            raise ValueError(f"checkpoint {key} must be a non-empty trimmed string")

    relative = value["relative_path"]
    posix = PurePosixPath(relative)
    windows = PureWindowsPath(relative)
    if (
        posix.is_absolute() or windows.is_absolute() or windows.drive
        or "\\" in relative or any(part in {"", ".", ".."} for part in relative.split("/"))
        or any(
            not _safe_windows_path_component(part)
            for part in relative.split("/")
        )
        or ".staging" in posix.parts
    ):
        raise ValueError("checkpoint output path must be a safe asset-root-relative path")

    staging = value["staging_path"]
    staging_parts = staging.split("/")
    if (
        PurePosixPath(staging).is_absolute() or PureWindowsPath(staging).is_absolute()
        or PureWindowsPath(staging).drive or "\\" in staging
        or len(staging_parts) != 4 or staging_parts[0] != ".staging"
        or staging_parts[1] != operation_id or staging_parts[3] != "payload.tmp"
        or any(part in {"", ".", ".."} for part in staging_parts)
        or not staging_parts[2].isdigit()
        or str(int(staging_parts[2])) != staging_parts[2]
        or int(staging_parts[2]) < 1 or int(staging_parts[2]) > attempt_number
    ):
        raise ValueError("checkpoint staging path is outside this operation's staging namespace")

    if version == 2:
        if type(value["attempt_number"]) is not int or value["attempt_number"] != attempt_number:
            raise ValueError("checkpoint attempt mismatch")
        if phase == "prepared" and int(staging_parts[2]) != attempt_number:
            raise ValueError("prepared staging attempt mismatch")
        for key, required in (
            ("origin_pin", True),
            ("stage_pin", phase != "prepared"),
            ("publication_pin", phase in {"published", "registered"}),
        ):
            pin = value[key]
            if required:
                if not isinstance(pin, str) or not re.fullmatch("[0-9a-f]{64}", pin):
                    raise ValueError(f"invalid recovery evidence: {key}")
            elif pin is not None:
                raise ValueError(f"premature recovery evidence: {key}")

    length, digest = value["byte_length"], value["sha256"]
    if phase in {"prepared", "staged"}:
        if length is not None or digest is not None:
            raise ValueError("unverified checkpoint cannot pin output size or digest")
    else:
        if isinstance(length, bool) or not isinstance(length, int) or length < 0:
            raise ValueError("verified checkpoint requires a non-negative byte_length")
        if not isinstance(digest, str) or re.fullmatch(r"[0-9a-f]{64}", digest) is None:
            raise ValueError("verified checkpoint requires a lowercase SHA-256 digest")
    return value


def advance_reconstruction_checkpoint(
    connection: sqlite3.Connection,
    operation_id: str,
    worker_id: str,
    expected_checkpoint: Mapping[str, object],
    new_checkpoint: Mapping[str, object],
    *,
    now: datetime | None = None,
) -> None:
    """Advance nonterminal phases. Registration owns the final transition."""
    if isinstance(new_checkpoint, Mapping) and new_checkpoint.get("phase") == "registered":
        raise OperationConflictError("registered checkpoint requires registration")
    _advance_reconstruction_checkpoint(connection, operation_id, worker_id, expected_checkpoint, new_checkpoint, now=now)


def _advance_reconstruction_checkpoint(
    connection: sqlite3.Connection,
    operation_id: str,
    worker_id: str,
    expected_checkpoint: Mapping[str, object],
    new_checkpoint: Mapping[str, object],
    *,
    now: datetime | None = None,
) -> None:
    """Compare-and-swap one validated reconstruction checkpoint phase under its lease.

    The operation type fixes the checkpoint version for its entire lifetime.
    It preserves a caller-owned transaction through a savepoint.
    """
    if (
        not _safe_windows_path_component(operation_id)
        or "/" in operation_id or "\\" in operation_id
    ):
        raise ValueError("operation_id must be a safe non-empty path component")
    if not worker_id or not worker_id.strip():
        raise ValueError("worker_id must be non-empty")
    with _savepoint(connection):
        timestamp = _format_timestamp(_utc_timestamp(now))
        row = connection.execute(
            """SELECT operation_type,status,lease_owner,lease_expires_at,
                      heartbeat_at,attempt_number,state_json
               FROM project_operation WHERE operation_id=?""",
            (operation_id,),
        ).fetchone()
        if row is None:
            raise OperationConflictError(f"operation {operation_id!r} does not exist")
        if row[0] not in ("artifact_reconstruction.v1", "artifact_reconstruction.v2"):
            raise OperationConflictError("operation does not use artifact_reconstruction.v1 or v2")
        if row[1] != "running" or row[2] != worker_id:
            raise OperationConflictError("checkpoint update rejected: worker does not own the running operation")
        if (
            row[3] is None or row[4] is None
            or connection.execute(
                "SELECT julianday(?)>julianday(?) AND julianday(?)<=julianday(?)",
                (row[3], timestamp, row[4], timestamp),
            ).fetchone()[0] != 1
        ):
            raise OperationConflictError("checkpoint update rejected: worker lease is expired or invalid")

        try:
            stored = _validate_reconstruction_checkpoint(
                json.loads(row[6], object_pairs_hook=unique_object),
                operation_id=operation_id, attempt_number=row[5],
            )
        except (TypeError, ValueError, json.JSONDecodeError) as exc:
            raise OperationConflictError("stored reconstruction checkpoint is invalid JSON") from exc
        expected = _validate_reconstruction_checkpoint(
            expected_checkpoint, operation_id=operation_id, attempt_number=row[5]
        )
        updated = _validate_reconstruction_checkpoint(
            new_checkpoint, operation_id=operation_id, attempt_number=row[5]
        )
        if row[0] != f"artifact_reconstruction.v{expected['schema_version']}":
            raise OperationConflictError("checkpoint version does not match operation")
        if stored != expected:
            raise OperationConflictError("checkpoint update rejected: stored checkpoint changed")
        if _RECONSTRUCTION_PHASES.get(expected["phase"]) != updated["phase"]:
            raise ValueError("checkpoint must advance exactly one permitted phase")
        for key in _RECONSTRUCTION_CHECKPOINT_KEYS - {"phase", "byte_length", "sha256"}:
            if updated[key] != expected[key]:
                raise ValueError(f"checkpoint field {key} is immutable")
        if expected["schema_version"] == 2:
            for key in _RECOVERY_KEYS:
                if expected[key] is not None and expected[key] != updated[key]:
                    raise ValueError(f"checkpoint field {key} is immutable")
        if expected["phase"] != "staged" and (
            updated["byte_length"] != expected["byte_length"]
            or updated["sha256"] != expected["sha256"]
        ):
            raise ValueError("checkpoint size and digest may only be added at verification")
        if expected["phase"] == "staged" and (
            updated["byte_length"] is None or updated["sha256"] is None
        ):
            raise ValueError("verification phase must pin output size and digest")

        encoded = json.dumps(
            updated, ensure_ascii=False, allow_nan=False,
            sort_keys=True, separators=(",", ":"),
        )
        cursor = connection.execute(
            """UPDATE project_operation SET state_json=?
               WHERE operation_id=? AND operation_type=?
                 AND status='running' AND lease_owner=? AND state_json=?
                 AND julianday(lease_expires_at)>julianday(?)
                 AND julianday(heartbeat_at)<=julianday(?)""",
            (encoded, operation_id, row[0], worker_id, row[6], timestamp, timestamp),
        )
        if cursor.rowcount != 1:
            raise OperationConflictError("checkpoint update rejected: lease or checkpoint changed concurrently")


def _require_generic(connection: sqlite3.Connection, operation_id: str) -> None:
    row = connection.execute(
        "SELECT operation_type FROM project_operation WHERE operation_id=?", (operation_id,)
    ).fetchone()
    if row and row[0].startswith("artifact_reconstruction."):
        raise OperationConflictError("reconstruction requires explicit recovery or registration")


def claim_operation(
    connection: sqlite3.Connection,
    operation_id: str,
    worker_id: str,
    *,
    lease_seconds: int = 60,
    now: datetime | None = None,
    resume_validated: bool = False,
) -> OperationLease:
    """Apply generic operation policy before dispatching a lease mutation."""
    if resume_validated:
        _require_generic(connection, operation_id)
    return _claim_operation(connection, operation_id, worker_id, now=now,
                            lease_seconds=lease_seconds, resume_validated=resume_validated)


def _claim_operation(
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

    with _savepoint(connection):
        current = _utc_timestamp(now)
        heartbeat = _format_timestamp(current)
        expires = _format_timestamp(current + timedelta(seconds=lease_seconds))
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
    attempt_number: int = 1,
    now: datetime | None = None,
) -> OperationLease:
    """Renew a worker lease only while the same owner holds an unexpired lease."""
    if type(attempt_number) is not int or attempt_number < 1:
        raise ValueError("invalid lease attempt")
    if not worker_id or not worker_id.strip():
        raise ValueError("worker_id must be non-empty")
    if isinstance(lease_seconds, bool) or not isinstance(lease_seconds, int) or lease_seconds <= 0:
        raise ValueError("lease_seconds must be a positive integer")

    with _savepoint(connection):
        current = _utc_timestamp(now)
        heartbeat = _format_timestamp(current)
        expires = _format_timestamp(current + timedelta(seconds=lease_seconds))
        cursor = connection.execute(
            """UPDATE project_operation
               SET heartbeat_at=?, lease_expires_at=?
               WHERE operation_id=? AND status='running' AND lease_owner=? AND attempt_number=?
                 AND julianday(lease_expires_at)>julianday(?)
                 AND julianday(heartbeat_at)<=julianday(?)""",
            (heartbeat, expires, operation_id, worker_id, attempt_number, heartbeat, heartbeat),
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
    attempt_number: int = 1,
    now: datetime | None = None,
) -> None:
    """Apply generic operation policy before dispatching a lease mutation."""
    if outcome == "completed":
        _require_generic(connection, operation_id)
    return _finish_operation(connection, operation_id, worker_id, outcome, now=now, attempt_number=attempt_number)


def _finish_operation(
    connection: sqlite3.Connection,
    operation_id: str,
    worker_id: str,
    outcome: str,
    *,
    attempt_number: int = 1,
    now: datetime | None = None,
) -> None:
    """Finish or interrupt an operation held by the calling worker."""
    if outcome not in {"completed", "failed", "cancelled", "interrupted"}:
        raise ValueError("outcome must be completed, failed, cancelled, or interrupted")
    if type(attempt_number) is not int or attempt_number < 1:
        raise ValueError("invalid lease attempt")
    if not worker_id or not worker_id.strip():
        raise ValueError("worker_id must be non-empty")

    with _savepoint(connection):
        timestamp = _format_timestamp(_utc_timestamp(now))
        completed_at = None if outcome == "interrupted" else timestamp
        cursor = connection.execute(
            """UPDATE project_operation
               SET status=?, lease_owner=NULL, lease_expires_at=NULL, heartbeat_at=NULL,
                   completed_at=?
               WHERE operation_id=? AND status='running' AND lease_owner=? AND attempt_number=?
                 AND julianday(lease_expires_at)>julianday(?)
                 AND julianday(heartbeat_at)<=julianday(?)""",
            (outcome, completed_at, operation_id, worker_id, attempt_number, timestamp, timestamp),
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
    with _savepoint(connection):
        timestamp = _format_timestamp(_utc_timestamp(now))
        cursor = connection.execute(
            """UPDATE project_operation
               SET status='interrupted', lease_owner=NULL, lease_expires_at=NULL,
                   heartbeat_at=NULL, completed_at=NULL
               WHERE operation_id=? AND status='running'
                 AND julianday(lease_expires_at)<=julianday(?)""",
            (operation_id, timestamp),
        )
        return cursor.rowcount == 1

