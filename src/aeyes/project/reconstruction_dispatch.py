"""Explicit, in-memory reconstruction. No operation or publication authority."""
from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType

from .reconstruction import RecipeHandlerSpec, database_input_hash, plan_reconstruction
from .reconstruction_handlers import (
    PASS2_CUT_INTERVAL_EXPORT_HANDLER_SPEC,
    PASS2_CUT_INTERVAL_EXPORT_RECIPE_TYPE,
    build_pass2_cut_interval_export,
)


@dataclass(frozen=True, slots=True)
class ReconstructionContext:
    project_id: str
    recipe_id: str
    output_artifact_id: str
    recipe_type: str
    source_revision_id: str
    pass2_run_id: str
    result_hash: str


@dataclass(frozen=True, slots=True)
class ReconstructionOutput:
    context: ReconstructionContext
    role: str
    media_type: str
    payload: bytes


@dataclass(frozen=True, slots=True)
class _Handler:
    spec: RecipeHandlerSpec
    role: str
    media_type: str
    build: Callable[[sqlite3.Connection, ReconstructionContext], bytes]


def _export(connection: sqlite3.Connection, context: ReconstructionContext) -> bytes:
    return build_pass2_cut_interval_export(connection, context.pass2_run_id, context.result_hash)


_HANDLERS = MappingProxyType({
    PASS2_CUT_INTERVAL_EXPORT_RECIPE_TYPE: _Handler(
        PASS2_CUT_INTERVAL_EXPORT_HANDLER_SPEC,
        "pass2.cut_intervals.export",
        "application/json",
        _export,
    ),
})
TRUSTED_HANDLER_SPECS = MappingProxyType({key: value.spec for key, value in _HANDLERS.items()})


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate recipe configuration key")
    return result


def build_reconstruction_output(
    connection: sqlite3.Connection,
    project_id: str,
    recipe_id: str,
    output_artifact_id: str,
    *,
    asset_root: str | Path,
) -> ReconstructionOutput:
    """Replan and generate one export from a fresh, consistent SQLite snapshot."""
    return _dispatch(connection, project_id, recipe_id, output_artifact_id, asset_root=asset_root)


def _dispatch(
    connection: sqlite3.Connection,
    project_id: str,
    recipe_id: str,
    output_artifact_id: str,
    *,
    asset_root: str | Path,
    before_generation: Callable[[], None] | None = None,
) -> ReconstructionOutput:
    if connection.in_transaction:
        raise ValueError("reconstruction requires a fresh transaction")
    if not isinstance(asset_root, (str, Path)) or not str(asset_root).strip():
        raise ValueError("asset_root is required")
    if any(not isinstance(key, str) or not key.strip() for key in (recipe_id, output_artifact_id)):
        raise ValueError("recipe and output IDs are required")

    connection.execute("BEGIN IMMEDIATE" if before_generation else "BEGIN")
    try:
        return _dispatch_in_transaction(
            connection, project_id, recipe_id, output_artifact_id,
            asset_root=asset_root, before_generation=before_generation,
        )
    finally:
        connection.execute("ROLLBACK")


def _dispatch_in_transaction(
    connection: sqlite3.Connection,
    project_id: str,
    recipe_id: str,
    output_artifact_id: str,
    *,
    asset_root: str | Path,
    before_generation: Callable[[], None] | None,
) -> ReconstructionOutput:
    """Share the publisher's locked snapshot through validation and publication."""
    if not connection.in_transaction:
        raise ValueError("dispatch requires an active transaction")
    plan = plan_reconstruction(
        connection, project_id, asset_root=asset_root, handlers=TRUSTED_HANDLER_SPECS, deep=True
    )
    item = next((item for item in plan.items if item.recipe_id == recipe_id), None)
    if item is None or item.output_artifact_id != output_artifact_id:
        raise ValueError("recipe and output do not match this project")
    handler = _HANDLERS.get(item.recipe_type)
    if handler is None:
        raise ValueError("unregistered reconstruction handler")
    if item.status != "ready":
        raise ValueError("recipe is not ready: " + ", ".join(item.reasons))
    if item.artifact_dependencies:
        raise ValueError("Pass 2 export does not accept artifact dependencies")

    cursor = connection.cursor()
    cursor.row_factory = sqlite3.Row
    row = cursor.execute(
        """SELECT r.configuration_json, a.role, a.media_type, a.source_revision_id
           FROM reconstruction_recipe r JOIN artifact a ON a.artifact_id=r.output_artifact_id
           WHERE r.recipe_id=? AND a.artifact_id=? AND a.project_id=?""",
        (recipe_id, output_artifact_id, project_id),
    ).fetchone()
    if (row["role"], row["media_type"]) != (handler.role, handler.media_type):
        raise ValueError("output role or media type does not match handler")

    # The planner checked v1 keys, types and parameters in this same snapshot.
    config = json.loads(row["configuration_json"], object_pairs_hook=_unique_object)
    inputs = config.get("database_inputs", [])
    if len(inputs) != 1 or inputs[0]["kind"] != "pass2_run":
        raise ValueError("expected exactly one Pass 2 run")
    run_id = inputs[0]["id"]
    pin = database_input_hash(connection, project_id, "pass2_run", run_id)
    if pin != inputs[0]["semantic_hash"]:
        raise ValueError("Pass 2 pin changed")
    run = cursor.execute(
        """SELECT p.source_revision_id FROM pass2_run p
           JOIN source_media_revision s ON s.source_revision_id=p.source_revision_id
                AND s.project_id=p.project_id
           JOIN handoff h ON h.handoff_id=p.handoff_id AND h.project_id=p.project_id
                AND h.source_revision_id=p.source_revision_id AND h.semantic_hash=p.handoff_hash
           WHERE p.pass2_run_id=? AND p.project_id=?""",
        (run_id, project_id),
    ).fetchone()
    if run is None or row["source_revision_id"] not in (None, run["source_revision_id"]):
        raise ValueError("Pass 2 source revision or Handoff mismatch")
    context = ReconstructionContext(
        project_id, recipe_id, output_artifact_id, item.recipe_type,
        run["source_revision_id"], run_id, pin,
    )
    if before_generation is not None:
        before_generation()
    return ReconstructionOutput(
        context, handler.role, handler.media_type, handler.build(connection, context)
    )
