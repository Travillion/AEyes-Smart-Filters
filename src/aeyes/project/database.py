"""SQLite connection and schema initialization for .aeyes projects."""
from __future__ import annotations

import importlib.resources
import sqlite3
from collections.abc import Iterator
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
    version = connection.execute("SELECT version FROM schema_migration").fetchone()
    if not version or version[0] != SCHEMA_VERSION:
        raise sqlite3.DatabaseError("unsupported project schema")
    names = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='trigger'")}
    guards = schema_text().partition(_GUARDS)[2].split("\n", 1)[1]
    for statement in _statements(guards):
        if statement.split()[2] not in names:
            connection.execute(statement.replace("CREATE TRIGGER", "CREATE TEMP TRIGGER", 1))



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

    schema = schema_text()
    for statement in _statements(schema):
        if statement.upper().startswith("PRAGMA"):
            continue
        connection.execute(statement)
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

