"""Append a published Pass 2 export and complete its operation atomically."""
from __future__ import annotations

import json
import os
import sqlite3
from contextlib import ExitStack
from pathlib import Path
from uuid import uuid4

from .operations import (
    OperationConflictError,
    OperationLease,
)
from .operations import _advance_reconstruction_checkpoint as advance_reconstruction_checkpoint
from .operations import _finish_operation as finish_operation
from .reconstruction_evidence import file_pin, origin_pin, validated_inputs
from .reconstruction_handlers import PASS2_CUT_INTERVAL_EXPORT_RECIPE_TYPE
from .reconstruction_publication import PublishedCheckpoint, _reopen, _verify
from .reconstruction_staging import (
    MAX_EXPORT_BYTES,
    _active,
    _transaction,
    _verify_export,
)
from .staging_files import pinned_root


def register_reconstruction(
    connection: sqlite3.Connection,
    lease: OperationLease,
    published: PublishedCheckpoint,
    *,
    asset_root: str | Path,
) -> dict[str, object]:
    """Register a live publication once. Never adopt files, resume work or clear staging."""
    # Keep pinned directories and the read handle open through COMMIT or ROLLBACK.
    with ExitStack() as handles, _transaction(connection):
        return _register_locked(connection, lease, published, asset_root, handles)


def _register_locked(
    connection: sqlite3.Connection, lease: OperationLease, published: PublishedCheckpoint,
    asset_root: str | Path, handles: ExitStack,
) -> dict[str, object]:
    """Share one immediate transaction with an explicitly validated recovery claim."""
    if not connection.in_transaction:
        raise ValueError("registration requires a transaction")
    if not isinstance(published, PublishedCheckpoint):
        raise TypeError("registration requires the original publication result")
    state = json.loads(published.snapshot)
    if state != published or state["phase"] != "published":
        raise OperationConflictError("published checkpoint changed")
    context = published.context
    output_id = state["output_artifact_id"]
    length, digest = state["byte_length"], state["sha256"]

    project, original, _ = _active(connection, lease, state)
    if connection.execute(
        """SELECT 1 FROM project_operation
           WHERE operation_id=? AND heartbeat_at=? AND lease_expires_at=?""",
        (lease.operation_id, lease.heartbeat_at, lease.lease_expires_at),
    ).fetchone() is None:
        raise OperationConflictError("registration requires the current lease")
    if (
        project != context.project_id or original != context.output_artifact_id
        or context.recipe_type != PASS2_CUT_INTERVAL_EXPORT_RECIPE_TYPE
        or state["recipe_id"] != context.recipe_id
        or not 0 < length <= MAX_EXPORT_BYTES
    ):
        raise ValueError("publication does not match operation or output policy")

    tree = handles.enter_context(pinned_root(asset_root))
    target = tree.exports(create=False)
    if tree.export_identity() != published.directories:
        raise ValueError("published directory identity changed")
    name = f"{output_id}.json"
    target.check_file(published.file, name)
    handle = handles.enter_context(_reopen(target, name, publishing=False))

    def checked_bytes() -> bytes:
        data = _verify(handle, published.file, length, digest)
        if os.fstat(handle.fileno()).st_ctime_ns != published.file.st_ctime_ns:
            raise ValueError("published file identity changed")
        tree.check()
        target.check_file(published.file, name)
        return data

    data = checked_bytes()
    current, configuration = validated_inputs(connection, project, state)
    if current != context or configuration != published.configuration_json:
        raise ValueError("published Pass 2 provenance changed")
    if state["schema_version"] == 2 and (
        state["origin_pin"] != origin_pin(
            connection, lease.operation_id, state, current, configuration, tree
        ) or state["publication_pin"] != file_pin(
            state, tree.export_identity(), published.file, digest, published=True
        )
    ):
        raise ValueError("published identity evidence changed")
    _verify_export(connection, context, data)
    _active(connection, lease, state)
    artifact = connection.execute(
        """INSERT INTO artifact(
               artifact_id,project_id,source_revision_id,role,relative_path,media_type,
               byte_length,sha256,availability_status
           ) VALUES (?,?,?,?,?,?,?,?,'available')""",
        (output_id, project, context.source_revision_id, state["role"],
         state["relative_path"], state["media_type"], length, digest),
    )
    # The operation pins the old recipe. The new recipe owns the new output.
    # Pass 2 v1 has exactly one database pin and zero artifact input edges.
    recipe = connection.execute(
        """INSERT INTO reconstruction_recipe(
               recipe_id,output_artifact_id,recipe_type,configuration_json
           ) VALUES (?,?,?,?)""",
        (uuid4().hex, output_id, context.recipe_type, published.configuration_json),
    )
    if artifact.rowcount != 1 or recipe.rowcount != 1:
        raise OperationConflictError("incomplete artifact or recipe registration")
    registered = dict(state, phase="registered")
    advance_reconstruction_checkpoint(
        connection, lease.operation_id, lease.worker_id, state, registered,
    )
    finish_operation(connection, lease.operation_id, lease.worker_id, "completed",
                     attempt_number=lease.attempt_number)
    # The operation is still uncommitted. An edit during either service call
    # must roll back the terminal transition as well as both insertions.
    checked_bytes()
    return registered
