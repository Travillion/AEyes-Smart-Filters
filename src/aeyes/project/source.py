"""Verify registered source locations while retaining immutable source identity."""
from __future__ import annotations

import json
import logging
import os
import sqlite3
import stat
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from fractions import Fraction
from pathlib import Path

from aeyes.project.fingerprint import (
    SourceChangedError,
    SourceFingerprint,
    fingerprint_file,
)
from aeyes.project.hashing import semantic_sha256
from aeyes.video.probe import FFprobeError, probe_media


class SourceIdentityMismatchError(ValueError):
    """Raised when a candidate file does not match a recorded source revision."""


class SourceSnapshotMismatchError(SourceIdentityMismatchError):
    """A registered file changed and needs explicit resolution."""

    def __init__(self, revision_id):
        self.revision_id = revision_id
        super().__init__(
            "The file snapshot differs from the pinned source revision. Review Accept source changes in Movie "
            "or register a new source revision."
        )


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
    fingerprint = fingerprint_file(path)
    if (full_pin and fingerprint.file_size == source[1]
            and fingerprint.sampled_sha256 == source[2]):
        fingerprint = fingerprint_file(path, include_full_sha256=True)
    after = _snapshot(path)
    if not _same_snapshot(before, after):
        raise SourceChangedError("Candidate source changed while it was being fingerprinted")

    if fingerprint.file_size != source[1] or fingerprint.sampled_sha256 != source[2]:
        raise SourceIdentityMismatchError(
            "Candidate file does not match the recorded source size and sampled fingerprint"
        )
    if full_pin and fingerprint.full_sha256 != full_pin:
        raise SourceIdentityMismatchError("Candidate file does not match the recorded full SHA-256")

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
            if previous_current_path == str(path) and not full_pin:
                changed, _ = source_snapshot_state(connection, current[0], before)
                if changed:
                    raise SourceSnapshotMismatchError(source_revision_id)

        location_id = _select_location(connection, source_revision_id, path, current)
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



def _select_location(db, revision_id, path, current):
    existing = db.execute("""
        SELECT location_id FROM source_media_location WHERE source_revision_id=? AND path=?
    """, (revision_id, str(path))).fetchone()
    location_id = existing[0] if existing else str(uuid.uuid4())
    if current is not None and current[0] != location_id:
        db.execute("UPDATE source_media_location SET is_current=0 WHERE location_id=?", (current[0],))
    verified_at = datetime.now(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")
    if existing:
        db.execute("""
            UPDATE source_media_location SET is_current=1,verified_at=? WHERE location_id=?
        """, (verified_at, location_id))
    else:
        db.execute("""
            INSERT INTO source_media_location(location_id,source_revision_id,path,is_current,verified_at)
            VALUES (?,?,?,?,?)
        """, (location_id, revision_id, str(path), 1, verified_at))
    return location_id


@dataclass(frozen=True, slots=True)
class RegisteredSourcePin:
    """Identity recorded for a revision, with the check performed this time."""

    file_size: int
    algorithm: str
    sampled_sha256: str
    full_sha256: str | None
    verification: str
    acceptance_id: str | None = None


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


def _latest_snapshot(db, location_id):
    if _has_source_snapshots(db):
        return db.execute("""
            SELECT sequence,metadata_json FROM source_location_snapshot WHERE location_id=?
            ORDER BY sequence DESC LIMIT 1
        """, (location_id,)).fetchone()
    return None


def _accepted_snapshot(db, location_id, snapshot):
    if not db.execute("SELECT 1 FROM sqlite_schema WHERE name='source_change_acceptance'").fetchone():
        return None
    cursor = db.cursor()
    cursor.row_factory = sqlite3.Row
    sequence = snapshot[0] if snapshot else None
    if db.execute("SELECT 1 FROM sqlite_schema WHERE name='source_relocated_acceptance'").fetchone():
        return cursor.execute("""
            SELECT a.*,f.full_sha256 FROM source_change_acceptance a
            LEFT JOIN source_accepted_full_digest f USING(acceptance_id)
            LEFT JOIN source_relocated_acceptance m USING(acceptance_id)
            WHERE (m.location_id=? AND m.prior_local_sequence IS ?)
               OR (m.acceptance_id IS NULL AND a.snapshot_sequence=?)
            ORDER BY a.rowid DESC LIMIT 1
        """, (location_id, sequence, sequence)).fetchone()
    return cursor.execute("""
        SELECT a.*,f.full_sha256 FROM source_change_acceptance a
        LEFT JOIN source_accepted_full_digest f USING(acceptance_id)
        WHERE a.snapshot_sequence=? ORDER BY a.rowid DESC LIMIT 1
    """, (sequence,)).fetchone()


def _snapshot_changed(info, snapshot, acceptance):
    expected = acceptance["metadata_json"] if acceptance else snapshot[1] if snapshot else None
    return expected is not None and tuple(json.loads(expected)) != _metadata(info)


def source_snapshot_state(db, location_id, info):
    """Return current locator state without reading movie bytes."""
    snapshot = _latest_snapshot(db, location_id)
    acceptance = _accepted_snapshot(db, location_id, snapshot)
    return _snapshot_changed(info, snapshot, acceptance), acceptance


def _current_source(db, revision_id):
    row = db.execute("""
        SELECT r.*,l.location_id,l.path FROM source_media_revision r
        JOIN source_media_location l USING(source_revision_id)
        WHERE r.source_revision_id=? AND l.is_current=1 AND r.verification_status='verified'
    """, (revision_id,)).fetchone()
    if row is None:
        raise ValueError("Select a registered source with a current location")
    return row


def _registered_pin(stream, verification, acceptance):
    return RegisteredSourcePin(
        stream["file_size"], stream["fingerprint_algorithm"], stream["sampled_fingerprint"],
        stream["full_sha256"], verification, acceptance["acceptance_id"] if acceptance else None,
    )


def verify_registered_source(db, stream, path, *, establish=False):
    """Check live bytes or metadata and return the immutable revision pin for replay."""
    path = Path(path).resolve(strict=True)
    before = path.stat()
    if not stat.S_ISREG(before.st_mode):
        raise ValueError("Registered source is not a regular file")
    if stream["verification_status"] != "verified":
        raise ValueError("Source media differs from the pinned source revision")
    revision_id = stream["source_revision_id"]
    location = db.execute("""
        SELECT location_id FROM source_media_location
        WHERE source_revision_id=? AND path=? AND is_current=1
    """, (revision_id, str(path))).fetchone()
    if location is None:
        raise ValueError("Use the registered source location or verify its relocation first")
    stored = _latest_snapshot(db, location[0])
    acceptance = _accepted_snapshot(db, location[0], stored)
    if _snapshot_changed(before, stored, acceptance):
        raise SourceSnapshotMismatchError(revision_id)
    policy = source_verification_policy(db, stream["project_id"])
    if acceptance:
        verification = "user-asserted-compatible"
        if policy == "full-sha256":
            if not acceptance["full_sha256"]:
                raise ValueError("Verify the accepted source in full once to establish its full digest")
            verify_accepted_content(path, before, acceptance, full=True)
            verification = "user-asserted-compatible/full-sha256"
    elif stored:
        verification = "registered-metadata"
        if policy == "full-sha256":
            expected = _observed_full_pin(db, revision_id)
            if not stream["full_sha256"] and expected is None:
                raise ValueError("Verify this source in full once before using the full verification policy")
            _verify_revision_content(stream, path, before, full=True, expected_full=expected)
            verification = "full-sha256"
    else:
        fingerprint = _verify_revision_content(stream, path, before, full=bool(stream["full_sha256"]))
        verification = "full-sha256" if fingerprint.full_sha256 else "sampled-sha256"
        if establish:
            with _write_scope(db):
                _check_current_snapshot(db, revision_id, location[0], path, before, stored, None)
                record_source_snapshot(db, location[0], before, fingerprint)
    logging.getLogger(__name__).info("Native source check %s: revision %s", verification, revision_id)
    return path, before, _registered_pin(stream, verification, acceptance)


def verify_accepted_content(path, before, acceptance, *, full=False):
    fingerprint = fingerprint_file(path, include_full_sha256=full)
    expected = acceptance["full_sha256"] if full else None
    if (fingerprint.sampled_sha256 != acceptance["sampled_sha256"]
            or expected and fingerprint.full_sha256 != expected
            or not _same_snapshot(before, path.stat())):
        raise SourceIdentityMismatchError("Source media differs from its accepted file snapshot")
    return fingerprint


def _check_current_snapshot(db, revision_id, location_id, path, before, snapshot, acceptance,
                            *, registered_path=None):
    current = _current_source(db, revision_id)
    latest = _latest_snapshot(db, location_id)
    if (current["location_id"] != location_id
            or current["path"] != (registered_path or str(path))
            or latest != snapshot or _accepted_snapshot(db, location_id, latest) != acceptance
            or not _same_snapshot(before, path.stat())):
        raise SourceChangedError("Source changed before the verification checkpoint. Review the file again.")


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
    row = _current_source(db, revision_id)
    path = Path(row["path"]).resolve(strict=True)
    before = path.stat()
    snapshot = _latest_snapshot(db, row["location_id"])
    acceptance = _accepted_snapshot(db, row["location_id"], snapshot)
    changed = _snapshot_changed(before, snapshot, acceptance)
    if acceptance and not changed:
        fingerprint = verify_accepted_content(path, before, acceptance, full=True)
        with _write_scope(db):
            _check_current_snapshot(db, revision_id, row["location_id"], path, before, snapshot, acceptance)
            db.execute("""
                INSERT INTO source_accepted_full_digest(acceptance_id,full_sha256) VALUES (?,?)
                ON CONFLICT(acceptance_id) DO NOTHING
            """, (acceptance["acceptance_id"], fingerprint.full_sha256))
        return fingerprint, bool(acceptance["full_sha256"])

    expected = _observed_full_pin(db, revision_id) or row["full_sha256"]
    if changed and not expected:
        raise SourceSnapshotMismatchError(revision_id)
    try:
        fingerprint = _verify_revision_content(row, path, before, full=True, expected_full=expected)
    except SourceIdentityMismatchError:
        if changed:
            raise SourceSnapshotMismatchError(revision_id) from None
        raise
    with _write_scope(db):
        _check_current_snapshot(db, revision_id, row["location_id"], path, before, snapshot, acceptance)
        record_source_snapshot(db, row["location_id"], before, fingerprint)
    return fingerprint, bool(expected)


def _historical_origins(db, stream_id):
    # Older registrations did not persist container start time. Native plans and
    # acquisition archives retain the exact movie-relative origin used by replay.
    if not db.execute("""
        SELECT 1 FROM sqlite_schema WHERE name='dsa_original_evidence'
    """).fetchone():
        return set()
    return {Fraction(row[0]) for row in db.execute("""
        SELECT DISTINCT CASE name
            WHEN 'archive-manifest.json' THEN
                json_extract(CAST(payload AS TEXT),'$.database_sampling.movie_timeline_origin_seconds')
            ELSE json_extract(CAST(payload AS TEXT),'$.origin_seconds')
        END AS origin FROM dsa_original_evidence
        WHERE name IN ('archive-manifest.json','pass1-v3-plan')
        AND json_extract(CAST(payload AS TEXT),'$.stream_id')=? AND origin IS NOT NULL
    """, (stream_id,))}


def _video_checks(db, row, path, info):
    from aeyes.video.sampler import MediaSamplingError, scheduled_source_timing

    checks = []

    def compare(field, expected, observed):
        checks.append({
            "field": field, "previous": expected, "current": observed,
            "status": ("unavailable" if expected is None else
                       "match" if expected == observed else "incompatible"),
        })

    def exact(value):
        return str(Fraction(value)) if value is not None else None

    streams = db.execute("""
        SELECT * FROM video_stream WHERE source_revision_id=? ORDER BY stream_index
    """, (row["source_revision_id"],)).fetchall()
    compare("Video stream indexes", [s["stream_index"] for s in streams],
            [s.index if s.index_reported else None for s in info.video_streams])
    duration = Fraction(row["duration_num"], row["duration_den"]) if row["duration_num"] else None
    compare("Movie duration (seconds)", exact(duration), exact(info.duration))
    available = {s.index: s for s in info.video_streams if s.index_reported}
    for stream in streams:
        index = stream["stream_index"]
        video = available.get(index)
        if video is None:
            continue
        meta = json.loads(stream["color_metadata_json"])
        fields = (
            ("container stream ID", meta.get("container_stream_id"), video.container_stream_id),
            ("codec", stream["codec_name"], video.codec),
            ("dimensions", [stream["width"], stream["height"]] if stream["width"] is not None
             and stream["height"] is not None else None, [video.width, video.height]),
            ("time base", str(Fraction(stream["time_base_num"], stream["time_base_den"])),
             exact(video.time_base)),
            ("container start (seconds)", exact(meta.get("container_start_time")), exact(info.start_time)),
            ("start PTS", meta.get("start_pts"), video.start_pts),
            ("duration (ticks)", meta.get("duration_ts"), video.duration_ts),
            ("average frame rate", str(Fraction(stream["avg_rate_num"], stream["avg_rate_den"]))
             if stream["avg_rate_num"] else None, exact(video.frame_rate)),
            ("pixel format", meta.get("pixel_format"), video.pixel_format),
            ("color transfer", meta.get("color_transfer"), video.color_transfer),
            ("color primaries", meta.get("color_primaries"), video.color_primaries),
            ("color space", meta.get("color_space"), video.color_space),
        )
        for field, expected, observed in fields:
            compare(f"Video stream {index} {field}", expected, observed)
        origins = _historical_origins(db, stream["stream_id"])
        if origins:
            try:
                _, _, origin = scheduled_source_timing(path, index)
            except (OSError, ValueError, MediaSamplingError) as exc:
                raise ValueError(f"Could not read the video timeline: {exc}") from exc
            compare(f"Video stream {index} movie origin (seconds)", sorted(map(str, origins)),
                    [exact(origin)])
    return checks


def _inspect_source_changes(db, revision_id, candidate):
    row = _current_source(db, revision_id)
    location_id = row["location_id"]
    snapshot = _latest_snapshot(db, location_id)
    acceptance = _accepted_snapshot(db, location_id, snapshot)
    if snapshot is None and acceptance is None:
        raise ValueError("No registered file snapshot is available. Verify the source or register a new revision.")
    prior = acceptance["metadata_json"] if acceptance else snapshot[1]
    path = Path(candidate or row["path"]).expanduser().resolve(strict=True)
    if candidate is None and str(path) != row["path"]:
        raise ValueError("The registered source now resolves to a different path. Verify its relocation first.")
    before = path.stat()
    if not stat.S_ISREG(before.st_mode):
        raise ValueError("Registered source is not a regular file")
    relocating = str(path) != row["path"]
    if not relocating and tuple(json.loads(prior)) == _metadata(before):
        raise ValueError("The source matches its accepted file snapshot")
    try:
        info = probe_media(path)
    except FFprobeError as exc:
        raise ValueError(f"Could not inspect the source. Check the file or register a new revision. {exc}") from exc
    checks = _video_checks(db, row, path, info)
    fingerprint = fingerprint_file(path)
    if not _same_snapshot(before, path.stat()):
        raise SourceChangedError("Source changed during inspection. Review the file again.")
    differences = [
        {"field": field, "previous": str(old), "current": str(new)}
        for field, old, new in zip(
            ("File size (bytes)", "Modified time (ns)", "Device", "File identifier", "Change time (ns)"),
            json.loads(prior), _metadata(before), strict=True,
        ) if old != new
    ]
    if relocating:
        differences.insert(0, {"field": "Location", "previous": row["path"], "current": str(path)})
    previous_sample = acceptance["sampled_sha256"] if acceptance else row["sampled_fingerprint"]
    if previous_sample != fingerprint.sampled_sha256:
        differences.append({"field": "Sampled SHA-256", "previous": previous_sample,
                            "current": fingerprint.sampled_sha256})
    report = {
        "path": str(path), "relocating": relocating, "differences": differences, "video_checks": checks,
        "default_audio_streams": [s.index for s in info.audio_streams if s.default],
        "compatible": bool(checks[0]["previous"]) and
        all(check["status"] != "incompatible" for check in checks),
    }
    report["inspection"] = semantic_sha256("source-change-inspection:v1", [
        revision_id, location_id, snapshot[0] if snapshot else None,
        acceptance["acceptance_id"] if acceptance else None,
        _metadata(before), fingerprint.sampled_sha256, report,
    ])
    return report, row, path, before, snapshot, acceptance, fingerprint


def inspect_source_changes(db, revision_id, *, candidate=None):
    """Review changed file metadata and bounded stream probes without writing."""
    return _inspect_source_changes(db, revision_id, candidate)[0]


def accept_source_changes(db, revision_id, inspection, *, confirmed, candidate=None):
    """Accept the inspected file and select its location in the same transaction."""
    if confirmed is not True:
        raise ValueError("Confirm that the video content and timeline remain unchanged")
    report, row, path, before, snapshot, acceptance, fingerprint = _inspect_source_changes(db, revision_id, candidate)
    if inspection != report["inspection"]:
        raise ValueError("The source changed since inspection. Review the file again.")
    if not report["compatible"]:
        raise ValueError("The video stream or timeline differs. Register a new source revision.")
    acceptance_id = str(uuid.uuid4())
    anchor = acceptance["snapshot_sequence"] if acceptance else snapshot[0]
    with _write_scope(db):
        location_id = row["location_id"]
        _check_current_snapshot(
            db, revision_id, location_id, path, before, snapshot, acceptance, registered_path=row["path"],
        )
        db.execute("""
            CREATE TABLE IF NOT EXISTS source_change_acceptance (
                acceptance_id TEXT PRIMARY KEY,
                snapshot_sequence INTEGER NOT NULL REFERENCES source_location_snapshot(sequence),
                previous_acceptance_id TEXT REFERENCES source_change_acceptance(acceptance_id),
                metadata_json TEXT NOT NULL,
                sampled_sha256 TEXT NOT NULL,
                inspection_json TEXT NOT NULL,
                accepted_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
            )
        """)
        db.execute("""
            CREATE TABLE IF NOT EXISTS source_accepted_full_digest (
                acceptance_id TEXT PRIMARY KEY REFERENCES source_change_acceptance(acceptance_id),
                full_sha256 TEXT NOT NULL
            )
        """)
        for table in ("source_change_acceptance", "source_accepted_full_digest"):
            for event in ("UPDATE", "DELETE"):
                db.execute(f"""
                    CREATE TRIGGER IF NOT EXISTS {table}_{event.lower()} BEFORE {event} ON {table}
                    BEGIN SELECT RAISE(ABORT,'Source acceptance evidence is append-only'); END
                """)
        db.execute("""
            INSERT INTO source_change_acceptance(acceptance_id,snapshot_sequence,previous_acceptance_id,
                                                 metadata_json,sampled_sha256,inspection_json)
            VALUES (?,?,?,?,?,?)
        """, (acceptance_id, anchor, acceptance["acceptance_id"] if acceptance else None,
              json.dumps(_metadata(before)), fingerprint.sampled_sha256, json.dumps(report)))
        if report["relocating"]:
            location_id = _select_location(db, revision_id, path, (location_id, row["path"]))
        target_snapshot = _latest_snapshot(db, location_id)
        target_sequence = target_snapshot[0] if target_snapshot else None
        if target_sequence != anchor:
            _bind_acceptance_location(db, acceptance_id, location_id, target_sequence)
        if not _same_snapshot(before, path.stat()):
            raise SourceChangedError("Source changed before acceptance committed. Review the file again.")
    return {"acceptance_id": acceptance_id, "verification": "user-asserted-compatible"}


def _bind_acceptance_location(db, acceptance_id, location_id, target_sequence):
    # A relocated assertion retains its original evidence anchor. A later
    # cryptographically verified snapshot at the destination supersedes it.
    db.execute("""
        CREATE TABLE IF NOT EXISTS source_relocated_acceptance (
            acceptance_id TEXT PRIMARY KEY REFERENCES source_change_acceptance(acceptance_id),
            location_id TEXT NOT NULL REFERENCES source_media_location(location_id),
            prior_local_sequence INTEGER REFERENCES source_location_snapshot(sequence)
        )
    """)
    for event in ("UPDATE", "DELETE"):
        db.execute(f"""
            CREATE TRIGGER IF NOT EXISTS source_relocated_acceptance_{event.lower()}
            BEFORE {event} ON source_relocated_acceptance
            BEGIN SELECT RAISE(ABORT,'Source acceptance evidence is append-only'); END
        """)
    db.execute("INSERT INTO source_relocated_acceptance VALUES (?,?,?)",
               (acceptance_id, location_id, target_sequence))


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
