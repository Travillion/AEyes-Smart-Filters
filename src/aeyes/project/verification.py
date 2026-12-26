"""Read-only structural and semantic verification for .aeyes project databases."""
from __future__ import annotations

import json
import sqlite3
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from fractions import Fraction
from pathlib import Path
from typing import Any

from .artifact_policy import DISPOSABLE_ROLES, conflicting_locators, locator_key, observe
from .database import SCHEMA_VERSION, read_snapshot, reference_schema, supplemental_guards
from .editorial import validate_editorial_chain
from .fingerprint import SourceChangedError, fingerprint_file
from .hashing import unique_object
from .pass2_editorial import AmbiguousPass2Error, _validate_stored_result
from .pass2_evidence import check_pass2_editorial_schema, decode_evidence_issues
from .reconstruction import dependency_order
from .semantics import (
    block_builder_hash,
    frame_set_hash,
    handoff_hash,
    pass2_config_hash,
    pass2_result_hash,
    range_selection_hash,
)
from .source import source_snapshot_state, verify_accepted_content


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

    @property
    def movie_ready(self) -> bool:
        return self.ok and not any(f.code in {
            "PROJECT_NOT_CREATED", "PROJECT_ACTIVE_SOURCE_MISSING", "PROJECT_NO_VIDEO_STREAM"
        } for f in self.findings)

    def to_dict(self) -> dict[str, Any]:
        return {
            "profile": self.profile,
            "ok": self.ok,
            "movie_ready": self.movie_ready,
            "findings": [asdict(item) for item in self.findings],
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


def _valid_reason(reason):
    return isinstance(reason, str) and bool(reason.strip()) and len(reason) <= 300


def _response_items(text):
    payload = json.loads(text, object_pairs_hook=unique_object)
    if not isinstance(payload, dict) or set(payload) != {"frame_assessments"}:
        raise ValueError("response must contain only frame_assessments")
    items = payload["frame_assessments"]
    if not isinstance(items, list) or not all(isinstance(item, dict) for item in items):
        raise ValueError("frame_assessments must be an array of objects")
    return items


def _invocation_targets(connection, invocation_id):
    return _rows(connection, """
        SELECT f.*, c.source_revision_id, c.stream_id, c.pts,
               v.time_base_num, v.time_base_den, a.requested_time_num, a.requested_time_den,
               a.actual_pts, a.status AS acquisition_status, a.frame_id AS acquired_frame_id,
               a.source_revision_id AS acquired_source_revision_id
        FROM invocation_frame f JOIN model_invocation i USING(invocation_id)
        JOIN model_run r USING(model_run_id)
        JOIN frame_set_member m ON m.frame_set_id=r.input_frame_set_id AND m.frame_id=f.frame_id
        JOIN canonical_frame c ON c.frame_id=f.frame_id
        JOIN video_stream v ON v.stream_id=c.stream_id
        LEFT JOIN frame_acquisition a ON a.acquisition_id=f.acquisition_id
        WHERE f.invocation_id=? ORDER BY m.ordinal
    """, (invocation_id,))


def _check_response(connection, attempt):
    items = _response_items(attempt["response_text"])
    frames = _invocation_targets(connection, attempt["invocation_id"])
    if not frames or len(items) != len(frames):
        raise ValueError("frame count")
    targets = {item["frame_id"]: item for item in items}
    if list(targets) != [f["frame_id"] for f in frames]:
        raise ValueError("missing, duplicate or out-of-order target")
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
            if (set(item) != {"frame_id", "visible", "reason"} or not _valid_reason(item["reason"])
                    or len(rows) != 1 or rows[0]["visible"] not in (0, 1)
                    or item["visible"] is not bool(rows[0]["visible"])):
                raise ValueError("visibility")
        else:
            categories = item["category_assessments"]
            if (set(item) != {"frame_id", "category_assessments"} or not isinstance(categories, list)
                    or any(set(c) != {"category", "assessment", "reason"} or not _valid_reason(c["reason"])
                           for c in categories)
                    or len({c["category"] for c in categories}) != len(categories)
                    or any(c["assessment"] not in ("qualifying", "suspicious") for c in categories)
                    or sorted(c["category"] for c in categories) != sorted(r["name"] for r in rows)):
                raise ValueError("taxonomy findings")
    return items, frames


@dataclass(frozen=True, slots=True)
class LegacyResponseTarget:
    """One ordered target from a matched legacy submission and acquisition."""

    submitted_id: str
    acquisition_id: str
    pts: int
    time_base: Fraction
    requested_time: Fraction


@read_snapshot
def compare_legacy_response(
    connection: sqlite3.Connection,
    invocation_id: str,
    *,
    source_revision_id: str,
    stream_id: str,
    response_text: str,
    targets: Sequence[LegacyResponseTarget],
) -> None:
    """Check one DSA or Pass 1 v3 response against a completed v1 invocation.

    Supply source, stream and acquisition IDs established independently from the
    submitted evidence, with targets in original submission order. This checks
    response attribution and content. File identity, decoder equivalence and
    taxonomy revision equivalence need independent evidence.
    """
    attempts = _rows(connection, """
        SELECT i.*, r.workflow_type FROM model_invocation i JOIN model_run r USING(model_run_id)
        WHERE i.invocation_id=? AND i.status='completed' AND r.workflow_type IN ('dsa','pass1')
    """, (invocation_id,))
    if not attempts:
        raise ValueError("comparison requires a completed DSA or Pass 1 invocation")
    [attempt] = attempts
    canonical, frames = _check_response(connection, attempt)
    legacy = _response_items(response_text)
    labels = [target.submitted_id for target in targets]
    if (len(targets) != len(frames)
            or not all(isinstance(label, str) and label.strip() for label in labels)
            or len(set(labels)) != len(labels)
            or [item.get("frame_id") for item in legacy] != labels):
        raise ValueError("legacy targets are missing, duplicated or out of submission order")
    if attempt["workflow_type"] == "pass1":
        from aeyes.analysis.pass1_assessment_v3 import parse_pass1_assessment_response

        parse_pass1_assessment_response(response_text, labels)
        if _rows(connection, """
            SELECT 1 FROM model_assessment a JOIN invocation_frame f USING(invocation_frame_id)
            WHERE f.invocation_id=? AND a.subcategory_id IS NOT NULL LIMIT 1
        """, (invocation_id,)):
            raise ValueError("Pass 1 v3 response cannot establish a subcategory")
    for target, frame, original, stored in zip(targets, frames, legacy, canonical, strict=True):
        if (type(target.pts) is not int or not isinstance(target.time_base, Fraction)
                or not isinstance(target.requested_time, Fraction)):
            raise ValueError("legacy target requires integer PTS and exact rational timing")
        if (frame["source_revision_id"] != source_revision_id or frame["stream_id"] != stream_id
                or frame["acquired_source_revision_id"] != source_revision_id
                or frame["acquired_frame_id"] != frame["frame_id"]
                or frame["acquisition_id"] != target.acquisition_id
                or frame["acquisition_status"] != "acquired"
                or frame["pts"] != target.pts or frame["actual_pts"] != target.pts
                or Fraction(frame["time_base_num"], frame["time_base_den"]) != target.time_base
                or frame["requested_time_num"] is None
                or Fraction(frame["requested_time_num"], frame["requested_time_den"])
                != target.requested_time):
            raise ValueError(f"legacy target {target.submitted_id!r} does not match the acquisition")
        if (original != {**stored, "frame_id": target.submitted_id}
                or ("visible" in original and type(original["visible"]) is not bool)):
            raise ValueError(f"legacy target {target.submitted_id!r} differs from the stored response")


@read_snapshot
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

    definitions, columns, identities = reference_schema()
    tables = set(columns)
    try:
        actual = {(r[0], r[1]): r[2] for r in _rows(
            connection, "SELECT type,name,sql FROM sqlite_master WHERE sql IS NOT NULL"
        )}
        additions = {("trigger", statement.split()[2]) for statement in supplemental_guards()}
        legacy = not additions.intersection(actual)
        if legacy and ("table", "schema_migration") in actual:
            _finding(findings, "SCHEMA_LEGACY_GUARDS", "warning", "schema", "v1",
                     "Original v1 requires the supported writer for connection-local protections")
        for key, sql in definitions.items():
            kind, name = key
            if legacy and key in additions:
                continue
            if key not in actual:
                _finding(findings, f"SCHEMA_{kind.upper()}_MISSING", "error", "schema", name,
                         "Required schema object is missing")
            elif actual[key] != sql:
                _finding(findings, f"SCHEMA_{kind.upper()}_CHANGED", "error", "schema", name,
                         "SQL definition differs from the packaged schema")
                if kind == "table":
                    fields = {r[1] for r in _rows(connection, f"PRAGMA table_info({name})")}
                    for field in sorted(columns[name] - fields):
                        _finding(findings, "SCHEMA_COLUMN_MISSING", "error", "schema",
                                 f"{name}.{field}", "Required schema column is missing")
        if any(f.code.startswith("SCHEMA_TABLE") for f in findings):
            return VerificationReport(profile, tuple(findings))
        versions = [r[0] for r in _rows(connection, "SELECT version FROM schema_migration")]
        if versions != [SCHEMA_VERSION]:
            _finding(findings, "SCHEMA_VERSION_UNSUPPORTED", "error", "schema", "migration",
                     "Migration history does not match this verifier", [SCHEMA_VERSION], versions)
            return VerificationReport(profile, tuple(findings))
        for table, keys in identities.items():
            for key in keys:
                if connection.execute(f"""SELECT 1 FROM {table} WHERE typeof({key})<>'text'
                        OR trim({key})='' OR instr({key},char(0))>0 LIMIT 1""").fetchone():
                    _finding(findings, "INVALID_IDENTITY", "error", "schema", f"{table}.{key}",
                             "Missing, empty or invalid text identity")
        projects = _rows(connection, "SELECT * FROM project")
        if not projects:
            _finding(findings, "PROJECT_NOT_CREATED", "warning", "project", "database",
                     "Schema only. No movie project has been created")
        elif len(projects) != 1 or projects[0]["format_version"] != SCHEMA_VERSION:
            _finding(findings, "PROJECT_FORMAT_INVALID", "error", "project", "database",
                     "Expected one movie project in format v1")
        elif not connection.execute(
            "SELECT 1 FROM project JOIN video_stream ON source_revision_id=active_source_revision_id"
        ).fetchone():
            _finding(findings, "PROJECT_NO_VIDEO_STREAM", "warning", "project", projects[0]["project_id"],
                     "No active video stream is registered")
        if any(f.code == "INVALID_IDENTITY" for f in findings):
            return VerificationReport(profile, tuple(findings))
    except sqlite3.DatabaseError as exc:
        _finding(findings, "SCHEMA_INSPECTION_FAILED", "error", "schema", "main", str(exc))
        return VerificationReport(profile, tuple(findings))

    for table, key in (("frame_set", "frame_set_id"), ("range_selection", "range_selection_id"),
                       ("canonical_frame", "frame_id"), ("artifact", "artifact_id"), ("handoff", "handoff_id")):
        for row in _rows(connection, f"""
            SELECT t.{key} FROM {table} t JOIN source_media_revision s USING(source_revision_id)
            WHERE s.project_id<>t.project_id
        """):
            _finding(findings, "SOURCE_OWNER_MISMATCH", "error", table, row[0], "Foreign source revision")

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
            links = {}
            for link in _rows(connection, """
                SELECT l.frame_id,l.range_entry_id FROM handoff_frame_range l
                JOIN range_selection_entry e USING(range_entry_id)
                WHERE l.handoff_id=? ORDER BY e.ordinal
            """, (handoff["handoff_id"],)):
                links.setdefault(link["frame_id"], []).append(link["range_entry_id"])
            normalized_frames = [
                dict(frame, range_entry_ids=links.get(frame["frame_id"], [])) for frame in frames
            ]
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
            choices = dict(connection.execute(
                "SELECT frame_id,decision FROM block_builder_decision WHERE block_builder_revision_id=?",
                (revision["block_builder_revision_id"],),
            ))
            total_decisions = len(choices)
            for ordinal, frame in enumerate(handoff_frames):
                key = frame["frame_id"]
                if key not in choices:
                    missing.append(key)
                else:
                    decisions.append({"ordinal": ordinal, "frame_id": key, "decision": choices[key]})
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
                   OR NOT EXISTS (SELECT 1 FROM taxonomy_revision t
                                  WHERE t.taxonomy_revision_id=review_scope.taxonomy_revision_id)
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

    if {"dsa_request", "model_run"} <= tables:
        dsa_mismatches = _rows(
            connection,
            """SELECT d.dsa_request_id
               FROM dsa_request d
               LEFT JOIN model_run m ON m.dsa_request_id=d.dsa_request_id
               JOIN dsa_target_revision tr ON tr.target_revision_id=d.target_revision_id
               JOIN dsa_target t USING(target_id)
               WHERE t.project_id<>d.project_id OR (m.model_run_id IS NULL AND d.status NOT IN ('pending','failed','cancelled'))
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
               JOIN pass1_scan_profile_revision pr ON pr.profile_revision_id=p.profile_revision_id
               JOIN pass1_scan_profile t USING(profile_id)
               WHERE t.project_id<>p.project_id OR (m.model_run_id IS NULL AND p.status NOT IN ('pending','failed','cancelled'))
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

        corrections = {
            row[0]: {row[1]} for row in connection.execute("""
                SELECT human_assessment_id,supersedes_assessment_id FROM human_assessment
                WHERE supersedes_assessment_id IS NOT NULL
            """)
        }
        for identity in sorted(dependency_order(corrections)[1]):
            _finding(findings, "HUMAN_ASSESSMENT_SUPERSESSION_CYCLE", "error",
                     "human_assessment", identity, "Human assessment correction history contains a cycle")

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
                    else:
                        from .reconstruction_evidence import validated_inputs
                        from .reconstruction_handlers import MAX_EXPORT_BYTES

                        validated_inputs(connection, row["project_id"], state)
                        if state["byte_length"] is not None and not 0 < state["byte_length"] <= MAX_EXPORT_BYTES:
                            raise ValueError("invalid reconstruction size")
                        if connection.execute("""
                            SELECT 1 FROM artifact WHERE artifact_id=? OR
                            (project_id=? AND lower(replace(relative_path,char(92),'/'))=lower(?))
                        """, (state["output_artifact_id"], row["project_id"], state["relative_path"])).fetchone():
                            raise ValueError("premature or conflicting artifact registration")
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
            """SELECT s.*, l.path AS current_path, l.verified_at AS current_verified_at,
                      l.location_id AS current_location_id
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
            before = path.stat()
            changed, acceptance = source_snapshot_state(connection, source["current_location_id"], before)
            if acceptance and not changed:
                try:
                    verify_accepted_content(
                        path, before, acceptance, full=(profile == "deep" and bool(acceptance["full_sha256"])),
                    )
                except (OSError, ValueError, SourceChangedError) as exc:
                    _finding(findings, "SOURCE_ACCEPTED_SNAPSHOT_MISMATCH", "error", "source_revision",
                             source["source_revision_id"], str(exc))
                else:
                    _finding(findings, "SOURCE_USER_ASSERTED_COMPATIBILITY", "info", "source_revision",
                             source["source_revision_id"],
                             "The current snapshot matches the source changes accepted by the user.",
                             actual=acceptance["acceptance_id"])
                continue
            if changed:
                _finding(findings, "SOURCE_SNAPSHOT_CHANGED", "error", "source_revision",
                         source["source_revision_id"],
                         "Review Accept source changes in Movie or register a new source revision.")
                continue
            actual_size = before.st_size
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
        conflicts = conflicting_locators(artifact_rows)
        for row in artifact_rows:
            try:
                locator_key(row["relative_path"])
                if row["artifact_id"] in conflicts:
                    raise ValueError("ambiguous artifact locator")
            except ValueError as exc:
                _finding(findings, "ARTIFACT_PATH_INVALID", "error", "artifact", row["artifact_id"], str(exc))
        if artifact_rows and asset_root is None:
            _finding(findings, "ARTIFACT_PATH_CHECK_SKIPPED", "info", "artifacts", "all",
                     "Asset root was not supplied; external artifact checks were skipped",
                     profile_dependent=True)
            artifact_observations = {row["artifact_id"]: None for row in artifact_rows}
        elif artifact_rows:
            root = Path(asset_root)
            if not root.is_dir():
                optional = all(a["role"] in DISPOSABLE_ROLES for a in artifact_rows)
                _finding(findings, "ASSET_ROOT_UNAVAILABLE", "warning" if optional else "error", "asset_root",
                         str(root), "Configured asset root is unavailable")
                artifact_observations = {
                    row["artifact_id"]: "unavailable" for row in artifact_rows
                }
            else:
                for artifact in artifact_rows:
                    artifact_id = artifact["artifact_id"]
                    actual_size, actual_digest, problem = observe(
                        root, artifact["relative_path"], digest=bool(profile == "deep" and artifact["sha256"])
                    )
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
        from .reconstruction_evidence import validate_builtin

        invalid_recipes = set()
        graph = {}
        recipe_inputs: dict[str, list[str]] = {}
        edge_groups = {}
        for edge in _rows(connection, """
            SELECT d.*,a.project_id AS input_project_id FROM artifact_dependency d
            JOIN artifact a ON a.artifact_id=d.input_artifact_id ORDER BY d.input_artifact_id
        """):
            edge_groups.setdefault(edge["recipe_id"], []).append(edge)
        for recipe in recipes:
            recipe_id = recipe["recipe_id"]
            if not isinstance(recipe["recipe_type"], str) or not recipe["recipe_type"].strip():
                _finding(findings, "RECONSTRUCTION_RECIPE_TYPE_INVALID", "error",
                         "reconstruction_recipe", recipe_id,
                         "Reconstruction recipe type must be non-empty")
            try:
                configuration = json.loads(recipe["configuration_json"], object_pairs_hook=unique_object)
                validate_builtin(connection, recipe["output_project_id"], recipe_id, recipe["recipe_type"])
            except (TypeError, ValueError, KeyError, RecursionError) as exc:
                invalid_recipes.add(recipe_id)
                _finding(findings, "RECONSTRUCTION_RECIPE_CONFIG_INVALID", "error",
                         "reconstruction_recipe", recipe_id,
                         f"Invalid reconstruction configuration or evidence: {exc}")
            else:
                if not isinstance(configuration, dict):
                    invalid_recipes.add(recipe_id)
                    _finding(findings, "RECONSTRUCTION_RECIPE_CONFIG_INVALID", "error",
                             "reconstruction_recipe", recipe_id,
                             "Reconstruction recipe configuration must be a JSON object")

            inputs = edge_groups.get(recipe_id, [])
            recipe_inputs[recipe_id] = [row["input_artifact_id"] for row in inputs]
            graph.setdefault(recipe["output_artifact_id"], set()).update(recipe_inputs[recipe_id])
            for item in inputs:
                if item["input_project_id"] != recipe["output_project_id"]:
                    _finding(findings, "RECONSTRUCTION_DEPENDENCY_PROJECT_MISMATCH", "error",
                             "reconstruction_recipe", recipe_id,
                             "Recipe input and output artifacts belong to different projects",
                             recipe["output_project_id"], item["input_project_id"])

        _, cycles = dependency_order(graph)
        for output_id in sorted(cycles):
            _finding(findings, "RECONSTRUCTION_DEPENDENCY_CYCLE", "error", "artifact", output_id,
                     "Artifact reconstruction dependencies contain a cycle")

        for recipe in recipes:
            recipe_id = recipe["recipe_id"]
            output_id = recipe["output_artifact_id"]
            if recipe_id in invalid_recipes or output_id in cycles:
                continue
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

    _verify_pass2_editorial(connection, findings)

    findings.sort(key=lambda item: (
        _SEVERITY_ORDER[item.severity], item.subject_type, item.subject_id, item.code
    ))
    return VerificationReport(profile, tuple(findings))



def _verify_pass2_editorial(connection, findings):
    try:
        installed = check_pass2_editorial_schema(connection)
    except sqlite3.DatabaseError as exc:
        _finding(findings, "PASS2_EDITORIAL_SCHEMA_INVALID", "error", "schema", "pass2", str(exc))
        return
    if not installed:
        return
    for identity, message in decode_evidence_issues(connection):
        _finding(findings, "PASS2_DECODE_EVIDENCE_INVALID", "error", "pass2_decode", identity, message)
    for (identity,) in connection.execute("SELECT result_id FROM pass2_editorial_result"):
        try:
            _validate_stored_result(connection, identity)
        except AmbiguousPass2Error as exc:
            # Later observations can block a previously recorded result.
            try:
                _validate_stored_result(connection, identity, check_known_ambiguity=False)
            except (ValueError, TypeError, LookupError, OverflowError, ZeroDivisionError) as invalid:
                _finding(findings, "PASS2_EDITORIAL_RESULT_INVALID", "error",
                         "pass2_editorial_result", identity, str(invalid))
            else:
                _finding(findings, "PASS2_EDITORIAL_AMBIGUOUS_PTS", "warning",
                         "pass2_editorial_result", identity, str(exc))
        except (ValueError, TypeError, LookupError, OverflowError, ZeroDivisionError) as exc:
            _finding(findings, "PASS2_EDITORIAL_RESULT_INVALID", "error",
                     "pass2_editorial_result", identity, str(exc))
