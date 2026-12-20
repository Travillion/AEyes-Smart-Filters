"""Durable v2 evidence. Always compare with fresh observations under a writer lock."""
from __future__ import annotations

import json
import os
import sqlite3
from pathlib import Path

from .artifact_policy import EXPORT_MEDIA, OPTIONAL_EXPORT
from .hashing import canonical_json_bytes, semantic_sha256, unique_object
from .reconstruction import database_input_hash
from .reconstruction_dispatch import ReconstructionContext
from .reconstruction_handlers import PASS2_CUT_INTERVAL_EXPORT_RECIPE_TYPE, _validated_pass2_result
from .staging_files import StagingTree


def validate_builtin(connection, project_id, recipe_id, recipe_type):
    """Check trusted handler eligibility without generating output or taking a lease."""
    if recipe_type == PASS2_CUT_INTERVAL_EXPORT_RECIPE_TYPE:
        return validated_inputs(connection, project_id, {
            "recipe_id": recipe_id, "role": OPTIONAL_EXPORT, "media_type": EXPORT_MEDIA,
        })
    return None


def validated_inputs(
    connection: sqlite3.Connection, project_id: str, state: dict[str, object],
) -> tuple[ReconstructionContext, str]:
    """Resolve the immutable recipe and its exact completed run without generating bytes."""
    recipe = connection.execute(
        """SELECT a.artifact_id, a.source_revision_id, r.configuration_json
           FROM reconstruction_recipe r JOIN artifact a ON a.artifact_id=r.output_artifact_id
           WHERE r.recipe_id=? AND r.recipe_type=? AND a.project_id=?
             AND a.role=? AND a.media_type=?
             AND NOT EXISTS (SELECT 1 FROM artifact_dependency WHERE recipe_id=r.recipe_id)""",
        (state["recipe_id"], PASS2_CUT_INTERVAL_EXPORT_RECIPE_TYPE, project_id,
         state["role"], state["media_type"]),
    ).fetchone()
    if recipe is None:
        raise ValueError("published Pass 2 provenance, role, media type or artifact dependencies changed")
    config = json.loads(recipe[2], object_pairs_hook=unique_object)
    inputs = config.get("database_inputs") if isinstance(config, dict) else None
    if not isinstance(inputs, list) or len(inputs) != 1 or not isinstance(inputs[0], dict):
        raise ValueError("expected exactly one Pass 2 run")
    run_id = inputs[0].get("id")
    if not isinstance(run_id, str) or not run_id.strip():
        raise ValueError("invalid Pass 2 run identity")
    pin = database_input_hash(connection, project_id, "pass2_run", run_id)
    expected = {
        "schema_version": 1,
        "database_inputs": [{"kind": "pass2_run", "id": run_id, "semantic_hash": pin}],
    }
    if "parameters" in config:
        expected["parameters"] = {}
    if canonical_json_bytes(config) != canonical_json_bytes(expected):
        raise ValueError("invalid registered recipe inputs or changed result hash")
    row = connection.execute(
        """SELECT p.source_revision_id FROM pass2_run p
           JOIN source_media_revision s ON s.project_id=p.project_id
                AND s.source_revision_id=p.source_revision_id
           JOIN handoff h ON h.project_id=p.project_id AND h.handoff_id=p.handoff_id
                AND h.source_revision_id=s.source_revision_id AND h.status='ready'
                AND h.semantic_hash=p.handoff_hash
           JOIN block_builder_revision b ON b.handoff_id=h.handoff_id
                AND b.block_builder_revision_id=p.block_builder_revision_id
                AND b.status='finalized' AND b.semantic_hash=p.block_builder_hash
           WHERE p.project_id=? AND p.pass2_run_id=?""",
        (project_id, run_id),
    ).fetchone()
    if row is None or recipe[1] not in (None, row[0]):
        raise ValueError("invalid Pass 2 source revision, Handoff or Block Builder provenance")
    _validated_pass2_result(connection, run_id, pin)
    context = ReconstructionContext(
        project_id, state["recipe_id"], recipe[0], PASS2_CUT_INTERVAL_EXPORT_RECIPE_TYPE,
        row[0], run_id, pin,
    )
    return context, recipe[2]


def _chain(directories: tuple[tuple[Path, int, int], ...]) -> list[tuple[str, int, int]]:
    return [(str(path), device, inode) for path, device, inode in directories]


def origin_pin(
    connection: sqlite3.Connection, operation_id: str, state: dict[str, object],
    context: ReconstructionContext, configuration: str, tree: StagingTree,
) -> str:
    source = database_input_hash(
        connection, context.project_id, "source_revision", context.source_revision_id
    )
    root = tuple(item for item in tree.identity() if tree.root.path.is_relative_to(item[0]))
    return semantic_sha256("reconstruction-origin:v2", [
        operation_id, state["output_artifact_id"], context.project_id, context.recipe_id,
        context.recipe_type, context.output_artifact_id, context.source_revision_id, source,
        context.pass2_run_id, context.result_hash, configuration, _chain(root),
    ])


def file_pin(
    state: dict[str, object], directories: tuple[tuple[Path, int, int], ...],
    info: os.stat_result, digest: str, *, published: bool = False,
) -> str:
    # POSIX ctime detects inode reuse or metadata changes. Windows Python 3.12
    # reports native creation time here. Last-write time can settle on close.
    if not info.st_ino or info.st_nlink != 1 or info.st_ctime_ns <= 0:
        raise ValueError("insufficient native file identity")
    return semantic_sha256("reconstruction-publication:v2" if published else "reconstruction-stage:v2", [
        state["origin_pin"], state["staging_path"],
        [state["stage_pin"], state["relative_path"]] if published else None,
        _chain(directories), info.st_dev, info.st_ino, info.st_ctime_ns, info.st_size, digest,
    ])
