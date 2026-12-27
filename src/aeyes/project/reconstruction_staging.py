"""Explicit Pass 2 reconstruction through verified staging only."""
from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import stat
from collections.abc import Iterator
from contextlib import contextmanager
from fractions import Fraction
from pathlib import Path
from uuid import uuid4

from .artifact_policy import EXPORT_MEDIA, OPTIONAL_EXPORT
from .hashing import canonical_json_bytes, unique_object
from .operations import (
    OperationConflictError,
    OperationLease,
    _format_timestamp,
    _utc_timestamp,
    _validate_reconstruction_checkpoint,
    advance_reconstruction_checkpoint,
    claim_operation,
)
from .reconstruction import plan_reconstruction
from .reconstruction_dispatch import (
    TRUSTED_HANDLER_SPECS,
    ReconstructionContext,
    _dispatch,
)
from .reconstruction_evidence import file_pin, origin_pin, validated_inputs
from .reconstruction_handlers import MAX_EXPORT_BYTES, PASS2_CUT_INTERVAL_EXPORT_RECIPE_TYPE
from .staging_files import pinned_root


@contextmanager
def _transaction(connection: sqlite3.Connection) -> Iterator[None]:
    """Serialize lease checks and writes. Each phase must commit independently."""
    if connection.in_transaction:
        raise ValueError("staging requires an idle connection")
    connection.execute("BEGIN IMMEDIATE")
    try:
        yield
        connection.execute("COMMIT")
    except BaseException:
        if connection.in_transaction:
            connection.execute("ROLLBACK")
        raise


def _prepared(operation_id: str, recipe_id: str, output_id: str) -> dict[str, object]:
    return _validate_reconstruction_checkpoint({
        "schema_version": 1,
        "kind": "artifact_reconstruction",
        "phase": "prepared",
        "recipe_id": recipe_id,
        "output_artifact_id": output_id,
        "relative_path": f"exports/pass2/{output_id}.json",
        "role": OPTIONAL_EXPORT,
        "media_type": EXPORT_MEDIA,
        "byte_length": None,
        "sha256": None,
        "staging_path": f".staging/{operation_id}/1/payload.tmp",
    }, operation_id=operation_id, attempt_number=1)


def _check_policy(operation_id: str, state: dict[str, object]) -> None:
    output_id = state["output_artifact_id"]
    if not re.fullmatch("[0-9a-f]{32}", output_id):
        raise ValueError("invalid reconstruction output identity")
    policy = _prepared(operation_id, state["recipe_id"], output_id)
    if any(state[key] != policy[key] for key in ("role", "media_type", "relative_path")):
        raise ValueError("checkpoint violates output policy")
    if state["schema_version"] == 1 and state["staging_path"] != policy["staging_path"]:
        raise ValueError("unexpected initial staging path")


def prepare_reconstruction(
    connection: sqlite3.Connection,
    project_id: str,
    recipe_id: str,
    worker_id: str,
    *,
    asset_root: str | Path,
    lease_seconds: int = 60,
    recoverable: bool = False,
) -> OperationLease:
    """Queue and claim a fresh output. Opt in to durable v2 evidence with recoverable=True."""
    operation_id = uuid4().hex
    prepared = _prepared(operation_id, recipe_id, uuid4().hex)
    with pinned_root(asset_root) as tree, _transaction(connection):
        plan = plan_reconstruction(
            connection, project_id, asset_root=tree.root.path, handlers=TRUSTED_HANDLER_SPECS,
            _target_recipe=recipe_id, deep=True,
        )
        if not any(
            item.recipe_id == recipe_id and item.status == "ready"
            and item.recipe_type == PASS2_CUT_INTERVAL_EXPORT_RECIPE_TYPE
            and not item.artifact_dependencies for item in plan.items
        ):
            raise ValueError("Pass 2 recipe is not ready for staging")
        if recoverable:
            context, configuration = validated_inputs(connection, project_id, prepared)
            prepared.update(
                schema_version=2, attempt_number=1, stage_pin=None, publication_pin=None,
                origin_pin=origin_pin(
                    connection, operation_id, prepared, context, configuration, tree
                ),
            )
        connection.execute(
            """INSERT INTO project_operation(operation_id,project_id,operation_type,state_json)
               VALUES (?,?,?,?)""",
            (operation_id, project_id, f"artifact_reconstruction.v{prepared['schema_version']}",
             json.dumps(prepared)),
        )
        return claim_operation(connection, operation_id, worker_id, lease_seconds=lease_seconds)


def _active(
    connection: sqlite3.Connection,
    lease: OperationLease,
    expected: dict[str, object] | None = None,
) -> tuple[str, str, dict[str, object]]:
    """Bind the live DB lease, current attempt, recipe and fresh destination."""
    if not re.fullmatch("[0-9a-f]{32}", lease.operation_id):
        raise OperationConflictError("invalid reconstruction operation identity")
    now = _format_timestamp(_utc_timestamp(None))
    row = connection.execute(
        """SELECT project_id,state_json,operation_type FROM project_operation
           WHERE operation_id=?
             AND status='running' AND lease_owner=? AND attempt_number=?
             AND julianday(heartbeat_at)<=julianday(?) AND julianday(lease_expires_at)>julianday(?)""",
        (lease.operation_id, lease.worker_id, lease.attempt_number, now, now),
    ).fetchone()
    if row is None:
        raise OperationConflictError("staging requires a valid active worker lease")
    state = _validate_reconstruction_checkpoint(
        json.loads(row[1], object_pairs_hook=unique_object),
        operation_id=lease.operation_id, attempt_number=lease.attempt_number,
    )
    if row[2] != f"artifact_reconstruction.v{state['schema_version']}" or (
        state["schema_version"] == 1 and lease.attempt_number != 1
    ):
        raise OperationConflictError("wrong operation version or attempt")
    if (expected is None and state["phase"] != "prepared") or (
        expected is not None and expected != state
    ):
        raise OperationConflictError("unexpected reconstruction checkpoint")
    _check_policy(lease.operation_id, state)
    output_id = state["output_artifact_id"]
    recipe = connection.execute(
        """SELECT a.artifact_id FROM reconstruction_recipe r
           JOIN artifact a ON a.artifact_id=r.output_artifact_id
           WHERE r.recipe_id=? AND a.project_id=? AND r.recipe_type=?
             AND NOT EXISTS (SELECT 1 FROM artifact WHERE artifact_id=?
                             OR (project_id=? AND lower(replace(relative_path,char(92),'/'))=lower(?)))""",
        (state["recipe_id"], row[0], PASS2_CUT_INTERVAL_EXPORT_RECIPE_TYPE,
         output_id, row[0], state["relative_path"]),
    ).fetchone()
    if recipe is None:
        raise ValueError("invalid recipe or destination identity collision")
    return row[0], recipe[0], state


def _seconds(pts: int, numerator: int, denominator: int) -> dict[str, int]:
    seconds = Fraction(pts * numerator, denominator)
    return {"numerator": seconds.numerator, "denominator": seconds.denominator}


def _verify_export(
    connection: sqlite3.Connection, context: ReconstructionContext, data: bytes,
) -> None:
    """Check the exact v1 schema and every exported value independently of dispatch."""
    decoded = json.loads(data.decode("utf-8"), object_pairs_hook=unique_object)
    if not isinstance(decoded, dict) or not isinstance(decoded.get("intervals"), list):
        raise TypeError("invalid Pass 2 export schema")
    intervals = decoded.pop("intervals")
    header = {
        "schema": "aeyes.pass2-cut-intervals", "schema_version": 1,
        "project_id": context.project_id, "source_revision_id": context.source_revision_id,
        "pass2_run_id": context.pass2_run_id, "result_hash": context.result_hash,
    }
    if canonical_json_bytes(decoded) != canonical_json_bytes(header):
        raise ValueError("invalid Pass 2 export schema or provenance")
    rows = connection.execute(
        """SELECT c.ordinal,c.cut_interval_id,c.start_result_id,c.end_result_id,
                  c.start_time_num,c.end_time_num,c.time_base_num,c.time_base_den,f.stream_id
           FROM pass2_cut_interval c
           LEFT JOIN pass2_boundary_result r ON r.boundary_result_id=c.start_result_id
           LEFT JOIN canonical_frame f ON f.frame_id=r.selected_frame_id
           WHERE c.pass2_run_id=? ORDER BY c.ordinal""",
        (context.pass2_run_id,),
    )
    for item, row in zip(intervals, rows, strict=True):
        ordinal, key, start_id, end_id, start, end, num, den, stream = row
        if (
            any(type(n) is not int for n in (ordinal, start, end, num, den))
            or any(not isinstance(s, str) or not s for s in (key, start_id, end_id, stream))
            or ordinal < 0 or start >= end or num <= 0 or den <= 0
        ):
            raise ValueError("invalid Pass 2 interval record")
        expected = {
            "ordinal": ordinal, "cut_interval_id": key,
            "start_boundary_result_id": start_id, "end_boundary_result_id": end_id,
            "stream_id": stream, "start_pts": start, "end_pts": end,
            "time_base": {"numerator": num, "denominator": den},
            "start_time_seconds": _seconds(start, num, den),
            "end_time_seconds": _seconds(end, num, den),
        }
        if canonical_json_bytes(item) != canonical_json_bytes(expected):
            raise ValueError("invalid Pass 2 interval schema or content")
    if canonical_json_bytes({**header, "intervals": intervals}) + b"\n" != data:
        raise ValueError("noncanonical Pass 2 export")


class VerifiedCheckpoint(dict[str, object]):
    """A validated checkpoint plus process-local evidence. JSON alone cannot authorize publication."""

    def __init__(
        self, state: dict[str, object], context: ReconstructionContext,
        directories: tuple[tuple[Path, int, int], ...], file: os.stat_result,
    ):
        super().__init__(state)
        self.snapshot = canonical_json_bytes(state)
        self.context = context
        self.directories = directories
        self.file = file


def stage_reconstruction(
    connection: sqlite3.Connection, lease: OperationLease, *, asset_root: str | Path,
) -> VerifiedCheckpoint:
    """Generate and verify a fresh attempt. Leave the operation running and unpublished."""
    if connection.in_transaction:
        raise ValueError("staging requires an idle connection")
    project, original_id, prepared = _active(connection, lease)
    with pinned_root(asset_root) as tree:
        if prepared["schema_version"] == 2:
            context, configuration = validated_inputs(connection, project, prepared)
            if prepared["origin_pin"] != origin_pin(
                connection, lease.operation_id, prepared, context, configuration, tree
            ):
                raise ValueError("reconstruction origin changed")

        def guard() -> None:
            tree.check()
            _active(connection, lease, prepared)

        output = _dispatch(
            connection, project, prepared["recipe_id"], original_id,
            asset_root=tree.root.path, before_generation=guard,
        )
        data = output.payload
        if not isinstance(data, bytes) or not 0 < len(data) <= MAX_EXPORT_BYTES:
            raise ValueError("invalid reconstruction output size or type")
        if (output.role, output.media_type) != (prepared["role"], prepared["media_type"]):
            raise ValueError("unexpected output description")
        digest = hashlib.sha256(data).hexdigest()
        staged = dict(prepared, phase="staged")
        with _transaction(connection):
            guard()
            directory = tree.attempt(lease.operation_id, lease.attempt_number, create=True)
            guard()
            with directory.payload(create=True) as handle:
                original = os.fstat(handle.fileno())
                if not stat.S_ISREG(original.st_mode) or original.st_nlink != 1:
                    raise ValueError("invalid staging file")
                tree.check()
                directory.check_file(original)
                _active(connection, lease, prepared)
                if handle.write(data) != len(data):
                    raise OSError("short staging write")
                handle.flush()
                os.fsync(handle.fileno())
            if directory.fd is not None:
                os.fsync(directory.fd)
            tree.check()
            directory.check_file(original)
            if prepared["schema_version"] == 2:
                # Compare native handle metadata throughout. On Windows, lstat
                # and fstat can expose different timestamp fields for one file.
                with directory.payload(create=False) as reopened:
                    info = os.fstat(reopened.fileno())
                    if not os.path.samestat(original, info):
                        raise ValueError("staging identity changed before checkpoint")
                    staged["stage_pin"] = file_pin(prepared, tree.identity(), info, digest)
            advance_reconstruction_checkpoint(
                connection, lease.operation_id, lease.worker_id, prepared, staged,
            )

        with _transaction(connection):
            _active(connection, lease, staged)
            tree.check()
            directory.check_file(original)
            with directory.payload(create=False) as handle:
                info = os.fstat(handle.fileno())
                if not os.path.samestat(original, info) or info.st_size != len(data):
                    raise ValueError("staged identity or size mismatch")
                actual = handle.read(len(data) + 1)
                actual_digest = hashlib.sha256(actual).hexdigest()
                if actual_digest != digest or actual != data:
                    raise ValueError("staged content or digest mismatch")
                if staged["schema_version"] == 2 and staged["stage_pin"] != file_pin(
                    staged, tree.identity(), info, actual_digest
                ):
                    raise ValueError("staged evidence changed")
                _verify_export(connection, output.context, actual)
                # In-place edits preserve file identity. Read the handle again after
                # schema validation, which can take longer than the initial read.
                handle.seek(0)
                if handle.read(len(data) + 1) != actual:
                    raise ValueError("staged content changed during verification")
                tree.check()
                directory.check_file(original)
                final = os.fstat(handle.fileno())
                if (final.st_size, final.st_mtime_ns) != (info.st_size, info.st_mtime_ns):
                    raise ValueError("staged file changed during verification")
                verified = dict(staged, phase="verified", byte_length=len(actual), sha256=actual_digest)
                advance_reconstruction_checkpoint(
                    connection, lease.operation_id, lease.worker_id, staged, verified,
                )
        return VerifiedCheckpoint(verified, output.context, tree.identity(), info)
