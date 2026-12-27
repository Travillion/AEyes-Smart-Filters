"""Append-only original file evidence for the explicitly enabled DSA writer."""

from hashlib import sha256

from .database import _statements

_SCHEMA = """
CREATE TABLE IF NOT EXISTS dsa_original_evidence (
    sequence INTEGER PRIMARY KEY,
    owner_id TEXT NOT NULL,
    kind TEXT NOT NULL CHECK(kind IN ('archive','scene','run','attempt','uncommitted','review')),
    name TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    payload BLOB NOT NULL CHECK(typeof(payload)='blob'),
    UNIQUE(owner_id, kind, name)
);
CREATE TRIGGER IF NOT EXISTS dsa_original_evidence_update BEFORE UPDATE ON dsa_original_evidence
BEGIN SELECT RAISE(ABORT,'DSA original evidence is immutable'); END;
CREATE TRIGGER IF NOT EXISTS dsa_original_evidence_delete BEFORE DELETE ON dsa_original_evidence
BEGIN SELECT RAISE(ABORT,'DSA original evidence is append-only'); END;
"""


def install_dsa_evidence(db):
    for statement in _statements(_SCHEMA):
        db.execute(statement)


def preserve(db, owner, kind, name, raw):
    digest = sha256(raw).hexdigest()
    db.execute(
        """
        INSERT INTO dsa_original_evidence(owner_id,kind,name,sha256,payload)
        VALUES (?,?,?,?,?) ON CONFLICT(owner_id,kind,name) DO NOTHING
        """,
        (owner, kind, name, digest, raw),
    )
    verify_original(db, owner, kind, name, raw)
    return digest


def verify_original(db, owner, kind, name, raw):
    row = db.execute(
        "SELECT sha256,payload FROM dsa_original_evidence WHERE owner_id=? AND kind=? AND name=?",
        (owner, kind, name),
    ).fetchone()
    if row is None or tuple(row) != (sha256(raw).hexdigest(), raw):
        raise ValueError(f"DSA original {kind} evidence differs: {name}")


def latest_original(db, owner, kind):
    row = db.execute(
        """
        SELECT sha256,payload FROM dsa_original_evidence
        WHERE owner_id=? AND kind=? ORDER BY sequence DESC LIMIT 1
        """,
        (owner, kind),
    ).fetchone()
    return _original_payload(row, kind)


def original(db, owner, kind, name):
    row = db.execute(
        "SELECT sha256,payload FROM dsa_original_evidence WHERE owner_id=? AND kind=? AND name=?",
        (owner, kind, name),
    ).fetchone()
    return _original_payload(row, kind)


def _original_payload(row, kind):
    if row is None:
        return None
    digest, raw = row
    if sha256(raw).hexdigest() != digest:
        raise ValueError(f"DSA stored {kind} evidence hash differs")
    return raw
