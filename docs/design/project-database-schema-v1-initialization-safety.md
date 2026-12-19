# AEyes Project Database v1 — Initialization Safety Review

**Branch:** `feature/project-database-foundation`  
**Status:** isolated prototype validated; repository source integration remains pending.

## Initialization safeguards

The database initializer has been hardened:

- It refuses to run inside a caller-owned transaction. This avoids the implicit pre-commit behavior of Python's `sqlite3.Connection.executescript()` from committing unrelated caller work.
- It enables and verifies SQLite foreign-key enforcement even when given a connection not created by the project's connection helper.
- It requires a genuinely empty SQLite schema, checking user tables, views, and triggers.
- Schema creation and migration-row insertion remain inside one explicit `BEGIN IMMEDIATE` / `COMMIT` script, with rollback on failure.

## Filesystem smoke test

A focused test creates a database file whose path contains spaces, initializes it, closes it, reopens it, and verifies:
- foreign keys are enabled;
- schema version 1 is recorded;
- `PRAGMA integrity_check` returns `ok`;
- `PRAGMA foreign_key_check` returns no violations.

## Test result

The isolated prototype suite now passes **33 tests**. The test runtime is Python 3.13.5 with SQLite 3.46.1; the final repository validation still needs to run under the project's supported Python 3.12 baseline and the user's Windows environment.

No repository runtime code has been modified.
