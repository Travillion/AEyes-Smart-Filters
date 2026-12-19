"""SQLite connection and schema initialization for .aeyes projects."""
from __future__ import annotations

import importlib.resources
import sqlite3
from collections.abc import Iterator
from pathlib import Path

SCHEMA_VERSION = 1
_BUSY_TIMEOUT_MS = 30_000


def connect_database(path: str | Path, *, timeout: float = 30.0) -> sqlite3.Connection:
    """Open a project database with required SQLite connection safeguards."""
    connection = sqlite3.connect(str(path), timeout=timeout)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    connection.execute(f"PRAGMA busy_timeout = {_BUSY_TIMEOUT_MS}")
    if connection.execute("PRAGMA foreign_keys").fetchone()[0] != 1:
        connection.close()
        raise sqlite3.DatabaseError("SQLite foreign-key enforcement could not be enabled")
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

    connection.execute("PRAGMA foreign_keys = ON")
    if connection.execute("PRAGMA foreign_keys").fetchone()[0] != 1:
        raise sqlite3.DatabaseError("SQLite foreign-key enforcement is required")

    existing = connection.execute(
        """SELECT name FROM sqlite_master
           WHERE type IN ('table','view','trigger')
             AND name NOT LIKE 'sqlite_%'"""
    ).fetchall()
    if existing:
        raise sqlite3.DatabaseError(
            "Refusing to initialize a database that already contains schema objects"
        )

    schema = importlib.resources.files("aeyes.project").joinpath("schema.sql").read_text(
        encoding="utf-8"
    )
    connection.execute("BEGIN IMMEDIATE")
    try:
        for statement in _statements(schema):
            if statement.upper().startswith("PRAGMA"):
                continue
            connection.execute(statement)
        connection.execute(
            "INSERT INTO schema_migration(version, description) VALUES (?, ?)",
            (SCHEMA_VERSION, "Initial AEyes project schema"),
        )
        connection.commit()
    except BaseException:
        connection.rollback()
        raise


def initialize_path(path: str | Path) -> None:
    """Create and initialize a new project database at path."""
    connection = connect_database(path)
    try:
        initialize_database(connection)
    finally:
        connection.close()
