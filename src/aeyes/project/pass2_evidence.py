"""Opt-in decode observations and lossless retention for ambiguous PTS."""
from __future__ import annotations

import importlib.resources
import json
import sqlite3
from collections import Counter
from contextlib import closing
from fractions import Fraction
from functools import cache
from itertools import pairwise
from pathlib import Path

from .database import _statements, schema_text
from .editorial import _rows
from .fingerprint import SourceChangedError, fingerprint_file
from .hashing import canonical_json_bytes, semantic_sha256
from .source import _same_snapshot, _write_scope

_TABLES = (
    "pass2_decode_evidence",
    "pass2_ambiguous_pts",
    "pass2_ambiguous_evidence",
    "pass2_editorial_result",
)


@cache
def _extension_statements():
    sql = importlib.resources.files("aeyes.project").joinpath("pass2_editorial.sql")
    statements = list(_statements(sql.read_text(encoding="utf-8")))
    for table in _TABLES:
        for event in ("UPDATE", "DELETE"):
            statements.append(f"""
                CREATE TRIGGER {table}_{event.lower()} BEFORE {event} ON {table}
                BEGIN SELECT RAISE(ABORT,'Pass 2 editorial evidence is append-only'); END
            """)
    for table in ("canonical_frame", "frame_acquisition", "frame_set_member",
                  "invocation_frame", "run_frame_coverage", "handoff_frame"):
        ambiguous = "SELECT 1 FROM pass2_ambiguous_pts a"
        if table == "canonical_frame":
            ambiguous += " WHERE a.stream_id=NEW.stream_id AND a.pts=NEW.pts"
        else:
            ambiguous += " JOIN canonical_frame f USING(stream_id,pts) WHERE f.frame_id=NEW.frame_id"
        for event in ("INSERT", "UPDATE"):
            statements.append(f"""
                CREATE TRIGGER pass2_ambiguous_{table}_{event.lower()} BEFORE {event} ON {table}
                WHEN EXISTS ({ambiguous})
                BEGIN SELECT RAISE(ABORT,'ambiguous decoded PTS cannot be projected'); END
            """)
    return tuple(statements)


@cache
def _extension_catalog():
    with closing(sqlite3.connect(":memory:")) as db:
        db.executescript(schema_text())
        base = {name for (name,) in db.execute("SELECT name FROM sqlite_master")}
        for statement in _extension_statements():
            db.execute(statement)
        return {
            name: sql for name, sql in db.execute("SELECT name,sql FROM sqlite_master")
            if name not in base and sql is not None
        }


def check_pass2_editorial_schema(db: sqlite3.Connection) -> bool:
    """Return False when absent. Refuse a partial or modified extension."""
    expected = _extension_catalog()
    actual = dict(db.execute(
        f"SELECT name,sql FROM sqlite_master WHERE name IN ({','.join('?' for _ in expected)})",
        tuple(expected),
    ))
    if actual and actual != expected:
        raise sqlite3.DatabaseError("incomplete or changed Pass 2 editorial schema")
    return bool(actual)


def install_pass2_editorial_schema(db: sqlite3.Connection) -> None:
    """Install the optional schema explicitly on an initialized project connection."""
    _require_write_guards(db)
    if [row[0] for row in db.execute("SELECT version FROM schema_migration")] != [1]:
        raise ValueError("Pass 2 editorial schema requires an initialized v1 database")
    with _write_scope(db):
        if not check_pass2_editorial_schema(db):
            for statement in _extension_statements():
                db.execute(statement)


def _require_write_guards(db):
    for pragma in ("foreign_keys", "recursive_triggers"):
        if db.execute(f"PRAGMA {pragma}").fetchone()[0] != 1:
            raise sqlite3.DatabaseError("Pass 2 writes require the supported project connection")


def _require_extension(db):
    if not check_pass2_editorial_schema(db):
        raise ValueError("Pass 2 editorial schema has not been explicitly installed")


def _stream(db, stream_id):
    stream, = _rows(db, """
        SELECT s.*, r.project_id, r.file_size, r.sampled_fingerprint, r.fingerprint_algorithm,
               r.full_sha256, r.verification_status
        FROM video_stream s JOIN source_media_revision r USING(source_revision_id)
        WHERE stream_id=?
    """, stream_id)
    return stream


def _tick(value):
    if type(value) is not int or not -(2**63) <= value < 2**63:
        raise ValueError("expected an exact integer stream tick")
    return value


def _decode_pts(evidence):
    pts = evidence["pts"]
    if not pts or any(a > b for a, b in pairwise(pts)):
        raise ValueError("decoded PTS must be nonempty and in presentation order")
    for tick in pts:
        _tick(tick)
    return pts


def _end_of_stream(evidence):
    last_pts = evidence["pts"][-1]
    start, span, duration = (evidence[key] for key in
                             ("stream_start", "stream_duration", "last_frame_duration"))
    if (all(type(value) is int for value in (start, span, duration))
            and span > 0 and duration > 0 and start + span == last_pts + duration):
        return _tick(start + span)
    return None


def _store_decode(db, stream_id, evidence):
    pts = _decode_pts(evidence)
    stored = canonical_json_bytes(evidence).decode()
    decode_id = semantic_sha256("pass2-sequential-decode:v1", [stream_id, evidence])
    with _write_scope(db):
        db.execute("""
            INSERT INTO pass2_decode_evidence VALUES (?,?,?)
            ON CONFLICT(decode_id) DO NOTHING
        """, (decode_id, stream_id, stored))
        db.executemany("""
            INSERT INTO pass2_ambiguous_pts VALUES (?,?,?)
            ON CONFLICT(stream_id,pts) DO NOTHING
        """, ((stream_id, value, decode_id) for value, count in Counter(pts).items() if count > 1))
    return decode_id


def observe_pass2_decode(db: sqlite3.Connection, stream_id: str, path: str | Path) -> str:
    """Read one verified source stream to EOF in software and store ordered PTS."""
    _require_extension(db)
    _require_write_guards(db)
    stream = _stream(db, stream_id)
    if stream["verification_status"] != "verified":
        raise ValueError("Pass 2 observation requires a verified source revision")
    path = Path(path).resolve(strict=True)
    before = path.stat()
    fingerprint = fingerprint_file(path, include_full_sha256=bool(stream["full_sha256"]))
    if (fingerprint.file_size, fingerprint.algorithm, fingerprint.sampled_sha256,
            fingerprint.full_sha256) != (stream["file_size"], stream["fingerprint_algorithm"],
                                        stream["sampled_fingerprint"], stream["full_sha256"]):
        raise ValueError("Pass 2 decode source differs from the recorded revision")
    base = Fraction(stream["time_base_num"], stream["time_base_den"])
    evidence = _software_decode_timing(path, stream["stream_index"], base)
    if not _same_snapshot(before, path.stat()):
        raise SourceChangedError("source changed during the Pass 2 observation")
    return _store_decode(db, stream_id, {
        **evidence,
        "source_sampled_sha256": fingerprint.sampled_sha256,
        "source_full_sha256": fingerprint.full_sha256,
    })


def _software_decode_timing(path, stream_index, base, *, frame_limit=None):
    """Read ordered PTS and EOF evidence, with an optional short-fixture ceiling."""
    import av

    pts = []
    frame_duration = None
    with av.open(str(path)) as container:
        video = next((s for s in container.streams.video if s.index == stream_index), None)
        if video is None or video.time_base != base:
            raise ValueError("Pass 2 decode stream or time base differs from the recorded stream")
        video.codec_context.options = {**video.codec_context.options, "err_detect": "explode"}
        start, duration = video.start_time, video.duration
        codec = video.codec_context.name
        for frame in container.decode(video):
            if frame_limit is not None and len(pts) >= frame_limit:
                raise ValueError("Software occurrence reference exceeded its fixture frame limit")
            if frame.is_corrupt or frame.time_base != base:
                raise ValueError("corrupt frame or conflicting decoded time base")
            pts.append(_tick(frame.pts))
            frame_duration = frame.duration
    evidence = {
        "decoder": "pyav-software",
        "pyav_version": av.__version__,
        "libraries": av.library_versions,
        "codec": codec,
        "time_base": [base.numerator, base.denominator],
        "stream_start": start,
        "stream_duration": duration,
        "last_frame_duration": frame_duration,
        "pts": pts,
    }
    _decode_pts(evidence)
    return evidence


def _read_decode(db, decode_id):
    decode, = _rows(db, "SELECT * FROM pass2_decode_evidence WHERE decode_id=?", decode_id)
    evidence = json.loads(decode["evidence_json"])
    stream_id = decode["stream_id"]
    if semantic_sha256("pass2-sequential-decode:v1", [stream_id, evidence]) != decode_id:
        raise ValueError("Pass 2 decode evidence hash changed")
    return stream_id, evidence


def retain_ambiguous_pass2_evidence(
    db: sqlite3.Connection, evidence_id: str, decode_id: str, pts: int, *,
    occurrence: int | None = None, acquisition: bytes | None = None,
    submission: bytes | None = None, model: bytes | None = None,
) -> None:
    """Keep original bytes with a decode-local ordinal, or unknown attribution."""
    _require_extension(db)
    _require_write_guards(db)
    if not evidence_id or any(
        value is not None and not isinstance(value, bytes)
        for value in (acquisition, submission, model)
    ):
        raise ValueError("ambiguous evidence requires an ID and original bytes")
    with _write_scope(db):
        stream_id, evidence = _read_decode(db, decode_id)
        decoded = _decode_pts(evidence)
        if decoded.count(_tick(pts)) < 2:
            raise ValueError("the selected observation does not show repeated PTS")
        if occurrence is not None and (
            type(occurrence) is not int or not 0 <= occurrence < len(decoded)
            or decoded[occurrence] != pts
        ):
            raise ValueError("occurrence does not match the observed PTS")
        db.execute("INSERT INTO pass2_ambiguous_evidence VALUES (?,?,?,?,?,?,?,?)", (
            evidence_id, stream_id, pts, decode_id, occurrence, acquisition, submission, model,
        ))


def decode_evidence_issues(db):
    """Verify observations, the ambiguity index and decode-local evidence links."""
    repeats_by_decode = {}
    expected = set()
    for (decode_id,) in db.execute("SELECT decode_id FROM pass2_decode_evidence"):
        try:
            stream_id, evidence = _read_decode(db, decode_id)
            stream = _stream(db, stream_id)
            pts = _decode_pts(evidence)
            base = Fraction(stream["time_base_num"], stream["time_base_den"])
            if (evidence["time_base"] != [base.numerator, base.denominator]
                    or evidence["source_sampled_sha256"] != stream["sampled_fingerprint"]
                    or evidence["source_full_sha256"] != stream["full_sha256"]):
                raise ValueError("Pass 2 decode source or time base changed")
        except (ValueError, TypeError, KeyError, ZeroDivisionError) as exc:
            yield decode_id, str(exc)
            continue
        duplicates = {a for a, b in pairwise(pts) if a == b}
        repeats_by_decode[decode_id] = (stream_id, duplicates)
        expected.update((stream_id, pts) for pts in duplicates)
    actual = set()
    for stream_id, pts, decode_id in db.execute("SELECT * FROM pass2_ambiguous_pts"):
        actual.add((stream_id, pts))
        owner, duplicates = repeats_by_decode.get(decode_id, (None, set()))
        if stream_id != owner or pts not in duplicates:
            yield decode_id, f"ambiguous PTS {pts} lacks supporting decode evidence"
    for stream_id, pts in sorted(expected - actual):
        yield stream_id, f"missing ambiguity index entry for PTS {pts}"
    for identity, stream_id, pts, decode_id, occurrence, valid_bytes in db.execute("""
        SELECT evidence_id, stream_id, pts, decode_id, occurrence,
               typeof(acquisition) IN ('blob','null') AND typeof(submission) IN ('blob','null')
                      AND typeof(model) IN ('blob','null')
        FROM pass2_ambiguous_evidence ORDER BY decode_id, evidence_id
    """):
        owner, duplicates = repeats_by_decode.get(decode_id, (None, set()))
        if stream_id != owner or pts not in duplicates or not valid_bytes:
            yield identity, "invalid ambiguous acquisition, submission or model evidence"
        elif occurrence is not None and db.execute("""
            SELECT json_extract(evidence_json, '$.pts[' || ? || ']')
            FROM pass2_decode_evidence WHERE decode_id=?
        """, (occurrence, decode_id)).fetchone()[0] != pts:
            yield identity, "occurrence does not identify the observed PTS"
