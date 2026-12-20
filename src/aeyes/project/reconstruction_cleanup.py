"""Explicit assessment and handle-only removal of one registered v2 staging payload."""
from __future__ import annotations

import os
import sqlite3
from contextlib import ExitStack
from dataclasses import dataclass, replace
from pathlib import Path
from typing import BinaryIO

from .operations import OperationConflictError
from .reconstruction_evidence import file_pin, origin_pin
from .reconstruction_publication import _reopen, _verify
from .reconstruction_recovery import _completed_inputs, _validated_operation
from .reconstruction_staging import MAX_EXPORT_BYTES, _transaction, _verify_export
from .staging_files import _Directory, pinned_root


@dataclass(frozen=True, slots=True)
class CleanupBlock:
    path: str | None
    reason: str


@dataclass(frozen=True, slots=True)
class CleanupEvidence:
    staging_path: str
    staging_attempt: int
    completed_attempt: int
    artifact_id: str
    published_path: str
    role: str
    media_type: str
    byte_length: int
    sha256: str
    origin_pin: str
    stage_pin: str
    publication_pin: str


@dataclass(frozen=True, slots=True)
class CleanupAssessment:
    """Asset-relative observations only. A report never grants deletion authority."""

    project_id: str
    operation_id: str
    status: str
    staging_path: str | None = None
    evidence: CleanupEvidence | None = None
    blocked: tuple[CleanupBlock, ...] = ()

    @property
    def eligible_files(self) -> tuple[str, ...]:
        return (self.staging_path,) if self.status == "eligible" else ()

    @property
    def removed_files(self) -> tuple[str, ...]:
        return (self.staging_path,) if self.status == "removed" else ()


def _entries(directory: _Directory) -> set[str]:
    return set(os.listdir(directory.fd if directory.fd is not None else directory.path))


def _unexpected(
    root: Path, directory: _Directory, entries: set[str], allowed: str,
) -> tuple[CleanupBlock, ...]:
    return tuple(
        CleanupBlock((directory.path / name).relative_to(root).as_posix(), "unexpected entry")
        for name in sorted(entries - {allowed})
    )


def _check_references(connection: sqlite3.Connection, root: Path, payload: Path) -> None:
    # Never open arbitrary paths supplied by database rows. Reject overlapping
    # locators even when an artifact is marked missing or a source is historical.
    paths = connection.execute(
        """SELECT relative_path FROM artifact UNION ALL SELECT original_path FROM source_media_revision
           UNION ALL SELECT path FROM source_media_location"""
    )
    for (value,) in paths:
        path = Path(value.replace("\\", "/"))
        if Path(os.path.abspath(root / path)) == payload or Path(os.path.abspath(path)) == payload:
            raise ValueError("staging path reserved by an artifact or source")
    for _, _, path in connection.execute("PRAGMA database_list"):
        if path and Path(path) == payload:
            raise ValueError("staging path reserved by a database")


def _check_file(
    handle: BinaryIO, directory: _Directory, name: str, state: dict[str, object],
    chain: tuple[tuple[Path, int, int], ...], *, published: bool,
) -> bytes:
    info = os.fstat(handle.fileno())
    directory.check_file(info, name)
    data = _verify(handle, info, state["byte_length"], state["sha256"])
    pin = file_pin(state, chain, info, state["sha256"], published=published)
    if pin != state["publication_pin" if published else "stage_pin"]:
        raise ValueError("unproven file or directory identity")
    return data


_BLOCKING_ERRORS = (
    OperationConflictError, OSError, ValueError, TypeError, sqlite3.Error, OverflowError,
    RecursionError,
)


def _inspect(
    connection: sqlite3.Connection, project_id: str, operation_id: str, asset_root: str | Path,
    *, expected: CleanupAssessment | None = None,
) -> CleanupAssessment:
    # expected is only supplied by cleanup after its own read-only assessment.
    report = CleanupAssessment(project_id, operation_id, "blocked")
    path = None
    try:
        row, state = _validated_operation(connection, project_id, operation_id)
        path = state["staging_path"]
        report = replace(report, staging_path=path)
        if state["phase"] != "registered":
            raise ValueError("operation has not reached registered")
        if state["schema_version"] != 2:
            raise ValueError("v1 has no durable staging identity")
        context, configuration = _completed_inputs(connection, row, state)
        path = state["relative_path"]
        if not connection.execute(
            "SELECT 1 FROM artifact WHERE artifact_id=? AND availability_status='available'",
            (state["output_artifact_id"],),
        ).fetchone():
            raise ValueError("registered export is not available")
        if not 0 < state["byte_length"] <= MAX_EXPORT_BYTES:
            raise ValueError("invalid registered size")
        with pinned_root(asset_root) as tree, ExitStack() as handles:
            root = tree.root.path
            if origin_pin(connection, operation_id, state, context, configuration, tree) != state["origin_pin"]:
                raise ValueError("origin or asset root changed")
            root_identity = tree.identity()
            target = tree.exports(create=False)
            name = Path(path).name
            target.check_file((target.path / name).lstat(), name)
            published = handles.enter_context(_reopen(target, name, publishing=False))
            data = _check_file(published, target, name, state, tree.export_identity(), published=True)
            _verify_export(connection, context, data)

            path = state["staging_path"]
            _check_references(connection, root, root / path)
            stage = handles.enter_context(pinned_root(root))
            if stage.identity() != root_identity:
                raise ValueError("asset root changed")
            attempt = int(path.split("/")[2])
            operation = stage.operation(operation_id, create=False)
            children = _entries(operation)
            blocks = _unexpected(root, operation, children, str(attempt))
            if str(attempt) not in children:
                return replace(report, blocked=blocks + (CleanupBlock(path, "missing attempt"),))
            directory = stage.attempt_directory(operation, attempt, create=False)
            entries = _entries(directory)
            blocks += _unexpected(root, directory, entries, "payload.tmp")
            if blocks:
                return replace(report, blocked=blocks)
            if not entries:
                return replace(report, status="absent", blocked=(
                    CleanupBlock(directory.path.relative_to(root).as_posix(),
                                 "no payload remains to prove directory ownership"),
                ))

            directory.check_file((directory.path / "payload.tmp").lstat())
            if os.name == "nt":
                from .windows_staging import (
                    check_payload_streams,
                    delete_payload,
                    open_cleanup_payload,
                    require_local_ntfs,
                )

                require_local_ntfs(directory.path)
            if expected is not None:
                if os.name != "nt":
                    raise ValueError("no handle-only deletion primitive")
                payload = handles.enter_context(open_cleanup_payload(directory.path))
            else:
                payload = handles.enter_context(directory.payload(create=False))
            if os.name == "nt":
                check_payload_streams(payload)
            if os.path.samestat(os.fstat(payload.fileno()), os.fstat(published.fileno())):
                raise ValueError("publication aliases staging")
            if _check_file(
                payload, directory, "payload.tmp", state, stage.identity(), published=False
            ) != data:
                raise ValueError("staging differs from the registered export")
            tree.check()
            stage.check()
            target.check_file(os.fstat(published.fileno()), name)
            directory.check_file(os.fstat(payload.fileno()))
            if _entries(operation) != children or _entries(directory) != entries:
                raise ValueError("staging contents changed")
            evidence = CleanupEvidence(
                path, attempt, row["attempt_number"], state["output_artifact_id"],
                state["relative_path"], state["role"], state["media_type"], state["byte_length"],
                state["sha256"], state["origin_pin"], state["stage_pin"], state["publication_pin"],
            )
            report = replace(report, evidence=evidence)
            if os.name != "nt":
                raise ValueError("no handle-only deletion primitive; name-based unlink is unsafe")
            eligible = replace(report, status="eligible")
            if expected is None:
                return eligible
            if expected != eligible:
                raise ValueError("cleanup evidence changed since assessment")
            # Both files and all ancestors remain pinned through disposition.
            # No pathname is supplied to the destructive operation.
            delete_payload(payload)
            return replace(report, status="removed")
    except _BLOCKING_ERRORS as exc:
        return replace(report, blocked=(CleanupBlock(path, str(exc)),))


def assess_reconstruction_cleanup(
    connection: sqlite3.Connection, project_id: str, operation_id: str, *, asset_root: str | Path,
) -> CleanupAssessment:
    """Observe one committed registration and its files without mutation."""
    if connection.in_transaction:
        raise ValueError("cleanup requires an idle connection")
    if connection.execute("PRAGMA read_uncommitted").fetchone()[0]:
        raise ValueError("cleanup requires committed reads")
    connection.execute("BEGIN")
    try:
        return _inspect(connection, project_id, operation_id, asset_root)
    finally:
        connection.execute("ROLLBACK")


def cleanup_reconstruction(
    connection: sqlite3.Connection, project_id: str, operation_id: str, *, asset_root: str | Path,
) -> CleanupAssessment:
    """Assess, serialize competing requests, then independently prove eligibility again."""
    report = assess_reconstruction_cleanup(connection, project_id, operation_id, asset_root=asset_root)
    if not report.eligible_files:
        return report
    with _transaction(connection):
        return _inspect(connection, project_id, operation_id, asset_root, expected=report)
