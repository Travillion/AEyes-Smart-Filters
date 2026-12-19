"""Read-only structural and semantic verification for .aeyes project databases."""
from __future__ import annotations

import hashlib
import sqlite3
import stat
from dataclasses import asdict, dataclass
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any

from .database import SCHEMA_VERSION
from .fingerprint import SourceChangedError, fingerprint_file
from .semantics import (
    block_builder_hash,
    frame_set_hash,
    handoff_hash,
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
                    "inclusive-pts-v1", [dict(row) for row in entries],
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
            """SELECT p.pass2_run_id, p.handoff_id, p.block_builder_revision_id,
                      p.handoff_hash, p.block_builder_hash, h.status AS handoff_status,
                      h.semantic_hash AS actual_handoff_hash, b.status AS builder_status,
                      b.semantic_hash AS actual_builder_hash, b.handoff_id AS builder_handoff_id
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


    if {"invocation_frame", "model_invocation", "model_run", "frame_acquisition"} <= tables:
        mismatches = _rows(
            connection,
            """SELECT f.invocation_frame_id, f.frame_id, f.acquisition_id,
                      r.source_revision_id
               FROM invocation_frame f
               JOIN model_invocation i ON i.invocation_id=f.invocation_id
               JOIN model_run r ON r.model_run_id=i.model_run_id
               LEFT JOIN frame_acquisition a ON a.acquisition_id=f.acquisition_id
               WHERE f.processing_status='assessed'
                 AND (a.acquisition_id IS NULL OR a.frame_id<>f.frame_id
                      OR a.source_revision_id<>r.source_revision_id OR a.status<>'acquired')""",
        )
        for row in mismatches:
            _finding(findings, "INVOCATION_ACQUISITION_MISMATCH", "error",
                     "invocation_frame", row["invocation_frame_id"],
                     "Assessed invocation frame does not pin its exact acquired source frame")

    if {"run_frame_coverage", "model_run", "frame_set_member", "invocation_frame", "model_invocation"} <= tables:
        bad_coverage = _rows(
            connection,
            """SELECT c.coverage_id, c.model_run_id, c.frame_id
               FROM run_frame_coverage c
               JOIN model_run r ON r.model_run_id=c.model_run_id
               LEFT JOIN frame_set_member m
                 ON m.frame_set_id=r.input_frame_set_id AND m.frame_id=c.frame_id
               LEFT JOIN invocation_frame f
                 ON f.invocation_frame_id=c.invocation_frame_id
               LEFT JOIN model_invocation i ON i.invocation_id=f.invocation_id
               WHERE m.frame_id IS NULL
                  OR (c.status='completed' AND (
                      f.frame_id IS NULL OR f.frame_id<>c.frame_id
                      OR f.processing_status<>'assessed' OR i.model_run_id<>c.model_run_id
                  ))""",
        )
        for row in bad_coverage:
            _finding(findings, "RUN_COVERAGE_INVALID", "error", "coverage",
                     row["coverage_id"], "Coverage does not resolve to an assessed input frame in the same run")

    if {"project", "source_media_revision"} <= tables:
        invalid_active = _rows(
            connection,
            """SELECT p.project_id, p.active_source_revision_id
               FROM project p LEFT JOIN source_media_revision s
                 ON s.source_revision_id=p.active_source_revision_id
               WHERE p.active_source_revision_id IS NOT NULL
                 AND (s.source_revision_id IS NULL OR s.project_id<>p.project_id
                      OR s.verification_status<>'verified')""",
        )
        for row in invalid_active:
            _finding(findings, "ACTIVE_SOURCE_REVISION_INVALID", "error", "project",
                     row["project_id"], "Active source revision is missing, unverified, or belongs to another project")


    if {"pass2_run", "pass2_boundary_task", "pass2_boundary_result", "pass2_cut_interval"} <= tables:
        unresolved = _rows(
            connection,
            """SELECT p.pass2_run_id, t.boundary_task_id
               FROM pass2_run p JOIN pass2_boundary_task t ON t.pass2_run_id=p.pass2_run_id
               WHERE p.status='completed'
                 AND NOT EXISTS (
                   SELECT 1 FROM pass2_boundary_result r
                   WHERE r.boundary_task_id=t.boundary_task_id
                 )""",
        )
        for row in unresolved:
            _finding(findings, "PASS2_COMPLETED_WITH_UNRESOLVED_BOUNDARY", "error",
                     "pass2_run", row["pass2_run_id"],
                     "Completed Pass 2 run contains a boundary task without a result",
                     "boundary result", row["boundary_task_id"])
        invalid_intervals = _rows(
            connection,
            """SELECT c.cut_interval_id, c.pass2_run_id
               FROM pass2_cut_interval c
               JOIN pass2_boundary_result sr ON sr.boundary_result_id=c.start_result_id
               JOIN pass2_boundary_task st ON st.boundary_task_id=sr.boundary_task_id
               JOIN pass2_boundary_result er ON er.boundary_result_id=c.end_result_id
               JOIN pass2_boundary_task et ON et.boundary_task_id=er.boundary_task_id
               WHERE st.pass2_run_id<>c.pass2_run_id OR et.pass2_run_id<>c.pass2_run_id
                  OR st.boundary_type<>'start' OR et.boundary_type<>'end'
                  OR c.end_time_num<=c.start_time_num""",
        )
        for row in invalid_intervals:
            _finding(findings, "PASS2_CUT_INTERVAL_INVALID", "error", "cut_interval",
                     row["cut_interval_id"],
                     "Cut interval does not reference matching start/end results from its Pass 2 run")

    if {"artifact_dependency", "reconstruction_recipe"} <= tables:
        cycles = _rows(
            connection,
            """WITH RECURSIVE edges(output_id, input_id) AS (
                   SELECT r.output_artifact_id, d.input_artifact_id
                   FROM reconstruction_recipe r
                   JOIN artifact_dependency d ON d.recipe_id=r.recipe_id
               ), walk(start_id, current_id) AS (
                   SELECT output_id, input_id FROM edges
                   UNION
                   SELECT walk.start_id, edges.input_id
                   FROM walk JOIN edges ON edges.output_id=walk.current_id
               )
               SELECT DISTINCT start_id FROM walk WHERE start_id=current_id""",
        )
        for row in cycles:
            _finding(findings, "ARTIFACT_DEPENDENCY_CYCLE", "error", "artifact",
                     row["start_id"], "Reconstruction dependency graph contains a cycle")


    if "project_operation" in tables:
        for operation in _rows(connection, "SELECT * FROM project_operation"):
            operation_id = operation["operation_id"]
            if operation["status"] == "running":
                if (
                    not operation["lease_owner"] or not operation["lease_expires_at"]
                    or not operation["heartbeat_at"] or not operation["started_at"]
                    or operation["completed_at"] is not None
                ):
                    _finding(findings, "OPERATION_LEASE_INVALID", "error", "operation",
                             operation_id, "Running operation has an incomplete lease/timestamp state")
                expired = _rows(
                    connection,
                    "SELECT julianday(?) <= julianday('now')",
                    (operation["lease_expires_at"],),
                )[0][0]
                if expired:
                    _finding(findings, "OPERATION_LEASE_EXPIRED", "warning", "operation",
                             operation_id, "Operation lease has expired; inspect before recovery",
                             "lease_expires_at in the future", operation["lease_expires_at"])
            elif operation["status"] == "interrupted":
                _finding(findings, "OPERATION_INTERRUPTED", "warning", "operation",
                         operation_id, "Operation requires explicit checkpoint inspection before resuming")
            elif operation["status"] in {"completed", "failed", "cancelled"}:
                if operation["completed_at"] is None or any(
                    operation[field] is not None
                    for field in ("lease_owner", "lease_expires_at", "heartbeat_at")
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

    if "source_media_revision" in tables and "source_media_location" in tables:
        sources = _rows(
            connection,
            """SELECT s.*, l.path AS current_path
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

    if "artifact" in tables:
        if asset_root is None:
            _finding(findings, "ARTIFACT_PATH_CHECK_SKIPPED", "info", "artifacts", "all",
                     "Asset root was not supplied; external artifact checks were skipped",
                     profile_dependent=True)
        else:
            root = Path(asset_root)
            if not root.is_dir():
                _finding(findings, "ASSET_ROOT_UNAVAILABLE", "error", "asset_root",
                         str(root), "Configured asset root is unavailable")
                root = None
            for artifact in (_rows(connection, "SELECT * FROM artifact") if root is not None else []):
                resolved, problem = _verify_artifact_path(root, artifact["relative_path"])
                if problem:
                    severity = "warning" if problem == "artifact file is missing" else "error"
                    _finding(findings, "ARTIFACT_PATH_INVALID" if severity == "error" else "ARTIFACT_MISSING",
                             severity, "artifact", artifact["artifact_id"], problem)
                    continue
                actual_size = resolved.stat().st_size
                if artifact["byte_length"] is not None and actual_size != artifact["byte_length"]:
                    _finding(findings, "ARTIFACT_SIZE_MISMATCH", "error", "artifact",
                             artifact["artifact_id"], "Artifact byte length differs",
                             artifact["byte_length"], actual_size)
                    continue
                if profile == "deep" and artifact["sha256"]:
                    digest = hashlib.sha256()
                    with resolved.open("rb") as handle:
                        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                            digest.update(chunk)
                    actual_digest = digest.hexdigest()
                    if actual_digest != artifact["sha256"]:
                        _finding(findings, "ARTIFACT_DIGEST_MISMATCH", "error", "artifact",
                                 artifact["artifact_id"], "Artifact SHA-256 differs",
                                 artifact["sha256"], actual_digest)
                elif profile == "standard" and artifact["sha256"]:
                    _finding(findings, "ARTIFACT_DIGEST_CHECK_SKIPPED", "info", "artifact",
                             artifact["artifact_id"], "Artifact SHA-256 was not checked in standard profile",
                             profile_dependent=True)

    findings.sort(key=lambda item: (
        _SEVERITY_ORDER[item.severity], item.subject_type, item.subject_id, item.code
    ))
    return VerificationReport(profile, tuple(findings))
