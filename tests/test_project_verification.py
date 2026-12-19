from __future__ import annotations

import sqlite3

from aeyes.project import initialize_database
from aeyes.project.verification import verify_database


def test_clean_empty_project_database_verifies_without_writes():
    connection = sqlite3.connect(":memory:")
    initialize_database(connection)
    before = connection.total_changes
    report = verify_database(connection)
    assert report.ok
    assert connection.total_changes == before
    assert report.to_dict()["profile"] == "standard"
    connection.close()


def test_verifier_reports_missing_migration_without_mutating_database():
    connection = sqlite3.connect(":memory:")
    initialize_database(connection)
    connection.execute("DELETE FROM schema_migration")
    connection.commit()
    before = connection.total_changes
    report = verify_database(connection)
    assert not report.ok
    assert any(item.code == "SCHEMA_VERSION_UNSUPPORTED" for item in report.findings)
    assert connection.total_changes == before
    connection.close()


def test_verifier_rejects_unknown_profile():
    connection = sqlite3.connect(":memory:")
    initialize_database(connection)
    try:
        verify_database(connection, profile="repair")
    except ValueError as exc:
        assert "profile" in str(exc)
    else:
        raise AssertionError("unknown profile was accepted")
    connection.close()
