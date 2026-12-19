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
    windows = PureWindowsPath(relative_path)
    posix = PurePosixPath(relative_path.replace("\\", "/"))
    if windows.is_absolute() or windows.drive or posix.is_absolute():
        return None, "absolute, drive-qualified, or UNC artifact paths are forbidden"
    if any(part in {"", ".", ".."} for part in posix.parts):
        return None, "artifact path contains an unsafe path component"

    resolved_root = root.resolve(strict=True)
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

    findings.sort(key=lambda item: (
        _SEVERITY_ORDER[item.severity], item.subject_type, item.subject_id, item.code
    ))
    return VerificationReport(profile, tuple(findings))
