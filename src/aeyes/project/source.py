"""Verified source-location relocation without changing source identity."""
from __future__ import annotations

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
    fingerprint = fingerprint_file(
        path, include_full_sha256=bool(source[4])
    )
    after = _snapshot(path)
    if not _same_snapshot(before, after):
        raise SourceChangedError("Candidate source changed while it was being fingerprinted")

    if fingerprint.file_size != source[1] or fingerprint.sampled_sha256 != source[2]:
        raise SourceIdentityMismatchError(
            "Candidate file does not match the recorded source size and sampled fingerprint"
        )
    if source[4] and fingerprint.full_sha256 != source[4]:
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

    return SourceRelocationResult(
        source_revision_id=source_revision_id,
        location_id=location_id,
        path=path,
        previous_current_path=previous_current_path,
        fingerprint=fingerprint,
    )

