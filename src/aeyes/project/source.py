"""Verified source-location relocation without changing source identity."""
from __future__ import annotations

import json
import logging
import os
import sqlite3
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from aeyes.project.fingerprint import (
    SourceChangedError,
    SourceFingerprint,
    fingerprint_file,
)


class SourceIdentityMismatchError(ValueError):
    """Raised when a candidate file does not match a recorded source revision."""


@dataclass(frozen=True, slots=True)
class SourceRelocationResult:
    source_revision_id: str
    location_id: str
    path: Path
    previous_current_path: str | None
    fingerprint: SourceFingerprint


def _snapshot(path: Path) -> os.stat_result:
    return path.stat()


def _same_snapshot(before: os.stat_result, after: os.stat_result) -> bool:
    return (
        before.st_size == after.st_size
        and before.st_mtime_ns == after.st_mtime_ns
        and before.st_dev == after.st_dev
        and before.st_ino == after.st_ino
        and before.st_ctime_ns == after.st_ctime_ns
    )


@contextmanager
def _write_scope(connection: sqlite3.Connection) -> Iterator[None]:
    if connection.in_transaction:
        savepoint = f"source_relocation_{uuid.uuid4().hex}"
        connection.execute(f"SAVEPOINT {savepoint}")
        try:
            yield
            connection.execute(f"RELEASE SAVEPOINT {savepoint}")
        except BaseException:
            connection.execute(f"ROLLBACK TO SAVEPOINT {savepoint}")
            connection.execute(f"RELEASE SAVEPOINT {savepoint}")
            raise
    else:
        connection.execute("BEGIN IMMEDIATE")
        try:
            yield
            connection.commit()
        except BaseException:
            connection.rollback()
            raise


def relocate_source_location(
    connection: sqlite3.Connection,
    new_path: str | Path,
    *,
    source_revision_id: str | None = None,
) -> SourceRelocationResult:
    """Register a verified new locator for the same immutable source revision."""
    path = Path(new_path).expanduser().resolve(strict=True)
    if not path.is_file():
        raise FileNotFoundError(f"Source media path is not a regular file: {path}")

    implicit = source_revision_id is None
    if implicit:
        active = connection.execute(
            """SELECT active_source_revision_id FROM project
               WHERE active_source_revision_id IS NOT NULL"""
        ).fetchall()
        if len(active) != 1:
            raise ValueError("project database must have exactly one active source revision")
        source_revision_id = active[0][0]

    source = connection.execute(
        """SELECT project_id,file_size,sampled_fingerprint,fingerprint_algorithm,
                  full_sha256,verification_status
           FROM source_media_revision WHERE source_revision_id=?""",
        (source_revision_id,),
    ).fetchone()
    if source is None:
        raise ValueError(f"Unknown source revision: {source_revision_id}")
    if source[5] != "verified":
        raise ValueError("only a verified source revision can be relocated")
    if source[3] != "sampled-sha256-v1" or not source[2]:
        raise ValueError("source revision does not have a supported sampled fingerprint")

    before = _snapshot(path)
    full_pin = source[4] or _observed_full_pin(connection, source_revision_id)
    fingerprint = fingerprint_file(path, include_full_sha256=bool(full_pin))
    after = _snapshot(path)
    if not _same_snapshot(before, after):
        raise SourceChangedError("Candidate source changed while it was being fingerprinted")

    if fingerprint.file_size != source[1] or fingerprint.sampled_sha256 != source[2]:
        raise SourceIdentityMismatchError(
            "Candidate file does not match the recorded source size and sampled fingerprint"
        )
    if full_pin and fingerprint.full_sha256 != full_pin:
        raise SourceIdentityMismatchError("Candidate file does not match the recorded full SHA-256")

    verified_at = datetime.now(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")
    new_location_id = str(uuid.uuid4())
    previous_current_path: str | None = None

    with _write_scope(connection):
        current_source = connection.execute(
            """SELECT project_id,file_size,sampled_fingerprint,fingerprint_algorithm,
                      full_sha256,verification_status
               FROM source_media_revision WHERE source_revision_id=?""",
            (source_revision_id,),
        ).fetchone()
        if implicit and not connection.execute(
            "SELECT 1 FROM project WHERE project_id=? AND active_source_revision_id=?",
            (source[0], source_revision_id),
        ).fetchone():
            raise SourceIdentityMismatchError("Active source changed during relocation")
        if current_source != source:
            raise SourceIdentityMismatchError("Source revision changed during relocation")

        current = connection.execute(
            """SELECT location_id,path FROM source_media_location
               WHERE source_revision_id=? AND is_current=1""",
            (source_revision_id,),
        ).fetchone()
        if current is not None:
            previous_current_path = current[1]

        existing = connection.execute(
            """SELECT location_id FROM source_media_location
               WHERE source_revision_id=? AND path=?""",
            (source_revision_id, str(path)),
        ).fetchone()

        if current is not None and current[0] != (existing[0] if existing else None):
            connection.execute(
                """UPDATE source_media_location SET is_current=0
                   WHERE location_id=?""",
                (current[0],),
            )

        if existing is None:
            location_id = new_location_id
            connection.execute(
                """INSERT INTO source_media_location(
                       location_id,source_revision_id,path,is_current,verified_at
                   ) VALUES (?,?,?,?,?)""",
                (location_id, source_revision_id, str(path), 1, verified_at),
            )
        else:
            location_id = existing[0]
            connection.execute(
                """UPDATE source_media_location
                   SET is_current=1,verified_at=? WHERE location_id=?""",
                (verified_at, location_id),
            )

        if not _same_snapshot(before, _snapshot(path)):
            raise SourceChangedError("Candidate source changed before relocation committed")
        record_source_snapshot(connection, location_id, before, fingerprint)

    return SourceRelocationResult(
        source_revision_id=source_revision_id,
        location_id=location_id,
        path=path,
        previous_current_path=previous_current_path,
        fingerprint=fingerprint,
    )



@dataclass(frozen=True, slots=True)
class RegisteredSourcePin:
    """Identity recorded for a revision, with the check performed this time."""

    file_size: int
    algorithm: str
    sampled_sha256: str
    full_sha256: str | None
    verification: str


def _metadata(info):
    return info.st_size, info.st_mtime_ns, info.st_dev, info.st_ino, info.st_ctime_ns


def _has_source_snapshots(db):
    return db.execute("SELECT 1 FROM sqlite_schema WHERE name='source_location_snapshot'").fetchone()


def record_source_snapshot(db, location_id, info, fingerprint):
    db.execute("""
        CREATE TABLE IF NOT EXISTS source_location_snapshot (
            sequence INTEGER PRIMARY KEY,
            location_id TEXT NOT NULL REFERENCES source_media_location(location_id),
            metadata_json TEXT NOT NULL,
            verification TEXT NOT NULL CHECK(verification IN ('sampled-sha256','full-sha256')),
            full_sha256 TEXT,
            checked_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
        )
    """)
    db.execute("""
        INSERT INTO source_location_snapshot(location_id,metadata_json,verification,full_sha256)
        VALUES (?,?,?,?)
    """, (location_id, json.dumps(_metadata(info)),
          "full-sha256" if fingerprint.full_sha256 else "sampled-sha256", fingerprint.full_sha256))


def verify_registered_source(db, stream, path, *, establish=False):
    """Check registered location metadata; qualify an older locator once when writable."""
    path = Path(path).resolve(strict=True)
    if not path.is_file():
        raise ValueError("Registered source is not a regular file")
    before = path.stat()
    if stream["verification_status"] != "verified" or before.st_size != stream["file_size"]:
        raise ValueError("Source media differs from the pinned source revision")
    location = db.execute("""
        SELECT location_id FROM source_media_location
        WHERE source_revision_id=? AND path=? AND is_current=1
    """, (stream["source_revision_id"], str(path))).fetchone()
    if location is None:
        raise ValueError("Use the registered source location or verify its relocation first")
    stored = None
    if _has_source_snapshots(db):
        stored = db.execute("""
            SELECT metadata_json FROM source_location_snapshot WHERE location_id=?
            ORDER BY sequence DESC LIMIT 1
        """, (location[0],)).fetchone()
    policy = source_verification_policy(db, stream["project_id"])
    if stored:
        if tuple(json.loads(stored[0])) != _metadata(before):
            raise ValueError("Metadata differs from the pinned source revision. Verify the source or register a new revision.")
        verification = "registered-metadata"
        if policy == "full-sha256":
            expected = db.execute("""
                SELECT full_sha256 FROM source_location_snapshot WHERE location_id=?
                AND full_sha256 IS NOT NULL ORDER BY sequence DESC LIMIT 1
            """, (location[0],)).fetchone()
            if not stream["full_sha256"] and expected is None:
                raise ValueError("Verify this source in full once before using the full verification policy")
            _verify_revision_content(stream, path, before, full=True, expected_full=expected[0] if expected else None)
            verification = "full-sha256"
    else:
        fingerprint = _verify_revision_content(stream, path, before, full=bool(stream["full_sha256"]))
        verification = "full-sha256" if fingerprint.full_sha256 else "sampled-sha256"
        if establish:
            with _write_scope(db):
                if not _same_snapshot(before, path.stat()) or not db.execute("""
                    SELECT 1 FROM source_media_location WHERE location_id=? AND is_current=1
                """, (location[0],)).fetchone():
                    raise SourceChangedError("Source changed before the verification checkpoint")
                record_source_snapshot(db, location[0], before, fingerprint)
    logging.getLogger(__name__).info("Native source check %s: revision %s",
                                     verification, stream["source_revision_id"])
    return path, before, RegisteredSourcePin(
        stream["file_size"], stream["fingerprint_algorithm"], stream["sampled_fingerprint"],
        stream["full_sha256"], verification,
    )


def _verify_revision_content(source, path, before, *, full, expected_full=None):
    fingerprint = fingerprint_file(path, include_full_sha256=full)
    expected = expected_full or source["full_sha256"]
    if (fingerprint.file_size != source["file_size"]
            or fingerprint.sampled_sha256 != source["sampled_fingerprint"]
            or fingerprint.algorithm != source["fingerprint_algorithm"]
            or (expected is not None and fingerprint.full_sha256 != expected)
            or not _same_snapshot(before, path.stat())):
        raise SourceIdentityMismatchError("Source media differs from the pinned source revision")
    return fingerprint


def _observed_full_pin(db, revision_id):
    if _has_source_snapshots(db):
        prior = db.execute("""
            SELECT s.full_sha256 FROM source_location_snapshot s
            JOIN source_media_location l USING(location_id)
            WHERE l.source_revision_id=? AND s.full_sha256 IS NOT NULL
            ORDER BY s.sequence DESC LIMIT 1
        """, (revision_id,)).fetchone()
        return prior[0] if prior else None
    return None


def verify_source_in_full(db, revision_id):
    row = db.execute("""
        SELECT r.*,l.location_id,l.path FROM source_media_revision r
        JOIN source_media_location l USING(source_revision_id)
        WHERE r.source_revision_id=? AND l.is_current=1 AND r.verification_status='verified'
    """, (revision_id,)).fetchone()
    if row is None:
        raise ValueError("Select a registered source with a current location")
    expected = _observed_full_pin(db, revision_id)
    path = Path(row["path"]).resolve(strict=True)
    before = path.stat()
    fingerprint = _verify_revision_content(row, path, before, full=True, expected_full=expected)
    if not (expected or row["full_sha256"]) and _has_source_snapshots(db):
        snapshot = db.execute("""
            SELECT metadata_json FROM source_location_snapshot WHERE location_id=?
            ORDER BY sequence DESC LIMIT 1
        """, (row["location_id"],)).fetchone()
        if snapshot is not None and tuple(json.loads(snapshot[0])) != _metadata(before):
            raise SourceIdentityMismatchError(
                "Metadata changed and no prior full digest can establish identity. Register a new revision."
            )
    with _write_scope(db):
        if not _same_snapshot(before, path.stat()) or not db.execute("""
            SELECT 1 FROM source_media_location WHERE location_id=? AND is_current=1
        """, (row["location_id"],)).fetchone():
            raise SourceChangedError("Source changed before the verification checkpoint")
        record_source_snapshot(db, row["location_id"], before, fingerprint)
    return fingerprint, bool(expected or row["full_sha256"])


def source_verification_policy(db, project_id):
    if db.execute("SELECT 1 FROM sqlite_schema WHERE name='project_source_policy'").fetchone():
        row = db.execute("SELECT policy FROM project_source_policy WHERE project_id=?", (project_id,)).fetchone()
        if row is not None:
            return row[0]
    return "registered-metadata"


def set_source_verification_policy(db, project_id, policy):
    if policy not in {"registered-metadata", "full-sha256"}:
        raise ValueError("Select a supported source verification policy")
    with _write_scope(db):
        db.execute("""
            CREATE TABLE IF NOT EXISTS project_source_policy(
                project_id TEXT PRIMARY KEY REFERENCES project(project_id),
                policy TEXT NOT NULL CHECK(policy IN ('registered-metadata','full-sha256'))
            )
        """)
        db.execute("""
            INSERT INTO project_source_policy VALUES (?,?)
            ON CONFLICT(project_id) DO UPDATE SET policy=excluded.policy
        """, (project_id, policy))
