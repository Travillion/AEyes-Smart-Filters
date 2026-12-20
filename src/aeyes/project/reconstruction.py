"""Read-only reconstruction planning for registered project artifacts."""
from __future__ import annotations

import hashlib
import json
import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .hashing import semantic_sha256
from .verification import _verify_artifact_path


def _query_one(
    connection: sqlite3.Connection,
    query: str,
    parameters: tuple[Any, ...] = (),
) -> sqlite3.Row | None:
    cursor = connection.cursor()
    cursor.row_factory = sqlite3.Row
    return cursor.execute(query, parameters).fetchone()


def _query_all(
    connection: sqlite3.Connection,
    query: str,
    parameters: tuple[Any, ...] = (),
) -> list[sqlite3.Row]:
    cursor = connection.cursor()
    cursor.row_factory = sqlite3.Row
    return cursor.execute(query, parameters).fetchall()


@dataclass(frozen=True, slots=True)
class RecipeHandlerSpec:
    """Capabilities declared by an explicitly registered, allowlisted handler."""

    config_version: int = 1
    required_tools: tuple[str, ...] = ()
    database_input_kinds: tuple[str, ...] = ()
    allowed_parameter_keys: tuple[str, ...] = ()
    required_parameter_keys: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ReconstructionItem:
    recipe_id: str
    output_artifact_id: str
    recipe_type: str
    status: str
    reasons: tuple[str, ...]
    artifact_dependencies: tuple[str, ...]
    database_dependencies: tuple[str, ...]
    missing_tools: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class ReconstructionPlan:
    project_id: str
    items: tuple[ReconstructionItem, ...]

    @property
    def ready_count(self) -> int:
        return sum(item.status == "ready" for item in self.items)

    @property
    def blocked_count(self) -> int:
        return sum(item.status == "blocked" for item in self.items)

    @property
    def unsupported_count(self) -> int:
        return sum(item.status == "unsupported" for item in self.items)

    @property
    def already_available_count(self) -> int:
        return sum(item.status == "already_available" for item in self.items)

    def to_dict(self) -> dict[str, Any]:
        return {
            "project_id": self.project_id,
            "summary": {
                "ready": self.ready_count,
                "blocked": self.blocked_count,
                "unsupported": self.unsupported_count,
                "already_available": self.already_available_count,
            },
            "items": [
                {
                    "recipe_id": item.recipe_id,
                    "output_artifact_id": item.output_artifact_id,
                    "recipe_type": item.recipe_type,
                    "status": item.status,
                    "reasons": list(item.reasons),
                    "artifact_dependencies": list(item.artifact_dependencies),
                    "database_dependencies": list(item.database_dependencies),
                    "missing_tools": list(item.missing_tools),
                }
                for item in self.items
            ],
        }


# Table and column names are constants, never supplied by recipe JSON.
_DATABASE_INPUT_QUERIES = {
    "source_revision": (
        """SELECT source_revision_id, project_id, file_size, sampled_fingerprint,
                  fingerprint_algorithm, full_sha256, duration_num, duration_den,
                  verification_status AS status
           FROM source_media_revision WHERE source_revision_id=? AND project_id=?""",
        "source_revision_id",
        None,
        "verified",
    ),
    "frame_set": (
        """SELECT frame_set_id AS record_id, semantic_hash, status
           FROM frame_set WHERE frame_set_id=? AND project_id=?""",
        "record_id",
        "semantic_hash",
        "sealed",
    ),
    "range_selection_revision": (
        """SELECT r.range_revision_id AS record_id, r.semantic_hash, 'ready' AS status
           FROM range_selection_revision r
           JOIN range_selection s ON s.range_selection_id=r.range_selection_id
           WHERE r.range_revision_id=? AND s.project_id=?""",
        "record_id",
        "semantic_hash",
        "ready",
    ),
    "handoff": (
        """SELECT handoff_id AS record_id, semantic_hash, status
           FROM handoff WHERE handoff_id=? AND project_id=?""",
        "record_id",
        "semantic_hash",
        "ready",
    ),
    "block_builder_revision": (
        """SELECT b.block_builder_revision_id AS record_id, b.semantic_hash, b.status
           FROM block_builder_revision b JOIN handoff h ON h.handoff_id=b.handoff_id
           WHERE b.block_builder_revision_id=? AND h.project_id=?""",
        "record_id",
        "semantic_hash",
        "finalized",
    ),
    "pass2_run": (
        """SELECT pass2_run_id AS record_id, result_hash AS semantic_hash, status
           FROM pass2_run WHERE pass2_run_id=? AND project_id=?""",
        "record_id",
        "semantic_hash",
        "completed",
    ),
}


def _record_hash(kind: str, row: sqlite3.Row) -> str | None:
    if kind == "source_revision":
        payload = {
            key: row[key]
            for key in (
                "source_revision_id", "project_id", "file_size",
                "sampled_fingerprint", "fingerprint_algorithm", "full_sha256",
                "duration_num", "duration_den",
            )
        }
        return semantic_sha256("reconstruction-input:source-revision:v1", payload)
    value = row["semantic_hash"]
    return value if isinstance(value, str) and value else None


def database_input_hash(
    connection: sqlite3.Connection,
    project_id: str,
    kind: str,
    record_id: str,
) -> str:
    """Return the current semantic pin for a supported immutable database input."""
    if not isinstance(kind, str) or kind not in _DATABASE_INPUT_QUERIES:
        raise ValueError(f"unsupported database input kind: {kind!r}")
    if not isinstance(record_id, str) or not record_id:
        raise ValueError("record_id must be a non-empty string")
    query, _, _, required_status = _DATABASE_INPUT_QUERIES[kind]
    row = _query_one(connection, query, (record_id, project_id))
    if row is None:
        raise ValueError(f"database input {kind}:{record_id} does not exist in this project")
    if row["status"] != required_status:
        raise ValueError(
            f"database input {kind}:{record_id} is {row['status']!r}, "
            f"expected {required_status!r}"
        )
    digest = _record_hash(kind, row)
    if not digest:
        raise ValueError(f"database input {kind}:{record_id} has no semantic hash")
    return digest


def _database_input_state(
    connection: sqlite3.Connection,
    project_id: str,
    item: Mapping[str, Any],
) -> tuple[bool, str]:
    kind, record_id, expected_hash = item.get("kind"), item.get("id"), item.get("semantic_hash")
    if not isinstance(kind, str) or kind not in _DATABASE_INPUT_QUERIES:
        return False, f"unsupported database input kind: {kind!r}"
    if not isinstance(record_id, str) or not record_id:
        return False, f"database input {kind!r} has no valid id"
    query, _, _, required_status = _DATABASE_INPUT_QUERIES[kind]
    row = _query_one(connection, query, (record_id, project_id))
    if row is None:
        return False, f"database input {kind}:{record_id} does not exist in this project"
    if row["status"] != required_status:
        return False, f"database input {kind}:{record_id} is {row['status']!r}, expected {required_status!r}"
    actual_hash = _record_hash(kind, row)
    if not isinstance(expected_hash, str) or not expected_hash:
        return False, f"database input {kind}:{record_id} has no pinned semantic hash"
    if actual_hash is None or actual_hash != expected_hash:
        return False, f"database input {kind}:{record_id} semantic hash does not match"
    return True, f"{kind}:{record_id}"


def _artifact_states(
    connection: sqlite3.Connection,
    project_id: str,
    asset_root: str | Path | None,
    deep: bool,
) -> dict[str, tuple[str, str]]:
    rows = _query_all(
        connection,
        """SELECT artifact_id, relative_path, byte_length, sha256, availability_status
           FROM artifact WHERE project_id=? ORDER BY artifact_id""",
        (project_id,),
    )
    states: dict[str, tuple[str, str]] = {}
    for row in rows:
        artifact_id = row["artifact_id"]
        if asset_root is None:
            state = row["availability_status"]
            if state == "unknown":
                states[artifact_id] = ("unknown", "availability is unverified; provide asset_root")
            else:
                states[artifact_id] = (state, f"using stored availability_status={state}")
            continue
        resolved, problem = _verify_artifact_path(Path(asset_root), row["relative_path"])
        if problem:
            if problem == "artifact file is missing":
                state = "missing"
            elif problem == "configured asset root is unavailable":
                state = "unavailable"
            else:
                state = "unsafe"
            states[artifact_id] = (state, problem)
            continue
        try:
            size = resolved.stat().st_size
            if row["byte_length"] is not None and size != row["byte_length"]:
                states[artifact_id] = ("corrupt", "artifact byte length differs from registry")
                continue
            if deep and row["sha256"]:
                digest = hashlib.sha256()
                with resolved.open("rb") as handle:
                    for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                        digest.update(chunk)
                if digest.hexdigest() != row["sha256"]:
                    states[artifact_id] = ("corrupt", "artifact SHA-256 differs from registry")
                    continue
            states[artifact_id] = ("available", "file exists and recorded size matches")
        except OSError as exc:
            states[artifact_id] = ("unavailable", f"artifact could not be inspected: {exc}")
    return states


def plan_reconstruction(
    connection: sqlite3.Connection,
    project_id: str,
    *,
    asset_root: str | Path | None = None,
    handlers: Mapping[str, RecipeHandlerSpec] | None = None,
    available_tools: tuple[str, ...] | set[str] = (),
    deep: bool = False,
) -> ReconstructionPlan:
    """Build a deterministic plan without writing to the database or filesystem.

    Recipe configuration v1 is an object with exactly these optional keys:
    schema_version, database_inputs, and parameters. Database input entries
    contain kind, id, and semantic_hash. Handlers are supplied by the caller;
    recipe JSON can never name Python callables, shell commands, or executables.
    """
    if not isinstance(project_id, str) or not project_id.strip():
        raise ValueError("project_id must be a non-empty string")
    handler_map = dict(handlers or {})
    tools = set(available_tools)
    project = _query_one(connection, "SELECT project_id FROM project WHERE project_id=?", (project_id,))
    if project is None:
        raise ValueError(f"unknown project_id: {project_id}")

    artifact_rows = _query_all(
        connection,
        "SELECT artifact_id FROM artifact WHERE project_id=? ORDER BY artifact_id",
        (project_id,),
    )
    artifact_ids = {row["artifact_id"] for row in artifact_rows}
    states = _artifact_states(connection, project_id, asset_root, deep)

    recipes = _query_all(
        connection,
        """SELECT r.recipe_id, r.output_artifact_id, r.recipe_type,
                  r.configuration_json
           FROM reconstruction_recipe r
           JOIN artifact a ON a.artifact_id=r.output_artifact_id
           WHERE a.project_id=? ORDER BY r.recipe_id""",
        (project_id,),
    )
    by_output: dict[str, list[sqlite3.Row]] = {}
    for recipe in recipes:
        by_output.setdefault(recipe["output_artifact_id"], []).append(recipe)
    dependencies: dict[str, tuple[str, ...]] = {}
    for recipe in recipes:
        rows = _query_all(
            connection,
            """SELECT d.input_artifact_id FROM artifact_dependency d
               WHERE d.recipe_id=? ORDER BY d.input_artifact_id""",
            (recipe["recipe_id"],),
        )
        dependencies[recipe["recipe_id"]] = tuple(row["input_artifact_id"] for row in rows)

    memo: dict[str, ReconstructionItem] = {}
    # Detect graph cycles up front so every recipe participating in one is
    # explicitly unsupported, independent of traversal order.
    graph: dict[str, set[str]] = {
        output_id: {
            input_id for recipe in candidates
            for input_id in dependencies[recipe["recipe_id"]]
        }
        for output_id, candidates in by_output.items()
    }
    cycle_outputs: set[str] = set()
    visiting_artifacts: set[str] = set()
    visited_artifacts: set[str] = set()

    def visit_artifact(artifact_id: str, trail: tuple[str, ...] = ()) -> None:
        if artifact_id in visiting_artifacts:
            cycle_outputs.update(trail[trail.index(artifact_id):])
            cycle_outputs.add(artifact_id)
            return
        if artifact_id in visited_artifacts:
            return
        visiting_artifacts.add(artifact_id)
        for dependency_id in graph.get(artifact_id, set()):
            visit_artifact(dependency_id, (*trail, artifact_id))
        visiting_artifacts.remove(artifact_id)
        visited_artifacts.add(artifact_id)

    for output_id in sorted(graph):
        visit_artifact(output_id)

    visiting: set[str] = set()

    def evaluate(recipe: sqlite3.Row) -> ReconstructionItem:
        recipe_id = recipe["recipe_id"]
        if recipe_id in memo:
            return memo[recipe_id]
        output_id, recipe_type = recipe["output_artifact_id"], recipe["recipe_type"]
        if recipe_id in visiting:
            return ReconstructionItem(
                recipe_id, output_id, recipe_type, "unsupported",
                ("reconstruction dependency cycle detected",), (), (), (),
            )
        visiting.add(recipe_id)
        reasons: list[str] = []
        artifact_inputs = dependencies[recipe_id]
        database_inputs: list[str] = []
        missing_tools: tuple[str, ...] = ()
        output_state, output_detail = states.get(output_id, ("unavailable", "output artifact is not registered"))
        status = "blocked"

        if output_state == "available":
            status = "already_available"
            reasons.append(output_detail)
        elif output_state in {"unknown", "unavailable"}:
            status = "blocked"
            reasons.append(output_detail)
        elif output_state == "unsafe":
            status = "unsupported"
            reasons.append(f"unsafe output path: {output_detail}")
        elif output_state not in {"missing", "corrupt"}:
            status = "unsupported"
            reasons.append(f"output artifact state {output_state!r} cannot be reconstructed safely")
        elif output_id in cycle_outputs:
            status = "unsupported"
            reasons.append("reconstruction dependency cycle detected")
        elif len(by_output.get(output_id, ())) > 1:
            status = "unsupported"
            reasons.append("multiple reconstruction recipes target the same output artifact")
        else:
            spec = handler_map.get(recipe_type)
            if spec is None:
                status = "unsupported"
                reasons.append(f"no allowlisted handler is registered for recipe type {recipe_type!r}")
            else:
                try:
                    config = json.loads(recipe["configuration_json"])
                except (TypeError, ValueError, json.JSONDecodeError) as exc:
                    config = None
                    status = "unsupported"
                    reasons.append(f"recipe configuration is invalid JSON: {exc}")
                if config is not None:
                    if not isinstance(config, dict):
                        status = "unsupported"
                        reasons.append("recipe configuration must be a JSON object")
                    elif set(config) - {"schema_version", "database_inputs", "parameters"}:
                        status = "unsupported"
                        reasons.append("recipe configuration contains unknown top-level keys")
                    elif (
                        type(config.get("schema_version")) is not int
                        or config.get("schema_version") != spec.config_version
                    ):
                        status = "unsupported"
                        reasons.append(
                            f"configuration schema version {config.get('schema_version')!r} "
                            f"is not supported (expected {spec.config_version})"
                        )
                    else:
                        parameters = config.get("parameters", {})
                        db_inputs = config.get("database_inputs", [])
                        if not isinstance(parameters, dict) or not isinstance(db_inputs, list):
                            status = "unsupported"
                            reasons.append("parameters must be an object and database_inputs must be an array")
                        elif set(parameters) - set(spec.allowed_parameter_keys):
                            status = "unsupported"
                            reasons.append("recipe parameters contain keys not allowed by this handler")
                        elif set(spec.required_parameter_keys) - set(parameters):
                            status = "unsupported"
                            reasons.append("recipe is missing one or more required parameters")
                        else:
                            valid_inputs = True
                            for db_input in db_inputs:
                                if not isinstance(db_input, dict) or set(db_input) != {"kind", "id", "semantic_hash"}:
                                    valid_inputs = False
                                    reasons.append("each database input must contain exactly kind, id, and semantic_hash")
                                    continue
                                if db_input.get("kind") not in spec.database_input_kinds:
                                    valid_inputs = False
                                    reasons.append(f"database input kind {db_input.get('kind')!r} is not allowed by this handler")
                                    continue
                                ok, detail = _database_input_state(connection, project_id, db_input)
                                if ok:
                                    database_inputs.append(detail)
                                else:
                                    valid_inputs = False
                                    reasons.append(detail)
                            missing_tools = tuple(sorted(set(spec.required_tools) - tools))
                            if missing_tools:
                                reasons.append("required tools are unavailable: " + ", ".join(missing_tools))

                            dependencies_ready = True
                            for input_id in artifact_inputs:
                                if input_id not in artifact_ids:
                                    dependencies_ready = False
                                    reasons.append(f"artifact dependency {input_id!r} is not registered in this project")
                                    continue
                                input_state, input_detail = states.get(input_id, ("unavailable", "unknown artifact"))
                                if input_state == "available":
                                    continue
                                candidates = by_output.get(input_id, [])
                                if len(candidates) == 1:
                                    child = evaluate(candidates[0])
                                    if child.status in {"ready", "already_available"}:
                                        continue
                                    dependencies_ready = False
                                    reasons.append(
                                        f"artifact dependency {input_id!r} cannot be supplied: {child.status}"
                                    )
                                elif len(candidates) > 1:
                                    dependencies_ready = False
                                    reasons.append(f"artifact dependency {input_id!r} has multiple reconstruction recipes")
                                else:
                                    dependencies_ready = False
                                    reasons.append(f"artifact dependency {input_id!r} is {input_state}: {input_detail}")

                            if valid_inputs and dependencies_ready and not missing_tools and status != "unsupported":
                                status = "ready"
                            elif status != "unsupported":
                                status = "blocked"

        visiting.remove(recipe_id)
        item = ReconstructionItem(
            recipe_id, output_id, recipe_type, status,
            tuple(dict.fromkeys(reasons)), artifact_inputs,
            tuple(database_inputs), missing_tools,
        )
        memo[recipe_id] = item
        return item

    items = tuple(evaluate(recipe) for recipe in recipes)
    return ReconstructionPlan(project_id, items)
