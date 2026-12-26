import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from threading import Event

import pytest

from aeyes.main import main
from aeyes.project import backup
from aeyes.project.database import connect_database, initialize_path
from aeyes.project.source import _write_scope


@pytest.fixture
def project(tmp_path):
    source = tmp_path / "Movie #1.aeyes"
    initialize_path(source)
    with closing(connect_database(source)) as db, db:
        db.execute("INSERT INTO project(project_id, format_version, name) VALUES ('test-project', 1, 'Movie')")
        db.execute("CREATE TABLE fixture_checkpoint (value INTEGER)")
        db.execute("INSERT INTO fixture_checkpoint VALUES (1)")
    return source


def test_backup_reads_one_committed_snapshot_during_wal_activity(project, tmp_path, monkeypatch):
    copied = tmp_path / "Copy.aeyes"
    pinned = Event()
    committed = Event()
    project_id = backup._project_id

    def wait_for_writer(db):
        identity = project_id(db)
        if not pinned.is_set():
            pinned.set()
            assert committed.wait(10)
        return identity

    monkeypatch.setattr(backup, "_project_id", wait_for_writer)
    with closing(connect_database(project)) as db, ThreadPoolExecutor(max_workers=1) as pool:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("INSERT INTO fixture_checkpoint VALUES (2)")
        future = pool.submit(backup.copy_project_database, project, copied)
        try:
            assert pinned.wait(10)
            db.commit()
            db.execute("INSERT INTO fixture_checkpoint VALUES (3)")
        finally:
            committed.set()
        assert future.result(timeout=10)["project_id"] == "test-project"
        assert [r[0] for r in db.execute("SELECT value FROM fixture_checkpoint")] == [1, 2, 3]
        db.rollback()
    with closing(connect_database(copied)) as copy:
        assert copy.execute("PRAGMA journal_mode").fetchone()[0] == "delete"
        assert [r[0] for r in copy.execute("SELECT value FROM fixture_checkpoint")] == [1]


@pytest.mark.parametrize("existing", ["", "-wal", "-shm", "-journal"])
def test_collision_preserves_existing_file(project, tmp_path, existing):
    destination = tmp_path / "copy.aeyes"
    occupied = tmp_path / ("copy.aeyes" + existing)
    occupied.write_bytes(b"keep these bytes")
    with pytest.raises(FileExistsError, match="already exists"):
        backup.copy_project_database(project, destination)
    assert occupied.read_bytes() == b"keep these bytes"
    assert destination.exists() == (not existing)


def test_interrupted_publication_cleans_staging(project, tmp_path, monkeypatch):
    def interrupted(*args, **kwargs):
        raise KeyboardInterrupt

    monkeypatch.setattr(backup.os, "link", interrupted)
    destination = tmp_path / "interrupted.aeyes"
    original = project.read_bytes()
    with pytest.raises(KeyboardInterrupt):
        backup.copy_project_database(project, destination)
    assert not destination.exists()
    assert not list(tmp_path.glob(".aeyes-copy-*"))
    assert project.read_bytes() == original


def test_invalid_project_cannot_be_restored(project, tmp_path, capsys):
    destination = tmp_path / "restored.aeyes"
    args = ["project", "restore", str(project), str(destination), "--project-id"]

    assert main([*args, "wrong-project"]) == 2
    assert "different project" in capsys.readouterr().err
    assert not destination.exists()
    future_schema = tmp_path / "future.aeyes"
    backup.copy_project_database(project, future_schema)
    with closing(sqlite3.connect(future_schema)) as db, db:
        db.execute("INSERT INTO schema_migration(version,description) VALUES (2,'future')")
    assert main(["project", "restore", str(future_schema), str(destination), "--project-id", "test-project"]) == 2
    assert "Unsupported project schema" in capsys.readouterr().err
    assert not destination.exists()
    with closing(sqlite3.connect(project)) as db, db:
        db.execute("CREATE TABLE fixture_link (project TEXT REFERENCES project(project_id))")
        db.execute("INSERT INTO fixture_link VALUES ('dangling')")
    assert main([*args, "test-project"]) == 2
    assert "invalid SQLite foreign keys" in capsys.readouterr().err
    assert not destination.exists()
    broken = tmp_path / "broken.aeyes"
    broken.write_bytes(b"not SQLite")
    with pytest.raises(sqlite3.DatabaseError, match="not a database"):
        backup.copy_project_database(broken, destination)
    assert not destination.exists()


def test_protection_rotates_managed_copies_and_preserves_manual_backup(project, tmp_path):
    manual = tmp_path / "manual.aeyes"
    backup.copy_project_database(project, manual)
    original = manual.read_bytes()
    saved = []
    with closing(connect_database(project)) as db:
        for checkpoint in range(2, 9):
            with _write_scope(db):
                result = backup.protect_project_database(db, "test-project")
                saved.append(Path(result["path"]))
                db.execute("INSERT INTO fixture_checkpoint VALUES (?)", (checkpoint,))
            if checkpoint == 2:
                unknown = saved[0].parent / "keep-me.aeyes"
                unknown.write_bytes(b"keep me")
        for path in saved[:-5]:
            assert not path.exists()
        for path in saved[-5:]:
            assert path.exists()
        assert unknown.read_bytes() == b"keep me"
        assert manual.read_bytes() == original
        with closing(connect_database(saved[-1])) as copy:
            assert copy.execute("SELECT max(value) FROM fixture_checkpoint").fetchone()[0] == 7
        with pytest.raises(ValueError, match="outside automatic protective backup folders"):
            backup.copy_project_database(project, unknown.parent / "manual.aeyes")
