"""Append a published Pass 2 export and complete its operation atomically."""
from __future__ import annotations

import json
import os
import sqlite3
from contextlib import ExitStack
from pathlib import Path
from uuid import uuid4

from .hashing import canonical_json_bytes
from .operations import (
    OperationConflictError,
    OperationLease,
    advance_reconstruction_checkpoint,
    finish_operation,
)
from .reconstruction_dispatch import _unique_object
from .reconstruction_handlers import PASS2_CUT_INTERVAL_EXPORT_RECIPE_TYPE, _validated_pass2_result
from .reconstruction_publication import PublishedCheckpoint, _reopen, _verify
from .reconstruction_staging import (
    MAX_EXPORT_BYTES,
    _active,
    _prepared,
    _transaction,
    _verify_export,
)
from .staging_files import pinned_root


def _check_provenance(
    connection: sqlite3.Connection, published: PublishedCheckpoint, data: bytes,
) -> None:
    """Recheck the exact recipe validated at publication, without rerunning the handler."""
    context = published.context
    row = connection.execute(
        """SELECT r.configuration_json
           FROM reconstruction_recipe r
           JOIN artifact a ON a.artifact_id=r.output_artifact_id
           JOIN pass2_run p ON p.project_id=a.project_id AND p.pass2_run_id=?
           JOIN source_media_revision s ON s.project_id=p.project_id
                AND s.source_revision_id=p.source_revision_id
           JOIN handoff h ON h.project_id=p.project_id AND h.handoff_id=p.handoff_id
                AND h.source_revision_id=s.source_revision_id AND h.status='ready'
                AND h.semantic_hash=p.handoff_hash
           JOIN block_builder_revision b ON b.handoff_id=h.handoff_id
                AND b.block_builder_revision_id=p.block_builder_revision_id
                AND b.status='finalized' AND b.semantic_hash=p.block_builder_hash
           WHERE r.recipe_id=? AND r.recipe_type=? AND a.artifact_id=? AND a.project_id=?
             AND a.role=? AND a.media_type=? AND s.source_revision_id=?
             AND (a.source_revision_id IS NULL OR a.source_revision_id=s.source_revision_id)
             AND NOT EXISTS (SELECT 1 FROM artifact_dependency WHERE recipe_id=r.recipe_id)""",
        (context.pass2_run_id, context.recipe_id, PASS2_CUT_INTERVAL_EXPORT_RECIPE_TYPE,
         context.output_artifact_id, context.project_id, published["role"],
         published["media_type"], context.source_revision_id),
    ).fetchone()
    if row is None or row[0] != published.configuration_json:
        raise ValueError("published Pass 2 provenance or dependencies changed")
    config = json.loads(row[0], object_pairs_hook=_unique_object)
    expected = {
        "schema_version": 1,
        "database_inputs": [{
            "kind": "pass2_run", "id": context.pass2_run_id, "semantic_hash": context.result_hash,
        }],
    }
    if isinstance(config, dict) and "parameters" in config:
        expected["parameters"] = {}
    if canonical_json_bytes(config) != canonical_json_bytes(expected):
        raise ValueError("invalid registered recipe inputs")
    _validated_pass2_result(connection, context.pass2_run_id, context.result_hash)
    _verify_export(connection, context, data)


def register_reconstruction(
    connection: sqlite3.Connection,
    lease: OperationLease,
    published: PublishedCheckpoint,
    *,
    asset_root: str | Path,
) -> dict[str, object]:
    """Register a live publication once. Never adopt files, resume work or clear staging."""
    if not isinstance(published, PublishedCheckpoint):
        raise TypeError("registration requires the original publication result")
    state = json.loads(published.snapshot)
    if state != published or state["phase"] != "published":
        raise OperationConflictError("published checkpoint changed")
    context = published.context
    output_id = state["output_artifact_id"]
    length, digest = state["byte_length"], state["sha256"]

    # Keep pinned directories and the read handle open through COMMIT or ROLLBACK.
    with ExitStack() as handles, _transaction(connection):
        project, original, _ = _active(connection, lease, state)
        if connection.execute(
            """SELECT 1 FROM project_operation
               WHERE operation_id=? AND heartbeat_at=? AND lease_expires_at=?""",
            (lease.operation_id, lease.heartbeat_at, lease.lease_expires_at),
        ).fetchone() is None:
            raise OperationConflictError("registration requires the current lease")
        policy = _prepared(lease.operation_id, context.recipe_id, output_id)
        if (
            project != context.project_id or original != context.output_artifact_id
            or context.recipe_type != PASS2_CUT_INTERVAL_EXPORT_RECIPE_TYPE
            or state != dict(policy, phase="published", byte_length=length, sha256=digest)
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

        _check_provenance(connection, published, checked_bytes())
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
        finish_operation(connection, lease.operation_id, lease.worker_id, "completed")
        # The operation is still uncommitted. An edit during either service call
        # must roll back the terminal transition as well as both insertions.
        checked_bytes()
        return registered
