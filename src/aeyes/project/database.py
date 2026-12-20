"""SQLite connection and schema initialization for .aeyes projects."""
from __future__ import annotations

import importlib.resources
import sqlite3
from collections.abc import Iterator
from functools import cache, wraps
from pathlib import Path

SCHEMA_VERSION = 1
_GUARDS = "-- Supplemental v1 write guards."


def schema_text() -> str:
    return importlib.resources.files("aeyes.project").joinpath("schema.sql").read_text(
        encoding="utf-8"
    )


def _configure(connection: sqlite3.Connection) -> None:
    # REPLACE performs implicit deletes. SQLite runs their guards only when
    # recursive triggers are enabled on this particular connection.
    for pragma in ("foreign_keys", "recursive_triggers"):
        connection.execute(f"PRAGMA {pragma}=ON")
        if connection.execute(f"PRAGMA {pragma}").fetchone()[0] != 1:
            raise sqlite3.DatabaseError(f"SQLite {pragma} enforcement is required")


def _protect_existing(connection: sqlite3.Connection) -> None:
    """Supply additive guards to original v1 writers without migrating a file."""
    if not connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='schema_migration'"
    ).fetchone():
        return
    versions = [r[0] for r in connection.execute("SELECT version FROM schema_migration")]
    if versions != [SCHEMA_VERSION]:
        raise sqlite3.DatabaseError("unsupported project schema")
    objects = {(r[0], r[1]): r[2] for r in connection.execute(
        "SELECT type,name,sql FROM sqlite_master WHERE sql IS NOT NULL"
    )}
    additions = {("trigger", s.split()[2]) for s in supplemental_guards()}
    for key, sql in reference_schema()[0].items():
        if key in additions and key not in objects:
            continue
        if objects.get(key) != sql:
            raise sqlite3.DatabaseError(f"missing or changed project schema object: {key[1]}")
    _guard_identities(connection)
    for statement in supplemental_guards():
        if ("trigger", statement.split()[2]) not in objects:
            connection.execute(statement.replace("CREATE TRIGGER", "CREATE TEMP TRIGGER", 1))



def supplemental_guards():
    guards = schema_text().partition(_GUARDS)[2].split("\n", 1)[1]
    return tuple(_statements(guards))


def connect_database(path: str | Path, *, timeout: float = 30.0) -> sqlite3.Connection:
    """Open a project database with required SQLite connection safeguards."""
    connection = sqlite3.connect(str(path), timeout=timeout)
    connection.row_factory = sqlite3.Row
    try:
        _configure(connection)
        _protect_existing(connection)
    except BaseException:
        connection.close()
        raise
    return connection


def _statements(script: str) -> Iterator[str]:
    """Yield complete SQL statements without relying on executescript's implicit commit."""
    buffer = ""
    for line in script.splitlines():
        buffer += line + "\n"
        if sqlite3.complete_statement(buffer):
            statement = buffer.strip()
            if statement:
                yield statement
            buffer = ""
    if buffer.strip():
        raise sqlite3.ProgrammingError("Incomplete SQL statement in packaged schema")


def initialize_database(connection: sqlite3.Connection) -> None:
    """Initialize an empty database atomically; never take ownership of caller work."""
    if connection.in_transaction:
        raise sqlite3.ProgrammingError(
            "initialize_database cannot run inside an active caller transaction"
        )

    _configure(connection)

    connection.execute("BEGIN IMMEDIATE")
    try:
        install_schema(connection)
        connection.commit()
    except BaseException:
        connection.rollback()
        raise


def install_schema(connection: sqlite3.Connection) -> None:
    """Install the schema inside the caller's reserved creation transaction."""
    if not connection.in_transaction:
        raise sqlite3.ProgrammingError("schema installation requires a transaction")
    existing = connection.execute(
        """SELECT name FROM sqlite_master
           WHERE type IN ('table','view','trigger')
             AND name NOT LIKE 'sqlite_%'"""
    ).fetchall()
    if existing:
        raise sqlite3.DatabaseError(
            "Refusing to initialize a database that already contains schema objects"
        )

    _schema = schema_text()
    for statement in _statements(_schema):
        if statement.upper().startswith("PRAGMA"):
            continue
        connection.execute(statement)
    _guard_identities(connection)
    connection.execute(
        "INSERT INTO schema_migration(version, description) VALUES (?, ?)",
        (SCHEMA_VERSION, "Initial AEyes project schema"),
    )


def initialize_path(path: str | Path) -> None:
    """Create and initialize a new project database at path."""
    connection = connect_database(path)
    try:
        initialize_database(connection)
    finally:
        connection.close()



def read_snapshot(reader):
    """Keep related queries on a single SQLite snapshot, preserving caller work."""
    @wraps(reader)
    def read(connection, *args, **kwargs):
        if connection.in_transaction:
            return reader(connection, *args, **kwargs)
        connection.execute("BEGIN")
        try:
            return reader(connection, *args, **kwargs)
        finally:
            connection.rollback()
    return read


@cache
def reference_schema():
    """Derive object bodies, columns and text identities from the packaged schema."""
    reference = sqlite3.connect(":memory:")
    try:
        reference.executescript(schema_text())
        definitions = {
            (kind, name): sql for kind, name, sql in reference.execute(
                "SELECT type,name,sql FROM sqlite_master WHERE sql IS NOT NULL AND name NOT LIKE 'sqlite_%'"
            )
        }
        columns = {}
        identities = {}
        for kind, name in definitions:
            if kind == "table":
                info = reference.execute(f"PRAGMA table_info({name})").fetchall()
                columns[name] = {c[1] for c in info}
                identities[name] = tuple(c[1] for c in info if c[5] and c[2] == "TEXT")
        return definitions, columns, identities
    finally:
        reference.close()


def _guard_identities(connection):
    # SQLite permits NULL for TEXT PRIMARY KEY in legacy rowid tables.
    for table, keys in reference_schema()[2].items():
        if not keys:
            continue
        invalid = " OR ".join(
            f"typeof(NEW.{key})<>'text' OR trim(NEW.{key})='' OR instr(NEW.{key},char(0))>0"
            for key in keys
        )
        for event in ("INSERT", "UPDATE"):
            connection.execute(f"""CREATE TEMP TRIGGER guard_{table}_{event} BEFORE {event} ON main.{table}
                WHEN {invalid} BEGIN SELECT RAISE(ABORT,'invalid text identity'); END""")
