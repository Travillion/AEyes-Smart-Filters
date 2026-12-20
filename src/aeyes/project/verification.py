"""Read-only structural and semantic verification for .aeyes project databases."""
from __future__ import annotations

import hashlib
import json
import sqlite3
import stat
from dataclasses import asdict, dataclass
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any

from .database import SCHEMA_VERSION
from .editorial import validate_editorial_chain
from .fingerprint import SourceChangedError, fingerprint_file
from .semantics import (
    block_builder_hash,
    frame_set_hash,
    handoff_hash,
    pass2_config_hash,
    pass2_result_hash,
    range_selection_hash,
)


@dataclass(frozen=True, slots=True)
class VerificationFinding:
    code: str
    severity: str
    subject_type: str
    subject_id: str
    message: str
    expected: Any = None
    actual: Any = None
    profile_dependent: bool = False


@dataclass(frozen=True, slots=True)
class VerificationReport:
    profile: str
    findings: tuple[VerificationFinding, ...]

    @property
    def ok(self) -> bool:
        return not any(item.severity == "error" for item in self.findings)

    def to_dict(self) -> dict[str, Any]:
        return {
            "profile": self.profile,
            "ok": self.ok,
            "findings": [asdict(item) for item in self.findings],
        }


_REQUIRED_TABLES = {
    "schema_migration", "project", "source_media_revision", "source_media_location",
    "video_stream", "canonical_frame", "artifact", "frame_acquisition", "frame_set",
    "frame_set_member", "taxonomy", "taxonomy_revision", "taxonomy_category",
    "taxonomy_subcategory", "dsa_target", "dsa_target_revision", "pass1_scan_profile",
    "pass1_scan_profile_revision", "project_operation", "dsa_request", "pass1_scan",
    "model_run", "model_invocation", "invocation_frame", "model_assessment",
    "run_frame_coverage", "review_scope", "human_assessment", "range_selection",
    "range_selection_revision", "range_selection_entry", "handoff", "handoff_frame",
    "handoff_frame_range", "block_builder_revision", "block_builder_decision",
    "pass2_run", "pass2_boundary_task", "pass2_boundary_result", "pass2_cut_interval",
    "reconstruction_recipe", "artifact_dependency",
}
_REQUIRED_TRIGGERS = {
    "dsa_request_identity_guard",
    "dsa_request_status_guard",
    "dsa_request_delete_guard",
    "pass1_scan_identity_guard",
    "pass1_scan_status_guard",
    "pass1_scan_delete_guard",
    "model_run_parent_status_sync",
    "project_operation_insert_state_guard",
    "project_operation_identity_guard",
    "project_operation_transition_guard",
    "project_operation_lease_guard",
    "project_operation_immutable_delete",
    "model_run_insert_state_guard",
    "model_run_identity_guard",
    "model_run_transition_guard",
    "model_run_completion_guard",
    "model_run_completed_at_guard",
    "model_run_immutable_delete",
    "model_invocation_insert_state_guard",
    "model_invocation_transition_guard",
    "model_invocation_immutable_delete",
    "invocation_frame_transition_guard",
    "invocation_frame_immutable_delete",
    "run_coverage_transition_guard",
    "run_coverage_immutable_delete",
    "project_operation_terminal_update_guard",
    "model_run_terminal_update_guard",
    "frame_set_sealed_update_guard",
    "frame_set_sealed_delete_guard",
    "frame_acquisition_update_guard",
    "frame_acquisition_delete_guard",
    "schema_migration_immutable_update_guard",
    "schema_migration_immutable_delete_guard",
    "video_stream_immutable_update_guard",
    "video_stream_immutable_delete_guard",
    "canonical_frame_immutable_update_guard",
    "canonical_frame_immutable_delete_guard",
    "taxonomy_revision_immutable_update_guard",
    "taxonomy_revision_immutable_delete_guard",
    "taxonomy_category_immutable_update_guard",
    "taxonomy_category_immutable_delete_guard",
    "taxonomy_subcategory_immutable_update_guard",
    "taxonomy_subcategory_immutable_delete_guard",
    "dsa_target_revision_immutable_update_guard",
    "dsa_target_revision_immutable_delete_guard",
    "pass1_scan_profile_revision_immutable_update_guard",
    "pass1_scan_profile_revision_immutable_delete_guard",
    "review_scope_immutable_update_guard",
    "review_scope_immutable_delete_guard",
    "model_assessment_immutable_update_guard",
    "model_assessment_immutable_delete_guard",
    "human_assessment_immutable_update_guard",
    "human_assessment_immutable_delete_guard",
    "range_selection_revision_immutable_update_guard",
    "range_selection_revision_immutable_delete_guard",
    "range_selection_entry_immutable_update_guard",
    "range_selection_entry_immutable_delete_guard",
    "pass2_boundary_result_immutable_update_guard",
    "pass2_boundary_result_immutable_delete_guard",
    "pass2_cut_interval_immutable_update_guard",
    "pass2_cut_interval_immutable_delete_guard",
    "reconstruction_recipe_immutable_update_guard",
    "reconstruction_recipe_immutable_delete_guard",
    "artifact_dependency_immutable_update_guard",
    "artifact_dependency_immutable_delete_guard",
    "source_revision_identity_guard",
    "source_revision_active_status_guard",
    "source_revision_delete_guard",
    "source_location_identity_guard",
    "source_location_delete_guard",
    "artifact_identity_guard",
    "artifact_delete_guard",
    "project_active_source_verified_insert",
    "source_revision_supersession_guard",
    "frame_set_member_draft_insert",
    "frame_set_member_draft_update",
    "frame_set_member_draft_delete",
    "frame_set_seal_validate",
    "invocation_frame_acquisition_guard",
    "invocation_frame_assessed_requires_acquisition",
    "model_assessment_requires_assessed_frame",
    "completed_coverage_guard",
    "completed_coverage_update_guard",
    "review_scope_insert_guard",
    "human_assessment_scope_project_guard",
    "human_assessment_supersession_guard",
    "handoff_ready_validate",
    "handoff_frame_ready_insert",
    "handoff_range_ready_insert",
    "block_builder_finalize_validate",
    "block_builder_decision_frame_guard",
    "canonical_frame_stream_ownership_guard",
    "canonical_frame_stream_ownership_update_guard",
    "frame_acquisition_identity_guard",
    "frame_set_member_ownership_guard",
    "dsa_target_revision_ownership_guard",
    "pass1_profile_taxonomy_guard",
    "model_run_workflow_definition_guard",
    "dsa_request_frame_set_guard",
    "model_run_input_frame_set_guard",
    "model_assessment_shape_guard",
    "run_coverage_input_guard",
    "run_coverage_input_update_guard",
    "source_location_current_verified_guard",
    "source_location_current_verified_update_guard",
    "ready_handoff_immutable_update",
    "ready_handoff_immutable_delete",
    "handoff_frame_ready_update",
    "handoff_frame_ready_delete",
    "handoff_range_ready_update",
    "handoff_range_ready_delete",
    "finalized_block_builder_immutable_update",
    "finalized_block_builder_immutable_delete",
    "finalized_decision_immutable_update",
    "finalized_decision_immutable_delete",
    "handoff_frame_acquisition_guard",
    "handoff_frame_range_guard",
    "handoff_frame_range_update_guard",
    "pass2_run_input_guard",
    "pass2_boundary_task_frame_guard",
    "pass2_boundary_result_invocation_guard",
    "pass2_cut_interval_guard",
    "artifact_source_project_guard",
    "frame_acquisition_artifact_project_guard",
    "dsa_request_scope_project_guard",
    "pass1_scan_scope_project_guard",
    "model_run_definition_project_guard",
    "pass2_run_insert_state_guard",
    "pass2_run_identity_guard",
    "pass2_run_transition_guard",
    "pass2_run_completion_guard",
    "pass2_run_timestamp_guard",
    "pass2_run_terminal_update_guard",
    "pass2_run_immutable_delete",
    "pass2_boundary_task_insert_guard",
    "pass2_boundary_task_identity_guard",
    "pass2_boundary_task_delete_guard",
    "pass2_boundary_task_status_guard",
    "pass2_boundary_result_method_guard",
    "pass2_boundary_result_resolves_task",
    "project_operation_started_at_guard",
    "pass2_run_started_at_guard",
    "artifact_dependency_cycle_guard",
}

_REQUIRED_INDEXES = {
    "one_current_source_location",
    "one_source_location_per_path",
    "one_dsa_assessment_per_invocation_frame",
    "one_pass1_finding_per_tuple",
    "one_root_human_assessment",
    "one_human_successor",
}

_REQUIRED_COLUMNS = {
    "project": {"project_id", "format_version", "name", "settings_json", "status", "active_source_revision_id"},
    "source_media_revision": {
        "source_revision_id", "project_id", "revision_number", "original_path",
        "file_size", "sampled_fingerprint", "fingerprint_algorithm", "full_sha256",
        "verification_status", "supersedes_revision_id",
    },
    "artifact": {
        "artifact_id", "project_id", "source_revision_id", "role", "relative_path",
        "media_type", "byte_length", "sha256", "availability_status", "retention_class",
    },
    "frame_acquisition": {
        "acquisition_id", "frame_id", "source_revision_id", "status", "artifact_id",
    },
    "model_run": {
        "model_run_id", "project_id", "source_revision_id", "workflow_type",
        "input_frame_set_id", "status", "configuration_json",
    },
    "model_invocation": {
        "invocation_id", "model_run_id", "attempt_number", "status", "request_json",
        "response_text", "error_text",
    },
    "invocation_frame": {
        "invocation_frame_id", "invocation_id", "frame_id", "processing_status",
        "acquisition_id",
    },
    "model_assessment": {
        "assessment_id", "invocation_frame_id", "assessment_type", "visible",
        "category_id", "subcategory_id",
    },
    "run_frame_coverage": {
        "coverage_id", "model_run_id", "frame_id", "status", "invocation_frame_id",
    },
    "project_operation": {
        "operation_id", "project_id", "operation_type", "status", "state_json",
        "attempt_number", "lease_owner", "lease_expires_at",
    },
    "reconstruction_recipe": {
        "recipe_id", "output_artifact_id", "recipe_type", "configuration_json",
    },
    "artifact_dependency": {"recipe_id", "input_artifact_id"},
}

_SEVERITY_ORDER = {"error": 0, "warning": 1, "info": 2}


def _finding(
    findings: list[VerificationFinding],
    code: str,
    severity: str,
    subject_type: str,
    subject_id: str,
    message: str,
    expected: Any = None,
    actual: Any = None,
    profile_dependent: bool = False,
) -> None:
    findings.append(VerificationFinding(
        code, severity, subject_type, str(subject_id), message,
        expected, actual, profile_dependent,
    ))


def _rows(connection: sqlite3.Connection, query: str, params: tuple[Any, ...] = ()) -> list[sqlite3.Row]:
    cursor = connection.cursor()
    cursor.row_factory = sqlite3.Row
    return cursor.execute(query, params).fetchall()


def _check_response(connection, attempt):
    items = json.loads(attempt["response_text"])["frame_assessments"]
    frames = _rows(connection, """
        SELECT * FROM invocation_frame WHERE invocation_id=?
    """, (attempt["invocation_id"],))
    if not isinstance(items, list) or not frames or len(items) != len(frames):
        raise ValueError("frame count")
    targets = {item["frame_id"]: item for item in items}
    if len(targets) != len(frames):
        raise ValueError("duplicate target")
    for frame in frames:
        item = targets[frame["frame_id"]]
        rows = _rows(connection, """
            SELECT a.*, c.name FROM model_assessment a LEFT JOIN taxonomy_category c USING(category_id)
            WHERE a.invocation_frame_id=?
        """, (frame["invocation_frame_id"],))
        if frame["processing_status"] != "assessed" or any(
            r["assessment_type"] != attempt["workflow_type"] for r in rows
        ):
            raise ValueError("workflow or assessment state")
        if attempt["workflow_type"] == "dsa":
            if len(rows) != 1 or item["visible"] is not bool(rows[0]["visible"]):
                raise ValueError("visibility")
        else:
            categories = item["category_assessments"]
            if (not isinstance(categories, list)
                    or any(c["assessment"] not in ("qualifying", "suspicious") for c in categories)
                    or sorted(c["category"] for c in categories) != sorted(r["name"] for r in rows)):
                raise ValueError("taxonomy findings")


def _verify_artifact_path(
    root: Path,
    relative_path: str,
) -> tuple[Path | None, str | None]:
    if not relative_path or not relative_path.strip():
        return None, "artifact path is empty"
    windows = PureWindowsPath(relative_path)
    posix = PurePosixPath(relative_path.replace("\\", "/"))
    if windows.is_absolute() or windows.drive or posix.is_absolute():
        return None, "absolute, drive-qualified, or UNC artifact paths are forbidden"
    if any(part in {"", ".", ".."} for part in posix.parts):
        return None, "artifact path contains an unsafe path component"

    try:
        resolved_root = root.resolve(strict=True)
    except OSError:
        return None, "configured asset root is unavailable"
    candidate = root.joinpath(*posix.parts)
    current = root
    for part in posix.parts:
        current = current / part
        if current.is_symlink():
            return None, "artifact path traverses a symbolic link"
        try:
            attributes = current.stat(follow_symlinks=False).st_file_attributes
        except (AttributeError, OSError):
            attributes = 0
        reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
        if attributes & reparse_flag:
            return None, "artifact path traverses a reparse point"
    try:
        resolved = candidate.resolve(strict=True)
        resolved.relative_to(resolved_root)
    except FileNotFoundError:
        return None, "artifact file is missing"
    except (OSError, ValueError):
        return None, "artifact path escapes the configured asset root"
    if not resolved.is_file():
        return None, "artifact path is not a regular file"
    return resolved, None


def verify_database(
    connection: sqlite3.Connection,
    *,
    profile: str = "standard",
    asset_root: str | Path | None = None,
) -> VerificationReport:
    """Inspect database and available files without modifying any persisted state."""
    if profile not in {"standard", "deep"}:
        raise ValueError("profile must be 'standard' or 'deep'")
    findings: list[VerificationFinding] = []

    try:
        integrity = [row[0] for row in _rows(connection, "PRAGMA integrity_check")]
        if integrity != ["ok"]:
            _finding(findings, "DB_INTEGRITY_CHECK_FAILED", "error", "database", "main",
                     "SQLite integrity check reported problems", "ok", integrity)
    except sqlite3.DatabaseError as exc:
        _finding(findings, "DB_INTEGRITY_CHECK_FAILED", "error", "database", "main", str(exc))

    try:
        fk_rows = _rows(connection, "PRAGMA foreign_key_check")
        for row in fk_rows:
            _finding(findings, "DB_FOREIGN_KEY_VIOLATION", "error", "database",
                     str(row[0]), "Foreign-key violation", "no violations", tuple(row))
    except sqlite3.DatabaseError as exc:
        _finding(findings, "DB_FOREIGN_KEY_CHECK_FAILED", "error", "database", "main", str(exc))

    tables: set[str] = set()
    try:
        table_rows = _rows(
            connection,
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'",
        )
        tables = {row[0] for row in table_rows}
        for missing in sorted(_REQUIRED_TABLES - tables):
            _finding(findings, "SCHEMA_TABLE_MISSING", "error", "schema", missing,
                     "Required schema table is missing")
        if "schema_migration" in tables:
            versions = [row[0] for row in _rows(
                connection, "SELECT version FROM schema_migration ORDER BY version"
            )]
            if versions != [SCHEMA_VERSION]:
                _finding(findings, "SCHEMA_VERSION_UNSUPPORTED", "error", "schema", "migration",
                         "Migration history does not match this verifier",
                         [SCHEMA_VERSION], versions)

        trigger_rows = _rows(
            connection, "SELECT name FROM sqlite_master WHERE type='trigger'"
        )
        present_triggers = {row["name"] for row in trigger_rows}
        for missing in sorted(_REQUIRED_TRIGGERS - present_triggers):
            _finding(findings, "SCHEMA_TRIGGER_MISSING", "error", "schema", missing,
                     "Required integrity trigger is missing")

        index_rows = _rows(
            connection,
            "SELECT name FROM sqlite_master WHERE type='index' AND sql IS NOT NULL",
        )
        present_indexes = {row["name"] for row in index_rows}
        for missing in sorted(_REQUIRED_INDEXES - present_indexes):
            _finding(findings, "SCHEMA_INDEX_MISSING", "error", "schema", missing,
                     "Required explicit index is missing")

        for table, required_columns in sorted(_REQUIRED_COLUMNS.items()):
            if table not in tables:
                continue
            column_rows = _rows(connection, f"PRAGMA table_info({table})")
            present_columns = {row["name"] for row in column_rows}
            for missing in sorted(required_columns - present_columns):
                _finding(findings, "SCHEMA_COLUMN_MISSING", "error", "schema",
                         f"{table}.{missing}",
                         "Required schema column is missing")
    except sqlite3.DatabaseError as exc:
        _finding(findings, "SCHEMA_INSPECTION_FAILED", "error", "schema", "main", str(exc))

    if "frame_set" in tables and "frame_set_member" in tables and "canonical_frame" in tables:
        for fs in _rows(connection, "SELECT * FROM frame_set WHERE status='sealed'"):
            members = _rows(
                connection,
                """SELECT m.ordinal, f.stream_id, f.pts
                   FROM frame_set_member m JOIN canonical_frame f ON f.frame_id=m.frame_id
                   WHERE m.frame_set_id=? ORDER BY m.ordinal""",
                (fs["frame_set_id"],),
            )
            if len(members) != fs["member_count"]:
                _finding(findings, "FRAME_SET_COUNT_MISMATCH", "error", "frame_set",
                         fs["frame_set_id"], "Sealed frame-set member count differs",
                         fs["member_count"], len(members))
                continue
            try:
                actual_hash = frame_set_hash(
                    fs["project_id"], fs["source_revision_id"], fs["purpose"],
                    [dict(row) for row in members],
                )
            except (TypeError, ValueError) as exc:
                _finding(findings, "FRAME_SET_HASH_INPUT_INVALID", "error", "frame_set",
                         fs["frame_set_id"], str(exc))
            else:
                if actual_hash != fs["semantic_hash"]:
                    _finding(findings, "FRAME_SET_HASH_MISMATCH", "error", "frame_set",
                             fs["frame_set_id"], "Sealed frame-set semantic hash differs",
                             fs["semantic_hash"], actual_hash)


    range_hashes: dict[str, str] = {}
    if {"range_selection", "range_selection_revision", "range_selection_entry", "canonical_frame"} <= tables:
        for revision in _rows(
            connection,
            """SELECT rr.*, rs.project_id, rs.source_revision_id
               FROM range_selection_revision rr
               JOIN range_selection rs ON rs.range_selection_id=rr.range_selection_id""",
        ):
            entries = _rows(
                connection,
                """SELECT e.ordinal, e.stream_id, e.start_frame_id, e.end_frame_id,
                          e.leading_padding, e.trailing_padding
                   FROM range_selection_entry e
                   WHERE e.range_revision_id=? ORDER BY e.ordinal""",
                (revision["range_revision_id"],),
            )
            try:
                actual_hash = range_selection_hash(
                    revision["project_id"], revision["source_revision_id"],
                    revision["selection_semantics_version"], [dict(row) for row in entries],
                )
                range_hashes[revision["range_revision_id"]] = revision["semantic_hash"]
            except (TypeError, ValueError) as exc:
                _finding(findings, "RANGE_HASH_INPUT_INVALID", "error", "range_revision",
                         revision["range_revision_id"], str(exc))
            else:
                if actual_hash != revision["semantic_hash"]:
                    _finding(findings, "RANGE_HASH_MISMATCH", "error", "range_revision",
                             revision["range_revision_id"], "Range-selection semantic hash differs",
                             revision["semantic_hash"], actual_hash)

    if {"handoff", "handoff_frame", "handoff_frame_range", "canonical_frame"} <= tables:
        for handoff in _rows(connection, "SELECT * FROM handoff WHERE status='ready'"):
            frames = _rows(
                connection,
                """SELECT hf.ordinal, hf.frame_id, f.stream_id, f.pts, hf.origin_type
                   FROM handoff_frame hf JOIN canonical_frame f ON f.frame_id=hf.frame_id
                   WHERE hf.handoff_id=? ORDER BY hf.ordinal""",
                (handoff["handoff_id"],),
            )
            normalized_frames = []
            for frame in frames:
                associations = _rows(
                    connection,
                    """SELECT hfr.range_entry_id
                       FROM handoff_frame_range hfr
                       JOIN range_selection_entry e ON e.range_entry_id=hfr.range_entry_id
                       WHERE hfr.handoff_id=? AND hfr.frame_id=?
                       ORDER BY e.ordinal""",
                    (handoff["handoff_id"], frame["frame_id"]),
                )
                normalized_frames.append({
                    **dict(frame),
                    "range_entry_ids": [row["range_entry_id"] for row in associations],
                })
            try:
                actual_hash = handoff_hash(
                    handoff["project_id"], handoff["source_revision_id"],
                    range_hashes.get(handoff["range_revision_id"], ""),
                    normalized_frames,
                )
            except (TypeError, ValueError) as exc:
                _finding(findings, "HANDOFF_HASH_INPUT_INVALID", "error", "handoff",
                         handoff["handoff_id"], str(exc))
            else:
                if actual_hash != handoff["semantic_hash"]:
                    _finding(findings, "HANDOFF_HASH_MISMATCH", "error", "handoff",
                             handoff["handoff_id"], "Handoff semantic hash differs",
                             handoff["semantic_hash"], actual_hash)
            missing_provenance = [
                frame["frame_id"] for frame in normalized_frames
                if frame["origin_type"] == "analysis" and not frame["range_entry_ids"]
            ]
            if missing_provenance:
                _finding(findings, "HANDOFF_RANGE_PROVENANCE_MISSING", "error", "handoff",
                         handoff["handoff_id"], "Analysis frames lack selected-range provenance",
                         "all analysis frames associated", missing_provenance)

    if {"block_builder_revision", "block_builder_decision", "handoff_frame"} <= tables:
        for revision in _rows(
            connection, "SELECT * FROM block_builder_revision WHERE status='finalized'"
        ):
            handoff_frames = _rows(
                connection,
                """SELECT frame_id, ordinal FROM handoff_frame
                   WHERE handoff_id=? ORDER BY ordinal""",
                (revision["handoff_id"],),
            )
            decisions = []
            missing = []
            total_decisions = _rows(
                connection,
                "SELECT count(*) AS count FROM block_builder_decision WHERE block_builder_revision_id=?",
                (revision["block_builder_revision_id"],),
            )[0]["count"]
            for ordinal, frame in enumerate(handoff_frames):
                decision = _rows(
                    connection,
                    """SELECT decision FROM block_builder_decision
                       WHERE block_builder_revision_id=? AND frame_id=?""",
                    (revision["block_builder_revision_id"], frame["frame_id"]),
                )
                if not decision:
                    missing.append(frame["frame_id"])
                else:
                    decisions.append({
                        "ordinal": ordinal,
                        "frame_id": frame["frame_id"],
                        "decision": decision[0]["decision"],
                    })
            if missing or len(decisions) != len(handoff_frames) or total_decisions != len(handoff_frames):
                _finding(findings, "BLOCK_BUILDER_COVERAGE_INCOMPLETE", "error",
                         "block_builder_revision", revision["block_builder_revision_id"],
                         "Finalized Block Builder does not decide every Handoff frame",
                         len(handoff_frames), len(decisions))
                continue
            parent = _rows(
                connection, "SELECT semantic_hash FROM handoff WHERE handoff_id=?",
                (revision["handoff_id"],),
            )
            try:
                actual_hash = block_builder_hash(parent[0]["semantic_hash"], decisions)
            except (TypeError, ValueError, IndexError) as exc:
                _finding(findings, "BLOCK_BUILDER_HASH_INPUT_INVALID", "error",
                         "block_builder_revision", revision["block_builder_revision_id"], str(exc))
            else:
                if actual_hash != revision["semantic_hash"]:
                    _finding(findings, "BLOCK_BUILDER_HASH_MISMATCH", "error",
                             "block_builder_revision", revision["block_builder_revision_id"],
                             "Block Builder semantic hash differs",
                             revision["semantic_hash"], actual_hash)


    if {"pass2_run", "handoff", "block_builder_revision"} <= tables:
        for run in _rows(
            connection,
            """SELECT p.*, h.status AS handoff_status,
                      h.semantic_hash AS actual_handoff_hash,
                      b.status AS builder_status,
                      b.semantic_hash AS actual_builder_hash,
                      b.handoff_id AS builder_handoff_id
               FROM pass2_run p
               JOIN handoff h ON h.handoff_id=p.handoff_id
               JOIN block_builder_revision b
                 ON b.block_builder_revision_id=p.block_builder_revision_id""",
        ):
            if (
                run["handoff_status"] != "ready"
                or run["builder_status"] != "finalized"
                or run["builder_handoff_id"] != run["handoff_id"]
                or run["handoff_hash"] != run["actual_handoff_hash"]
                or run["block_builder_hash"] != run["actual_builder_hash"]
            ):
                _finding(findings, "PASS2_INPUT_PIN_MISMATCH", "error", "pass2_run",
                         run["pass2_run_id"], "Pass 2 inputs do not match finalized pinned revisions",
                         {"handoff": run["handoff_hash"], "block_builder": run["block_builder_hash"]},
                         {"handoff": run["actual_handoff_hash"],
                          "block_builder": run["actual_builder_hash"]})
            try:
                configuration = json.loads(run["configuration_json"])
                actual_config_hash = pass2_config_hash(
                    run["project_id"], run["source_revision_id"], run["handoff_hash"],
                    run["block_builder_hash"], configuration,
                )
            except (TypeError, ValueError, json.JSONDecodeError) as exc:
                _finding(findings, "PASS2_CONFIG_HASH_INPUT_INVALID", "error", "pass2_run",
                         run["pass2_run_id"], str(exc))
            else:
                if actual_config_hash != run["configuration_hash"]:
                    _finding(findings, "PASS2_CONFIG_HASH_MISMATCH", "error", "pass2_run",
                             run["pass2_run_id"], "Pass 2 configuration hash differs",
                             run["configuration_hash"], actual_config_hash)

            if run["status"] == "completed":
                try:
                    validate_editorial_chain(connection, run["pass2_run_id"])
                except (ValueError, TypeError, KeyError, RecursionError) as exc:
                    _finding(findings, "PASS2_EDITORIAL_CONFLICT", "error", "pass2_run",
                             run["pass2_run_id"], str(exc))
                boundary_rows = _rows(
                    connection,
                    """SELECT t.ordinal, t.boundary_type, t.keep_frame_id, t.cut_frame_id,
                              r.selected_frame_id, f.pts AS selected_pts, r.method, r.invocation_id
                       FROM pass2_boundary_task t
                       JOIN pass2_boundary_result r ON r.boundary_task_id=t.boundary_task_id
                       JOIN canonical_frame f ON f.frame_id=r.selected_frame_id
                       WHERE t.pass2_run_id=? ORDER BY t.ordinal""",
                    (run["pass2_run_id"],),
                )
                interval_rows = _rows(
                    connection,
                    """SELECT ordinal, start_time_num AS start_pts, end_time_num AS end_pts,
                              time_base_num, time_base_den
                       FROM pass2_cut_interval
                       WHERE pass2_run_id=? ORDER BY ordinal""",
                    (run["pass2_run_id"],),
                )
                try:
                    actual_result_hash = pass2_result_hash(
                        run["handoff_hash"], run["block_builder_hash"],
                        [dict(row) for row in boundary_rows],
                        [dict(row) for row in interval_rows],
                    )
                except (TypeError, ValueError) as exc:
                    _finding(findings, "PASS2_RESULT_HASH_INPUT_INVALID", "error", "pass2_run",
                             run["pass2_run_id"], str(exc))
                else:
                    if actual_result_hash != run["result_hash"]:
                        _finding(findings, "PASS2_RESULT_HASH_MISMATCH", "error", "pass2_run",
                                 run["pass2_run_id"], "Pass 2 result hash differs",
                                 run["result_hash"], actual_result_hash)

            if run["status"] == "completed" and (
                run["started_at"] is None or run["completed_at"] is None
            ):
                _finding(findings, "PASS2_TERMINAL_TIMESTAMP_MISSING", "error", "pass2_run",
                         run["pass2_run_id"], "Completed Pass 2 run lacks lifecycle timestamps")




    if {"pass2_run", "pass2_boundary_task", "pass2_boundary_result", "pass2_cut_interval"} <= tables:
        unresolved = _rows(
            connection,
            """SELECT p.pass2_run_id, t.boundary_task_id, t.status
               FROM pass2_run p
               JOIN pass2_boundary_task t ON t.pass2_run_id=p.pass2_run_id
               WHERE p.status='completed'
                 AND (t.status<>'resolved' OR NOT EXISTS (
                   SELECT 1 FROM pass2_boundary_result r
                   WHERE r.boundary_task_id=t.boundary_task_id
                 ))""",
        )
        for row in unresolved:
            _finding(findings, "PASS2_COMPLETED_WITH_UNRESOLVED_BOUNDARY", "error",
                     "pass2_run", row["pass2_run_id"],
                     "Completed Pass 2 run contains an unresolved boundary task",
                     "resolved", row["status"])

        pair_mismatches = _rows(
            connection,
            """SELECT p.pass2_run_id,
                      (SELECT count(*) FROM pass2_boundary_task t WHERE t.pass2_run_id=p.pass2_run_id) AS tasks,
                      (SELECT count(*) FROM pass2_cut_interval c WHERE c.pass2_run_id=p.pass2_run_id) AS intervals
               FROM pass2_run p
               WHERE p.status='completed'
                 AND (SELECT count(*) FROM pass2_boundary_task t WHERE t.pass2_run_id=p.pass2_run_id)
                     <> 2 * (SELECT count(*) FROM pass2_cut_interval c WHERE c.pass2_run_id=p.pass2_run_id)""",
        )
        for row in pair_mismatches:
            _finding(findings, "PASS2_INTERVAL_PAIR_COUNT_MISMATCH", "error", "pass2_run",
                     row["pass2_run_id"], "Completed Pass 2 run lacks one start/end task pair per cut interval",
                     row["tasks"], row["intervals"])

        invalid_task_streams = _rows(
            connection,
            """SELECT t.boundary_task_id
               FROM pass2_boundary_task t
               JOIN canonical_frame k ON k.frame_id=t.keep_frame_id
               JOIN canonical_frame c ON c.frame_id=t.cut_frame_id
               WHERE k.stream_id<>c.stream_id""",
        )
        for row in invalid_task_streams:
            _finding(findings, "PASS2_TASK_STREAM_MISMATCH", "error", "boundary_task",
                     row["boundary_task_id"], "Pass 2 boundary reference frames belong to different streams")

        invalid_vision_invocations = _rows(
            connection,
            """SELECT r.boundary_result_id
               FROM pass2_boundary_result r
               JOIN pass2_boundary_task t ON t.boundary_task_id=r.boundary_task_id
               LEFT JOIN model_invocation i ON i.invocation_id=r.invocation_id
               LEFT JOIN model_run m ON m.model_run_id=i.model_run_id
               WHERE (r.method='vision' AND (
                   i.invocation_id IS NULL OR i.status<>'completed'
                   OR m.status<>'completed' OR m.workflow_type<>'pass2'
                   OR m.pass2_run_id<>t.pass2_run_id
               )) OR (r.method<>'vision' AND r.invocation_id IS NOT NULL)""",
        )
        for row in invalid_vision_invocations:
            _finding(findings, "PASS2_VISION_PROVENANCE_INVALID", "error", "boundary_result",
                     row["boundary_result_id"], "Pass 2 vision result has invalid invocation provenance")

        invalid_intervals = _rows(
            connection,
            """SELECT c.cut_interval_id
               FROM pass2_cut_interval c
               JOIN pass2_boundary_result sr ON sr.boundary_result_id=c.start_result_id
               JOIN pass2_boundary_task st ON st.boundary_task_id=sr.boundary_task_id
               JOIN canonical_frame sf ON sf.frame_id=sr.selected_frame_id
               JOIN pass2_boundary_result er ON er.boundary_result_id=c.end_result_id
               JOIN pass2_boundary_task et ON et.boundary_task_id=er.boundary_task_id
               JOIN canonical_frame ef ON ef.frame_id=er.selected_frame_id
               JOIN video_stream v ON v.stream_id=sf.stream_id
               WHERE st.pass2_run_id<>c.pass2_run_id OR et.pass2_run_id<>c.pass2_run_id
                  OR st.boundary_type<>'start' OR et.boundary_type<>'end'
                  OR c.end_time_num<=c.start_time_num OR sf.stream_id<>ef.stream_id
                  OR c.time_base_num<>v.time_base_num OR c.time_base_den<>v.time_base_den""",
        )
        for row in invalid_intervals:
            _finding(findings, "PASS2_CUT_INTERVAL_INVALID", "error", "cut_interval",
                     row["cut_interval_id"],
                     "Cut interval does not use matching start/end results and stream time base")

    if {"review_scope", "dsa_target_revision", "taxonomy_revision", "taxonomy_category", "taxonomy_subcategory"} <= tables:
        invalid_scopes = _rows(
            connection,
            """SELECT review_scope_id FROM review_scope
               WHERE (scope_type='dsa_target' AND (
                   target_revision_id IS NULL OR taxonomy_revision_id IS NOT NULL
                   OR category_id IS NOT NULL OR subcategory_id IS NOT NULL
               ))
               OR (scope_type='taxonomy' AND (
                   target_revision_id IS NOT NULL OR taxonomy_revision_id IS NULL
                   OR (subcategory_id IS NOT NULL AND category_id IS NULL)
               ))
               OR (category_id IS NOT NULL AND NOT EXISTS (
                   SELECT 1 FROM taxonomy_category c
                   WHERE c.category_id=review_scope.category_id
                     AND c.taxonomy_revision_id=review_scope.taxonomy_revision_id
               ))
               OR (subcategory_id IS NOT NULL AND NOT EXISTS (
                   SELECT 1 FROM taxonomy_subcategory s
                   JOIN taxonomy_category c ON c.category_id=s.category_id
                   WHERE s.subcategory_id=review_scope.subcategory_id
                     AND c.category_id=review_scope.category_id
                     AND c.taxonomy_revision_id=review_scope.taxonomy_revision_id
               ))""",
        )
        for row in invalid_scopes:
            _finding(findings, "REVIEW_SCOPE_INVALID", "error", "review_scope",
                     row["review_scope_id"], "Review scope does not pin a consistent immutable target/taxonomy revision")

    if {"human_assessment", "review_scope", "dsa_target_revision", "dsa_target", "canonical_frame"} <= tables:
        mismatched_reviews = _rows(
            connection,
            """SELECT h.human_assessment_id
               FROM human_assessment h
               JOIN review_scope rs ON rs.review_scope_id=h.review_scope_id
               JOIN dsa_target_revision tr ON tr.target_revision_id=rs.target_revision_id
               JOIN dsa_target t ON t.target_id=tr.target_id
               JOIN canonical_frame f ON f.frame_id=h.frame_id
               WHERE rs.scope_type='dsa_target' AND t.project_id<>f.project_id""",
        )
        for row in mismatched_reviews:
            _finding(findings, "HUMAN_REVIEW_PROJECT_MISMATCH", "error", "human_assessment",
                     row["human_assessment_id"], "DSA review target belongs to a different project than the frame")

        invalid_predecessors = _rows(
            connection,
            """SELECT h.human_assessment_id
               FROM human_assessment h
               LEFT JOIN human_assessment old
                 ON old.human_assessment_id=h.supersedes_assessment_id
               WHERE h.supersedes_assessment_id IS NOT NULL
                 AND (old.human_assessment_id IS NULL OR old.frame_id<>h.frame_id
                      OR old.review_scope_id<>h.review_scope_id)""",
        )
        for row in invalid_predecessors:
            _finding(findings, "HUMAN_REVIEW_SUPERSESSION_INVALID", "error", "human_assessment",
                     row["human_assessment_id"], "Superseded review must share the exact frame and review scope")

        duplicate_roots = _rows(
            connection,
            """SELECT frame_id, review_scope_id, count(*) AS count
               FROM human_assessment WHERE supersedes_assessment_id IS NULL
               GROUP BY frame_id, review_scope_id HAVING count(*)>1""",
        )
        for row in duplicate_roots:
            _finding(findings, "HUMAN_REVIEW_MULTIPLE_ROOTS", "error", "review_scope",
                     row["review_scope_id"], "Frame/review scope has multiple root human assessments",
                     1, row["count"])

        cycles = _rows(
            connection,
            """WITH RECURSIVE chain(start_id, current_id, path, cycle) AS (
                   SELECT human_assessment_id, supersedes_assessment_id,
                          '|' || human_assessment_id || '|', 0
                   FROM human_assessment WHERE supersedes_assessment_id IS NOT NULL
                   UNION ALL
                   SELECT chain.start_id, h.supersedes_assessment_id,
                          chain.path || h.human_assessment_id || '|',
                          instr(chain.path, '|' || h.human_assessment_id || '|')>0
                   FROM chain JOIN human_assessment h
                     ON h.human_assessment_id=chain.current_id
                   WHERE chain.current_id IS NOT NULL AND chain.cycle=0
               )
               SELECT DISTINCT start_id FROM chain WHERE cycle=1""",
        )
        for row in cycles:
            _finding(findings, "HUMAN_REVIEW_SUPERSESSION_CYCLE", "error", "human_assessment",
                     row["start_id"], "Human assessment supersession chain contains a cycle")


    if {"dsa_request", "model_run"} <= tables:
        dsa_mismatches = _rows(
            connection,
            """SELECT d.dsa_request_id
               FROM dsa_request d
               LEFT JOIN model_run m ON m.dsa_request_id=d.dsa_request_id
               WHERE (m.model_run_id IS NULL AND d.status NOT IN ('pending','failed','cancelled'))
                  OR (m.model_run_id IS NOT NULL AND (
                      m.workflow_type<>'dsa' OR m.project_id<>d.project_id
                      OR m.source_revision_id<>d.source_revision_id
                      OR m.target_revision_id<>d.target_revision_id
                      OR m.input_frame_set_id<>d.input_frame_set_id
                      OR m.status<>d.status
                  ))""",
        )
        for row in dsa_mismatches:
            _finding(findings, "DSA_REQUEST_RUN_LINK_INVALID", "error", "dsa_request",
                     row["dsa_request_id"], "DSA request and its model run do not have matching identity/status")

    if {"pass1_scan", "model_run"} <= tables:
        pass1_mismatches = _rows(
            connection,
            """SELECT p.pass1_scan_id
               FROM pass1_scan p
               LEFT JOIN model_run m ON m.pass1_scan_id=p.pass1_scan_id
               WHERE (m.model_run_id IS NULL AND p.status NOT IN ('pending','failed','cancelled'))
                  OR (m.model_run_id IS NOT NULL AND (
                      m.workflow_type<>'pass1' OR m.project_id<>p.project_id
                      OR m.source_revision_id<>p.source_revision_id
                      OR m.profile_revision_id<>p.profile_revision_id
                      OR m.input_frame_set_id<>p.input_frame_set_id
                      OR m.status<>p.status
                  ))""",
        )
        for row in pass1_mismatches:
            _finding(findings, "PASS1_SCAN_RUN_LINK_INVALID", "error", "pass1_scan",
                     row["pass1_scan_id"], "Pass 1 scan and its model run do not have matching identity/status")

    if {"invocation_frame", "model_invocation", "model_run", "canonical_frame"} <= tables:
        invalid_invocation_frames = _rows(
            connection,
            """SELECT f.invocation_frame_id, f.frame_id, f.acquisition_id,
                      r.model_run_id, r.source_revision_id,
                      cf.project_id AS frame_project_id,
                      cf.source_revision_id AS frame_source_revision_id,
                      a.status AS acquisition_status,
                      a.frame_id AS acquisition_frame_id,
                      a.source_revision_id AS acquisition_source_revision_id
               FROM invocation_frame f
               JOIN model_invocation i ON i.invocation_id=f.invocation_id
               JOIN model_run r ON r.model_run_id=i.model_run_id
               JOIN canonical_frame cf ON cf.frame_id=f.frame_id
               LEFT JOIN frame_acquisition a ON a.acquisition_id=f.acquisition_id
               WHERE cf.project_id<>r.project_id
                  OR cf.source_revision_id<>r.source_revision_id
                  OR (f.processing_status='assessed' AND f.acquisition_id IS NULL)
                  OR (f.acquisition_id IS NOT NULL AND (
                      a.acquisition_id IS NULL OR a.frame_id<>f.frame_id
                      OR a.source_revision_id<>r.source_revision_id OR a.status<>'acquired'
                  ))""",
        )
        for row in invalid_invocation_frames:
            _finding(findings, "INVOCATION_FRAME_PROVENANCE_INVALID", "error",
                     "invocation_frame", row["invocation_frame_id"],
                     "Invocation frame, model run, and acquired-frame provenance are inconsistent",
                     {"project_source": [row["model_run_id"], row["source_revision_id"]],
                      "acquisition": "matching acquired frame"},
                     {"frame_project_id": row["frame_project_id"],
                      "frame_source_revision_id": row["frame_source_revision_id"],
                      "acquisition_id": row["acquisition_id"],
                      "acquisition_frame_id": row["acquisition_frame_id"],
                      "acquisition_source_revision_id": row["acquisition_source_revision_id"],
                      "acquisition_status": row["acquisition_status"]})

    if {"model_invocation", "invocation_frame"} <= tables:
        invalid_invocations = _rows(
            connection,
            """SELECT invocation_id, status, response_text, error_text
               FROM model_invocation
               WHERE (status='submitted' AND (response_text IS NOT NULL OR error_text IS NOT NULL))
                  OR (status='completed' AND (response_text IS NULL OR error_text IS NOT NULL))
                  OR (status='invalid' AND response_text IS NULL)
                  OR (status='execution_failed' AND error_text IS NULL)""",
        )
        for row in invalid_invocations:
            _finding(findings, "MODEL_INVOCATION_TERMINAL_STATE_INVALID", "error",
                     "model_invocation", row["invocation_id"],
                     "Invocation status is inconsistent with its persisted response/error",
                     "submitted: no response/error; completed: response only; invalid: response; "
                     "execution_failed: error",
                     {"status": row["status"], "has_response": row["response_text"] is not None,
                      "has_error": row["error_text"] is not None})

        for attempt in _rows(connection, """
            SELECT i.*, r.workflow_type FROM model_invocation i JOIN model_run r USING(model_run_id)
            WHERE i.status='completed' AND r.workflow_type IN ('dsa','pass1')
        """):
            try:
                _check_response(connection, attempt)
            except (KeyError, TypeError, ValueError, RecursionError) as exc:
                _finding(findings, "MODEL_RESPONSE_INVALID", "error", "model_invocation",
                         attempt["invocation_id"], f"Invalid or inconsistent frame response: {exc}")

        assessed_without_completed_invocation = _rows(
            connection,
            """SELECT f.invocation_frame_id, f.processing_status, i.status AS invocation_status
               FROM invocation_frame f
               JOIN model_invocation i ON i.invocation_id=f.invocation_id
               WHERE f.processing_status='assessed' AND i.status<>'completed'""",
        )
        for row in assessed_without_completed_invocation:
            _finding(findings, "INVOCATION_FRAME_COMPLETION_INVALID", "error",
                     "invocation_frame", row["invocation_frame_id"],
                     "An assessed frame must belong to a completed model invocation",
                     "completed", row["invocation_status"])

    if {"review_scope", "taxonomy_revision", "taxonomy_category", "taxonomy_subcategory",
        "dsa_target_revision"} <= tables:
        invalid_review_scopes = _rows(
            connection,
            """SELECT rs.review_scope_id
               FROM review_scope rs
               LEFT JOIN taxonomy_revision tr ON tr.taxonomy_revision_id=rs.taxonomy_revision_id
               LEFT JOIN taxonomy_category c ON c.category_id=rs.category_id
               LEFT JOIN taxonomy_subcategory s ON s.subcategory_id=rs.subcategory_id
               WHERE (rs.scope_type='dsa_target' AND (
                         rs.target_revision_id IS NULL OR rs.taxonomy_revision_id IS NOT NULL
                         OR rs.category_id IS NOT NULL OR rs.subcategory_id IS NOT NULL
                     ))
                  OR (rs.scope_type='taxonomy' AND (
                         rs.target_revision_id IS NOT NULL OR tr.taxonomy_revision_id IS NULL
                         OR (rs.category_id IS NOT NULL AND (
                             c.category_id IS NULL OR c.taxonomy_revision_id<>rs.taxonomy_revision_id
                         ))
                         OR (rs.subcategory_id IS NOT NULL AND (
                             s.subcategory_id IS NULL OR s.category_id<>rs.category_id
                             OR c.taxonomy_revision_id<>rs.taxonomy_revision_id
                         ))
                     ))""",
        )
        for row in invalid_review_scopes:
            _finding(findings, "REVIEW_SCOPE_PROVENANCE_INVALID", "error",
                     "review_scope", row["review_scope_id"],
                     "Review scope references do not match its declared scope type and taxonomy revision")

    if {"human_assessment", "canonical_frame", "review_scope"} <= tables:
        invalid_supersession = _rows(
            connection,
            """SELECT h.human_assessment_id, h.frame_id, h.review_scope_id,
                      parent.frame_id AS parent_frame_id,
                      parent.review_scope_id AS parent_scope_id
               FROM human_assessment h
               LEFT JOIN human_assessment parent
                 ON parent.human_assessment_id=h.supersedes_assessment_id
               WHERE h.supersedes_assessment_id IS NOT NULL
                 AND (parent.human_assessment_id IS NULL
                      OR parent.frame_id<>h.frame_id
                      OR parent.review_scope_id<>h.review_scope_id)""",
        )
        for row in invalid_supersession:
            _finding(findings, "HUMAN_ASSESSMENT_SUPERSESSION_INVALID", "error",
                     "human_assessment", row["human_assessment_id"],
                     "A correction must supersede an assessment for the same frame and review scope",
                     {"frame_id": row["frame_id"], "review_scope_id": row["review_scope_id"]},
                     {"frame_id": row["parent_frame_id"], "review_scope_id": row["parent_scope_id"]})

        try:
            cycles = _rows(
                connection,
                """WITH RECURSIVE chain(start_id, current_id, path, cycle) AS (
                       SELECT human_assessment_id, supersedes_assessment_id,
                              '|' || human_assessment_id || '|' || supersedes_assessment_id || '|',
                              human_assessment_id=supersedes_assessment_id
                       FROM human_assessment
                       WHERE supersedes_assessment_id IS NOT NULL
                       UNION ALL
                       SELECT chain.start_id, h.supersedes_assessment_id,
                              chain.path || h.supersedes_assessment_id || '|',
                              instr(chain.path, '|' || h.supersedes_assessment_id || '|')>0
                       FROM chain
                       JOIN human_assessment h ON h.human_assessment_id=chain.current_id
                       WHERE chain.cycle=0 AND h.supersedes_assessment_id IS NOT NULL
                   )
                   SELECT DISTINCT start_id FROM chain WHERE cycle=1 ORDER BY start_id""",
            )
            for row in cycles:
                _finding(findings, "HUMAN_ASSESSMENT_SUPERSESSION_CYCLE", "error",
                         "human_assessment", row["start_id"],
                         "Human assessment correction history contains a cycle")
        except sqlite3.DatabaseError as exc:
            _finding(findings, "HUMAN_ASSESSMENT_CHAIN_CHECK_FAILED", "error",
                     "human_assessment", "supersession", str(exc))

    if {"model_assessment", "invocation_frame", "model_invocation", "model_run", "pass1_scan", "pass1_scan_profile_revision", "taxonomy_category", "taxonomy_subcategory"} <= tables:
        invalid_assessments = _rows(
            connection,
            """SELECT a.assessment_id
               FROM model_assessment a
               JOIN invocation_frame f ON f.invocation_frame_id=a.invocation_frame_id
               JOIN model_invocation i ON i.invocation_id=f.invocation_id
               JOIN model_run r ON r.model_run_id=i.model_run_id
               LEFT JOIN pass1_scan p ON p.pass1_scan_id=r.pass1_scan_id
               LEFT JOIN pass1_scan_profile_revision pr
                 ON pr.profile_revision_id=p.profile_revision_id
               LEFT JOIN taxonomy_category c ON c.category_id=a.category_id
               LEFT JOIN taxonomy_subcategory s ON s.subcategory_id=a.subcategory_id
               WHERE f.processing_status<>'assessed'
                  OR (a.assessment_type='dsa' AND (
                      r.workflow_type<>'dsa' OR a.visible IS NULL
                      OR a.category_id IS NOT NULL OR a.subcategory_id IS NOT NULL
                  ))
                  OR (a.assessment_type='pass1' AND (
                      r.workflow_type<>'pass1' OR a.category_id IS NULL
                      OR a.visible IS NOT NULL
                      OR c.taxonomy_revision_id IS NOT pr.taxonomy_revision_id
                      OR (a.subcategory_id IS NOT NULL AND (
                          s.category_id IS NOT a.category_id
                      ))
                  ))""",
        )
        for row in invalid_assessments:
            _finding(findings, "MODEL_ASSESSMENT_PROVENANCE_INVALID", "error",
                     "model_assessment", row["assessment_id"],
                     "Model assessment type, assessed frame, or pinned taxonomy provenance is inconsistent")

        missing_dsa_assessments = _rows(
            connection,
            """SELECT f.invocation_frame_id
               FROM invocation_frame f
               JOIN model_invocation i ON i.invocation_id=f.invocation_id
               JOIN model_run r ON r.model_run_id=i.model_run_id
               WHERE r.workflow_type='dsa' AND f.processing_status='assessed'
                 AND NOT EXISTS (
                   SELECT 1 FROM model_assessment a
                   WHERE a.invocation_frame_id=f.invocation_frame_id
                     AND a.assessment_type='dsa'
                 )""",
        )
        for row in missing_dsa_assessments:
            _finding(findings, "DSA_ASSESSMENT_MISSING", "error", "invocation_frame",
                     row["invocation_frame_id"],
                     "Assessed DSA invocation frame has no Boolean visibility assessment")

    if {"run_frame_coverage", "model_run", "canonical_frame", "frame_set_member"} <= tables:
        invalid_coverage = _rows(
            connection,
            """SELECT c.coverage_id, c.model_run_id, c.frame_id, c.status,
                      c.invocation_frame_id, i.frame_id AS invocation_frame_id_frame,
                      i.processing_status, mi.model_run_id AS invocation_model_run_id
               FROM run_frame_coverage c
               JOIN model_run r ON r.model_run_id=c.model_run_id
               JOIN canonical_frame f ON f.frame_id=c.frame_id
               LEFT JOIN frame_set_member m
                 ON m.frame_set_id=r.input_frame_set_id AND m.frame_id=c.frame_id
               LEFT JOIN invocation_frame i ON i.invocation_frame_id=c.invocation_frame_id
               LEFT JOIN model_invocation mi ON mi.invocation_id=i.invocation_id
               WHERE m.frame_id IS NULL
                  OR f.project_id<>r.project_id OR f.source_revision_id<>r.source_revision_id
                  OR (c.status='completed' AND (
                      i.invocation_frame_id IS NULL OR i.frame_id<>c.frame_id
                      OR i.processing_status<>'assessed'
                      OR mi.model_run_id<>c.model_run_id
                  ))
                  OR (c.invocation_frame_id IS NOT NULL AND (
                      i.invocation_frame_id IS NULL OR i.frame_id<>c.frame_id
                      OR mi.model_run_id<>c.model_run_id
                      OR i.processing_status<>CASE c.status
                          WHEN 'completed' THEN 'assessed'
                          WHEN 'skipped' THEN 'skipped'
                          WHEN 'unsupported' THEN 'unsupported'
                          WHEN 'failed' THEN 'failed'
                          ELSE 'pending' END
                  ))""",
        )
        for row in invalid_coverage:
            _finding(findings, "RUN_FRAME_COVERAGE_PROVENANCE_INVALID", "error",
                     "coverage", row["coverage_id"],
                     "Run coverage does not match the model run input frame and invocation outcome",
                     {"model_run_id": row["model_run_id"], "frame_id": row["frame_id"],
                      "status": row["status"]},
                     {"invocation_frame_id": row["invocation_frame_id"],
                      "invocation_frame": row["invocation_frame_id_frame"],
                      "invocation_status": row["processing_status"],
                      "invocation_model_run_id": row["invocation_model_run_id"]})

    if "project_operation" in tables:
        for operation in _rows(connection, "SELECT * FROM project_operation"):
            operation_id = operation["operation_id"]
            if operation["operation_type"].startswith("artifact_reconstruction."):
                from .reconstruction_recovery import _completed_inputs, _validated_operation

                try:
                    row, state = _validated_operation(connection, operation["project_id"], operation_id)
                    if (row["status"] == "completed") != (state["phase"] == "registered"):
                        raise ValueError("checkpoint and completion disagree")
                    if state["phase"] == "registered":
                        _completed_inputs(connection, row, state)
                except (ValueError, TypeError, KeyError, RuntimeError, RecursionError) as exc:
                    _finding(findings, "RECONSTRUCTION_CHECKPOINT_INVALID", "error", "operation",
                             operation_id, str(exc))
            if operation["status"] == "running":
                if (
                    not operation["lease_owner"] or not operation["lease_expires_at"]
                    or not operation["heartbeat_at"] or not operation["started_at"]
                    or operation["completed_at"] is not None
                ):
                    _finding(findings, "OPERATION_LEASE_INVALID", "error", "operation",
                             operation_id, "Running operation has an incomplete lease/timestamp state")
                expiry_check = _rows(
                    connection,
                    "SELECT julianday(?), julianday(?) <= julianday('now')",
                    (operation["lease_expires_at"], operation["lease_expires_at"]),
                )[0]
                if expiry_check[0] is None:
                    _finding(findings, "OPERATION_LEASE_TIMESTAMP_INVALID", "error", "operation",
                             operation_id, "Operation lease expiry is not a valid SQLite timestamp",
                             "parseable timestamp", operation["lease_expires_at"])
                elif expiry_check[1]:
                    _finding(findings, "OPERATION_LEASE_EXPIRED", "warning", "operation",
                             operation_id, "Operation lease has expired; inspect before recovery",
                             "lease_expires_at in the future", operation["lease_expires_at"])
            elif operation["status"] == "interrupted":
                _finding(findings, "OPERATION_INTERRUPTED", "warning", "operation",
                         operation_id, "Operation requires explicit checkpoint inspection before resuming")
            elif operation["status"] in {"completed", "failed", "cancelled"} and (
                operation["completed_at"] is None or any(
                    operation[field] is not None
                    for field in ("lease_owner", "lease_expires_at", "heartbeat_at")
                )
            ):
                    _finding(findings, "OPERATION_TERMINAL_STATE_INVALID", "error", "operation",
                             operation_id, "Terminal operation retains an invalid lease or lacks completion time")

    if {"model_run", "frame_set", "frame_set_member", "run_frame_coverage"} <= tables:
        for run in _rows(connection, "SELECT * FROM model_run"):
            members = _rows(
                connection,
                "SELECT frame_id FROM frame_set_member WHERE frame_set_id=?",
                (run["input_frame_set_id"],),
            )
            coverage = {
                row["frame_id"]: row["status"]
                for row in _rows(
                    connection,
                    "SELECT frame_id,status FROM run_frame_coverage WHERE model_run_id=?",
                    (run["model_run_id"],),
                )
            }
            incomplete = [
                row["frame_id"] for row in members
                if coverage.get(row["frame_id"]) != "completed"
            ]
            if run["status"] == "completed" and incomplete:
                _finding(findings, "MODEL_RUN_COVERAGE_INCOMPLETE", "error", "model_run",
                         run["model_run_id"], "Completed model run has input frames without completed coverage",
                         len(members), len(members) - len(incomplete))
            if run["status"] == "partial" and (
                not any(value == "completed" for value in coverage.values()) or not incomplete
            ):
                _finding(findings, "MODEL_RUN_PARTIAL_STATE_INVALID", "error", "model_run",
                         run["model_run_id"], "Partial run must contain both completed and unresolved input frames")
            if run["status"] in {"completed", "partial", "failed", "cancelled"}:
                if run["completed_at"] is None:
                    _finding(findings, "MODEL_RUN_TERMINAL_TIMESTAMP_MISSING", "error", "model_run",
                             run["model_run_id"], "Terminal model run lacks completed_at")
            elif run["completed_at"] is not None:
                _finding(findings, "MODEL_RUN_NONTERMINAL_TIMESTAMP_SET", "error", "model_run",
                         run["model_run_id"], "Non-terminal model run unexpectedly has completed_at")

    if "run_frame_coverage" in tables:
        excluded = _rows(
            connection,
            """SELECT coverage_id, model_run_id, frame_id, status
               FROM run_frame_coverage WHERE status IN ('skipped','unsupported')""",
        )
        for row in excluded:
            _finding(findings, "FRAME_EXCLUSION_UNAUTHORIZED", "warning", "coverage",
                     row["coverage_id"],
                     "Skipped/unsupported coverage is not accepted by the default completion policy",
                     "explicit versioned exclusion policy", row["status"])

    if {"project", "source_media_revision"} <= tables:
        invalid_active_sources = _rows(
            connection,
            """SELECT p.project_id, p.active_source_revision_id,
                      s.project_id AS source_project_id,
                      s.verification_status
               FROM project p
               LEFT JOIN source_media_revision s
                 ON s.source_revision_id=p.active_source_revision_id
               WHERE p.active_source_revision_id IS NOT NULL
                 AND (s.source_revision_id IS NULL
                      OR s.project_id<>p.project_id
                      OR s.verification_status<>'verified')""",
        )
        for row in invalid_active_sources:
            _finding(findings, "PROJECT_ACTIVE_SOURCE_INVALID", "error", "project",
                     row["project_id"],
                     "Active source revision must exist, belong to this project, and be verified",
                     {"project_id": row["project_id"], "verification_status": "verified"},
                     {"source_revision_id": row["active_source_revision_id"],
                      "project_id": row["source_project_id"],
                      "verification_status": row["verification_status"]})

        missing_active_sources = _rows(
            connection,
            """SELECT p.project_id
               FROM project p
               WHERE p.active_source_revision_id IS NULL
                 AND EXISTS (
                   SELECT 1 FROM source_media_revision s WHERE s.project_id=p.project_id
                 )""",
        )
        for row in missing_active_sources:
            _finding(findings, "PROJECT_ACTIVE_SOURCE_MISSING", "warning", "project",
                     row["project_id"],
                     "Project has source revision history but no active source revision")

    if {"frame_acquisition", "canonical_frame"} <= tables:
        invalid_acquisitions = _rows(
            connection,
            """SELECT a.acquisition_id, a.source_revision_id,
                      f.source_revision_id AS frame_source_revision_id
               FROM frame_acquisition a
               JOIN canonical_frame f ON f.frame_id=a.frame_id
               LEFT JOIN artifact x ON x.artifact_id=a.artifact_id
               WHERE a.source_revision_id<>f.source_revision_id
                  OR (a.status='acquired' AND a.actual_pts IS NOT f.pts)
                  OR x.project_id<>f.project_id OR x.source_revision_id<>f.source_revision_id""",
        )
        for row in invalid_acquisitions:
            _finding(findings, "FRAME_ACQUISITION_SOURCE_MISMATCH", "error",
                     "frame_acquisition", row["acquisition_id"],
                     "Frame acquisition source, PTS or artifact differs from its canonical frame",
                     row["frame_source_revision_id"], row["source_revision_id"])

    if "source_media_revision" in tables and "source_media_location" in tables:
        sources = _rows(
            connection,
            """SELECT s.*, l.path AS current_path, l.verified_at AS current_verified_at
               FROM source_media_revision s
               LEFT JOIN source_media_location l
                 ON l.source_revision_id=s.source_revision_id AND l.is_current=1""",
        )
        for source in sources:
            if source["current_path"] is None:
                _finding(findings, "SOURCE_CURRENT_LOCATION_MISSING", "warning",
                         "source_revision", source["source_revision_id"],
                         "No current source location is recorded")
                continue
            if source["current_verified_at"] is None:
                _finding(findings, "SOURCE_LOCATION_VERIFICATION_TIMESTAMP_MISSING", "error",
                         "source_revision", source["source_revision_id"],
                         "Current source location lacks its verification timestamp")
            if source["verification_status"] != "verified":
                _finding(findings, "SOURCE_REVISION_NOT_VERIFIED", "error",
                         "source_revision", source["source_revision_id"],
                         "Current source location belongs to a source revision not marked verified",
                         "verified", source["verification_status"])
                continue
            path = Path(source["current_path"])
            if not path.is_file():
                _finding(findings, "SOURCE_UNAVAILABLE", "warning", "source_revision",
                         source["source_revision_id"], "Current source location is unavailable",
                         source["file_size"], None)
                continue
            actual_size = path.stat().st_size
            if actual_size != source["file_size"]:
                _finding(findings, "SOURCE_SIZE_MISMATCH", "error", "source_revision",
                         source["source_revision_id"], "Current source file size differs",
                         source["file_size"], actual_size)
                continue
            if source["fingerprint_algorithm"] != "sampled-sha256-v1" or not source["sampled_fingerprint"]:
                _finding(findings, "SOURCE_FINGERPRINT_UNSUPPORTED", "warning",
                         "source_revision", source["source_revision_id"],
                         "Stored source fingerprint algorithm is missing or unsupported")
                continue
            try:
                result = fingerprint_file(
                    path,
                    include_full_sha256=(profile == "deep" and bool(source["full_sha256"])),
                )
            except SourceChangedError as exc:
                _finding(findings, "SOURCE_UNSTABLE", "warning", "source_revision",
                         source["source_revision_id"], str(exc))
                continue
            except (OSError, ValueError) as exc:
                _finding(findings, "SOURCE_UNREADABLE", "warning", "source_revision",
                         source["source_revision_id"], str(exc))
                continue
            if result.file_size != source["file_size"] or result.sampled_sha256 != source["sampled_fingerprint"]:
                _finding(findings, "SOURCE_FINGERPRINT_MISMATCH", "error", "source_revision",
                         source["source_revision_id"], "Current source does not match stored sampled fingerprint",
                         {"size": source["file_size"], "fingerprint": source["sampled_fingerprint"]},
                         {"size": result.file_size, "fingerprint": result.sampled_sha256})
            elif profile == "deep" and source["full_sha256"] and result.full_sha256 != source["full_sha256"]:
                _finding(findings, "SOURCE_FULL_DIGEST_MISMATCH", "error", "source_revision",
                         source["source_revision_id"], "Full source SHA-256 differs",
                         source["full_sha256"], result.full_sha256)
            elif profile == "standard" and source["full_sha256"]:
                _finding(findings, "SOURCE_FULL_DIGEST_CHECK_SKIPPED", "info", "source_revision",
                         source["source_revision_id"], "Full source SHA-256 was not checked in standard profile",
                         profile_dependent=True)
            elif not source["full_sha256"]:
                _finding(findings, "SOURCE_SAMPLED_ONLY", "info", "source_revision",
                         source["source_revision_id"], "Source identity was checked with sampled fingerprint only",
                         profile_dependent=True)

    artifact_observations: dict[str, str | None] = {}
    if "artifact" in tables:
        artifact_rows = _rows(connection, "SELECT * FROM artifact")
        if artifact_rows and asset_root is None:
            _finding(findings, "ARTIFACT_PATH_CHECK_SKIPPED", "info", "artifacts", "all",
                     "Asset root was not supplied; external artifact checks were skipped",
                     profile_dependent=True)
            artifact_observations = {row["artifact_id"]: None for row in artifact_rows}
        elif artifact_rows:
            root = Path(asset_root)
            if not root.is_dir():
                _finding(findings, "ASSET_ROOT_UNAVAILABLE", "error", "asset_root",
                         str(root), "Configured asset root is unavailable")
                artifact_observations = {
                    row["artifact_id"]: "unavailable" for row in artifact_rows
                }
            else:
                for artifact in artifact_rows:
                    artifact_id = artifact["artifact_id"]
                    resolved, problem = _verify_artifact_path(root, artifact["relative_path"])
                    if problem:
                        severity = "warning" if problem == "artifact file is missing" else "error"
                        _finding(findings, "ARTIFACT_PATH_INVALID" if severity == "error" else "ARTIFACT_MISSING",
                                 severity, "artifact", artifact_id, problem)
                        artifact_observations[artifact_id] = (
                            "missing" if severity == "warning" else "unsafe"
                        )
                        if severity == "warning" and artifact["availability_status"] != "missing":
                            _finding(findings, "ARTIFACT_AVAILABILITY_STATUS_STALE", "warning",
                                     "artifact", artifact_id,
                                     "Stored artifact availability differs from the read-only file observation",
                                     "missing", artifact["availability_status"])
                        continue
                    actual_size = resolved.stat().st_size
                    if artifact["byte_length"] is not None and actual_size != artifact["byte_length"]:
                        _finding(findings, "ARTIFACT_SIZE_MISMATCH", "error", "artifact",
                                 artifact_id, "Artifact byte length differs",
                                 artifact["byte_length"], actual_size)
                        artifact_observations[artifact_id] = "corrupt"
                        if artifact["availability_status"] != "corrupt":
                            _finding(findings, "ARTIFACT_AVAILABILITY_STATUS_STALE", "warning",
                                     "artifact", artifact_id,
                                     "Stored artifact availability differs from the read-only file observation",
                                     "corrupt", artifact["availability_status"])
                        continue
                    if artifact["byte_length"] is None:
                        _finding(findings, "ARTIFACT_SIZE_UNRECORDED", "warning", "artifact",
                                 artifact_id, "Artifact has no recorded byte length")
                    if profile == "deep" and artifact["sha256"]:
                        digest = hashlib.sha256()
                        with resolved.open("rb") as handle:
                            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                                digest.update(chunk)
                        actual_digest = digest.hexdigest()
                        if actual_digest != artifact["sha256"]:
                            _finding(findings, "ARTIFACT_DIGEST_MISMATCH", "error", "artifact",
                                     artifact_id, "Artifact SHA-256 differs",
                                     artifact["sha256"], actual_digest)
                            artifact_observations[artifact_id] = "corrupt"
                            if artifact["availability_status"] != "corrupt":
                                _finding(findings, "ARTIFACT_AVAILABILITY_STATUS_STALE", "warning",
                                         "artifact", artifact_id,
                                         "Stored artifact availability differs from the read-only file observation",
                                         "corrupt", artifact["availability_status"])
                            continue
                    elif profile == "standard" and artifact["sha256"]:
                        _finding(findings, "ARTIFACT_DIGEST_CHECK_SKIPPED", "info", "artifact",
                                 artifact_id, "Artifact SHA-256 was not checked in standard profile",
                                 profile_dependent=True)
                    artifact_observations[artifact_id] = "available"

                    observed = artifact_observations[artifact_id]
                    stored = artifact["availability_status"]
                    if observed != stored:
                        _finding(findings, "ARTIFACT_AVAILABILITY_STATUS_STALE", "warning",
                                 "artifact", artifact_id,
                                 "Stored artifact availability differs from the read-only file observation",
                                 observed, stored)

    if {"reconstruction_recipe", "artifact_dependency", "artifact"} <= tables:
        recipes = _rows(
            connection,
            """SELECT r.recipe_id, r.output_artifact_id, r.recipe_type,
                      r.configuration_json, output.project_id AS output_project_id
               FROM reconstruction_recipe r
               JOIN artifact output ON output.artifact_id=r.output_artifact_id
               ORDER BY r.recipe_id""",
        )
        recipe_inputs: dict[str, list[str]] = {}
        for recipe in recipes:
            recipe_id = recipe["recipe_id"]
            if not isinstance(recipe["recipe_type"], str) or not recipe["recipe_type"].strip():
                _finding(findings, "RECONSTRUCTION_RECIPE_TYPE_INVALID", "error",
                         "reconstruction_recipe", recipe_id,
                         "Reconstruction recipe type must be non-empty")
            try:
                configuration = json.loads(recipe["configuration_json"])
            except (TypeError, ValueError, json.JSONDecodeError) as exc:
                _finding(findings, "RECONSTRUCTION_RECIPE_CONFIG_INVALID", "error",
                         "reconstruction_recipe", recipe_id,
                         f"Reconstruction recipe configuration is not valid JSON: {exc}")
            else:
                if not isinstance(configuration, dict):
                    _finding(findings, "RECONSTRUCTION_RECIPE_CONFIG_INVALID", "error",
                             "reconstruction_recipe", recipe_id,
                             "Reconstruction recipe configuration must be a JSON object")

            inputs = _rows(
                connection,
                """SELECT d.input_artifact_id, input.project_id AS input_project_id
                   FROM artifact_dependency d
                   JOIN artifact input ON input.artifact_id=d.input_artifact_id
                   WHERE d.recipe_id=? ORDER BY d.input_artifact_id""",
                (recipe_id,),
            )
            recipe_inputs[recipe_id] = [row["input_artifact_id"] for row in inputs]
            for item in inputs:
                if item["input_project_id"] != recipe["output_project_id"]:
                    _finding(findings, "RECONSTRUCTION_DEPENDENCY_PROJECT_MISMATCH", "error",
                             "reconstruction_recipe", recipe_id,
                             "Recipe input and output artifacts belong to different projects",
                             recipe["output_project_id"], item["input_project_id"])

        try:
            cycles = _rows(
                connection,
                """WITH RECURSIVE edges(recipe_id, output_id, input_id) AS (
                       SELECT r.recipe_id, r.output_artifact_id, d.input_artifact_id
                       FROM reconstruction_recipe r
                       JOIN artifact_dependency d ON d.recipe_id=r.recipe_id
                   ),
                   walk(start_id, current_id, path, cycle) AS (
                       SELECT output_id, input_id,
                              '|' || output_id || '|' || input_id || '|',
                              output_id=input_id
                       FROM edges
                       UNION ALL
                       SELECT walk.start_id, edges.input_id,
                              walk.path || edges.input_id || '|',
                              instr(walk.path, '|' || edges.input_id || '|')>0
                       FROM walk
                       JOIN edges ON edges.output_id=walk.current_id
                       WHERE walk.cycle=0
                   )
                   SELECT DISTINCT start_id FROM walk WHERE cycle=1 ORDER BY start_id""",
            )
            for row in cycles:
                _finding(findings, "RECONSTRUCTION_DEPENDENCY_CYCLE", "error",
                         "artifact", row["start_id"],
                         "Artifact reconstruction dependencies contain a cycle")
        except sqlite3.DatabaseError as exc:
            _finding(findings, "RECONSTRUCTION_GRAPH_CHECK_FAILED", "error",
                     "reconstruction", "graph", str(exc))

        for recipe in recipes:
            recipe_id = recipe["recipe_id"]
            output_id = recipe["output_artifact_id"]
            output_state = artifact_observations.get(output_id)
            if output_state not in {"missing", "corrupt", "unavailable"}:
                continue
            if asset_root is None or output_state == "unavailable":
                _finding(findings, "RECONSTRUCTION_READINESS_CHECK_SKIPPED", "info",
                         "reconstruction_recipe", recipe_id,
                         "Recipe input availability cannot be assessed without an available asset root",
                         profile_dependent=True)
                continue
            unavailable = [
                artifact_id for artifact_id in recipe_inputs.get(recipe_id, [])
                if artifact_observations.get(artifact_id) != "available"
            ]
            if unavailable:
                _finding(findings, "RECONSTRUCTION_RECIPE_INPUTS_UNAVAILABLE", "warning",
                         "reconstruction_recipe", recipe_id,
                         "One or more declared artifact inputs are missing, corrupt, unsafe, or unavailable",
                         "all declared artifact inputs available", unavailable)
            else:
                _finding(findings, "RECONSTRUCTION_RECIPE_INPUTS_AVAILABLE", "info",
                         "reconstruction_recipe", recipe_id,
                         "All declared artifact inputs are present and size-valid; database-native inputs and handler/tool availability are not evaluated",
                         profile_dependent=True)

    findings.sort(key=lambda item: (
        _SEVERITY_ORDER[item.severity], item.subject_type, item.subject_id, item.code
    ))
    return VerificationReport(profile, tuple(findings))

