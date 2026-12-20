"""Explicit restart reconciliation for one Pass 2 operation. Never clean up files."""
from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
from contextlib import ExitStack
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from .hashing import canonical_json_bytes, unique_object
from .operations import (
    OperationConflictError,
    OperationLease,
    _format_timestamp,
    _utc_timestamp,
    _validate_reconstruction_checkpoint,
    advance_reconstruction_checkpoint,
    interrupt_expired_operation,
)
from .operations import _claim_operation as claim_operation
from .reconstruction import plan_reconstruction
from .reconstruction_dispatch import TRUSTED_HANDLER_SPECS, ReconstructionContext
from .reconstruction_evidence import file_pin, origin_pin, validated_inputs
from .reconstruction_publication import PublishedCheckpoint, _reopen, _verify
from .reconstruction_registration import _register_locked
from .reconstruction_staging import (
    MAX_EXPORT_BYTES,
    VerifiedCheckpoint,
    _active,
    _check_policy,
    _transaction,
    _verify_export,
)
from .staging_files import pinned_root


@dataclass(frozen=True, slots=True)
class RecoveryResult:
    action: str
    checkpoint: dict[str, object]
    lease: OperationLease | None = None


def _expired(row: sqlite3.Row) -> bool:
    if row["status"] == "interrupted":
        if any(row[key] is not None for key in ("heartbeat_at", "lease_expires_at", "lease_owner")):
            raise OperationConflictError("interrupted operation still holds lease fields")
        return False
    if row["status"] != "running" or not (row["lease_owner"] or "").strip():
        raise OperationConflictError("operation cannot be reclaimed")
    start, end = row["heartbeat_at"], row["lease_expires_at"]
    if not isinstance(start, str) or not isinstance(end, str):
        raise OperationConflictError("missing lease timestamps")
    heartbeat = datetime.fromisoformat(start)
    expiry = datetime.fromisoformat(end)
    if (
        _format_timestamp(_utc_timestamp(heartbeat)) != start
        or _format_timestamp(_utc_timestamp(expiry)) != end
        or not heartbeat < expiry <= _utc_timestamp(None)
    ):
        raise OperationConflictError("worker lease is active or invalid")
    return True


def _reclaim(
    connection: sqlite3.Connection, row: sqlite3.Row, state: dict[str, object],
    worker_id: str, lease_seconds: int, expired: bool,
) -> tuple[OperationLease, dict[str, object]]:
    """Rebind the attempt under the writer lock, preserving existing file namespaces."""
    operation_id = row["operation_id"]
    if expired and not interrupt_expired_operation(connection, operation_id):
        raise OperationConflictError("operation lease changed")
    lease = claim_operation(
        connection, operation_id, worker_id, lease_seconds=lease_seconds, resume_validated=True
    )
    updated = dict(state, attempt_number=lease.attempt_number)
    if state["phase"] == "prepared":
        updated["staging_path"] = f".staging/{operation_id}/{lease.attempt_number}/payload.tmp"
    cursor = connection.execute(
        """UPDATE project_operation SET state_json=?
           WHERE operation_id=? AND attempt_number=? AND state_json=?
             AND status='running' AND lease_owner=? AND operation_type='artifact_reconstruction.v2'""",
        (canonical_json_bytes(updated).decode(), operation_id, row["attempt_number"] + 1,
         row["state_json"], worker_id),
    )
    if cursor.rowcount != 1:
        raise OperationConflictError("recovery claim lost its checkpoint")
    _active(connection, lease, updated)
    return lease, updated


def _completed_inputs(
    connection: sqlite3.Connection, row: sqlite3.Row, state: dict[str, object],
) -> tuple[ReconstructionContext, str]:
    """Reconcile durable registration only. Cache availability is independent."""
    if (
        row["status"] != "completed" or not row["completed_at"]
        or any(row[key] is not None for key in ("heartbeat_at", "lease_expires_at", "lease_owner"))
    ):
        raise OperationConflictError("registration and completion disagree")
    context, configuration = validated_inputs(connection, row["project_id"], state)
    outputs = connection.execute(
        """SELECT a.artifact_id,a.project_id,a.source_revision_id,a.relative_path,a.role,
                  a.media_type,a.byte_length,a.sha256,r.recipe_type,r.configuration_json,
                  r.recipe_id, d.input_artifact_id
           FROM artifact a LEFT JOIN reconstruction_recipe r ON r.output_artifact_id=a.artifact_id
           LEFT JOIN artifact_dependency d ON d.recipe_id=r.recipe_id
           WHERE a.artifact_id=? OR (a.project_id=? AND lower(replace(a.relative_path,char(92),'/'))=lower(?))""",
        (state["output_artifact_id"], row["project_id"], state["relative_path"]),
    ).fetchall()
    expected = (
        state["output_artifact_id"], context.project_id, context.source_revision_id,
        state["relative_path"], state["role"], state["media_type"], state["byte_length"],
        state["sha256"], context.recipe_type, configuration,
    )
    if (
        len(outputs) != 1 or tuple(outputs[0][:10]) != expected
        or not outputs[0][10] or outputs[0][10] == context.recipe_id or outputs[0][11] is not None
    ):
        raise OperationConflictError("conflicting registered artifact or recipe")
    return context, configuration


def _validated_operation(
    connection: sqlite3.Connection, project_id: str, operation_id: str,
) -> tuple[sqlite3.Row, dict[str, object]]:
    if not isinstance(operation_id, str) or not re.fullmatch("[0-9a-f]{32}", operation_id):
        raise ValueError("invalid operation identity")
    cursor = connection.cursor()
    cursor.row_factory = sqlite3.Row
    row = cursor.execute(
        "SELECT * FROM project_operation WHERE operation_id=? AND project_id=?",
        (operation_id, project_id),
    ).fetchone()
    if row is None or type(row["attempt_number"]) is not int or not row["started_at"]:
        raise OperationConflictError("unknown or invalid reconstruction attempt")
    state = _validate_reconstruction_checkpoint(
        json.loads(row["state_json"], object_pairs_hook=unique_object),
        operation_id=operation_id, attempt_number=row["attempt_number"],
    )
    version = state["schema_version"]
    if row["operation_type"] != f"artifact_reconstruction.v{version}" or (
        version == 1 and row["attempt_number"] != 1
    ):
        raise OperationConflictError("wrong reconstruction operation type")
    _check_policy(operation_id, state)
    return row, state


def recover_reconstruction(
    connection: sqlite3.Connection,
    project_id: str,
    operation_id: str,
    worker_id: str,
    *,
    asset_root: str | Path,
    lease_seconds: int = 60,
) -> RecoveryResult:
    """Reclaim proven work or reconcile completion. No publication, cleanup or adoption."""
    with ExitStack() as handles, _transaction(connection):
        row, state = _validated_operation(connection, project_id, operation_id)
        version, phase = state["schema_version"], state["phase"]
        if phase == "registered":
            _completed_inputs(connection, row, state)
            return RecoveryResult("already_registered", state)
        if version != 2 or row["completed_at"] is not None:
            raise OperationConflictError("incomplete operation lacks durable recovery evidence")
        expired = _expired(row)
        if connection.execute(
            """SELECT 1 FROM artifact WHERE artifact_id=? OR (project_id=? AND lower(replace(relative_path,char(92),'/'))=lower(?))""",
            (state["output_artifact_id"], project_id, state["relative_path"]),
        ).fetchone():
            raise OperationConflictError("conflicting artifact registration")

        context, configuration = validated_inputs(connection, project_id, state)
        tree = handles.enter_context(pinned_root(asset_root))
        if origin_pin(connection, operation_id, state, context, configuration, tree) != state["origin_pin"]:
            raise ValueError("reconstruction origin changed")
        name = f"{state['output_artifact_id']}.json"
        if phase != "published":
            plan = plan_reconstruction(
                connection, project_id, asset_root=tree.root.path,
                handlers=TRUSTED_HANDLER_SPECS, _target_recipe=state["recipe_id"], deep=True,
            )
            if not any(
                item.recipe_id == context.recipe_id
                and item.output_artifact_id == context.output_artifact_id
                and item.status == "ready" and not item.artifact_dependencies
                for item in plan.items
            ):
                raise OperationConflictError("original recipe is no longer ready")
            # Keep absence probes separate from the exact staged directory identity.
            probe = handles.enter_context(pinned_root(asset_root))
            if probe.identity() != tree.identity():
                raise ValueError("asset root changed")
            probe.require_absent("exports", "pass2", name)
            if phase == "prepared":
                probe.require_absent(".staging", operation_id)
                lease, updated = _reclaim(connection, row, state, worker_id, lease_seconds, expired)
                probe.require_absent("exports", "pass2", name)
                probe.require_absent(".staging", operation_id)
                return RecoveryResult("resume_staging", updated, lease)

        published = phase == "published"
        if published:
            directory = tree.exports(create=False)
            directories = tree.export_identity()
        else:
            attempt = int(state["staging_path"].split("/")[2])
            directory = tree.attempt(operation_id, attempt, create=False)
            directories = tree.identity()
            name = "payload.tmp"
            probe.require_absent(".staging", operation_id, str(attempt), "publish.tmp")

        original = (directory.path / name).lstat()
        directory.check_file(original, name)
        if not 0 < original.st_size <= MAX_EXPORT_BYTES:
            raise ValueError("invalid recovery file size")
        handle = handles.enter_context(_reopen(directory, name, publishing=False))
        info = os.fstat(handle.fileno())
        if not os.path.samestat(original, info):
            raise ValueError("recovery file changed during reopen")
        if phase == "staged":
            length = info.st_size
            digest = hashlib.sha256(handle.read(MAX_EXPORT_BYTES + 1)).hexdigest()
        else:
            length, digest = state["byte_length"], state["sha256"]
        if not 0 < length <= MAX_EXPORT_BYTES:
            raise ValueError("invalid checkpoint size")
        data = _verify(handle, info, length, digest)
        pin = file_pin(state, directories, info, digest, published=published)
        if pin != state["publication_pin" if published else "stage_pin"]:
            raise ValueError("unproven reconstruction file identity")
        _verify_export(connection, context, data)
        tree.check()
        directory.check_file(info, name)
        lease, updated = _reclaim(connection, row, state, worker_id, lease_seconds, expired)
        if published:
            result = PublishedCheckpoint(updated, context, directories, info, configuration)
            registered = _register_locked(connection, lease, result, asset_root, handles)
            return RecoveryResult("registered", registered)

        if phase == "staged":
            verified = dict(updated, phase="verified", byte_length=length, sha256=digest)
            advance_reconstruction_checkpoint(
                connection, operation_id, worker_id, updated, verified,
            )
            updated = verified
        _verify(handle, info, length, digest)
        probe.require_absent("exports", "pass2", f"{state['output_artifact_id']}.json")
        probe.require_absent(".staging", operation_id, str(attempt), "publish.tmp")
        tree.check()
        directory.check_file(info, name)
        _active(connection, lease, updated)
        return RecoveryResult(
            "resume_publication", VerifiedCheckpoint(updated, context, directories, info), lease
        )
