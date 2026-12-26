"""Verified, standalone SQLite copies of a per-movie project."""

import os
import re
import sqlite3
import stat
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from pathlib import Path
from shutil import rmtree
from time import monotonic
from uuid import uuid4

from .database import SCHEMA_VERSION, connect_database
from .native_exports import _filename
from .operations import _safe_windows_path_component
from .paths import database_path
from .staging_files import pinned_root

_PROTECTIVE_SUFFIX = ".protective-backups"
_PROTECTIVE_LIMIT = 5
_PROTECTIVE_NAME = re.compile(r"before-[0-9]{8}T[0-9]{12}Z-[a-f0-9]{32}\.aeyes")


def _timestamp():
    return datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")


def suggested_backup_path(database):
    return database.with_name(_filename(database.stem, f"-backup-{_timestamp()}.aeyes"))


def _project_id(db):
    versions = [row[0] for row in db.execute("SELECT version FROM schema_migration")]
    if versions != [SCHEMA_VERSION]:
        raise sqlite3.DatabaseError("Unsupported project schema")
    rows = db.execute("SELECT project_id, format_version FROM project").fetchall()
    if len(rows) != 1 or not rows[0][0] or rows[0][1] != SCHEMA_VERSION:
        raise ValueError("Expected one AEyes project with a supported format")
    return rows[0][0]


@contextmanager
def _staging_directory(parent):
    path = parent / f".aeyes-copy-{uuid4().hex}"
    if os.name == "nt":
        from .windows_staging import pin_directory

        created = False
        try:
            with pin_directory(path, create=True, shared=False):
                created = True
                yield path
        finally:
            if created:
                rmtree(path)
    else:
        path.mkdir(mode=0o700)
        try:
            yield path
        finally:
            rmtree(path)


def _require_vacant(directory, target):
    for suffix in ("", "-wal", "-shm", "-journal"):
        try:
            (directory / (target.name + suffix)).lstat()
        except FileNotFoundError:
            continue
        raise FileExistsError(f"Destination or SQLite sidecar already exists: {target}{suffix}")


def copy_project_database(source, destination, *, expected_project_id=None, protective=False):
    """Copy one committed SQLite snapshot, validate it, and publish without replacement."""
    source = Path(source).expanduser().resolve(strict=True)
    target = Path(destination).expanduser()
    if (not target.is_absolute() or ".." in target.parts or target.suffix.lower() != ".aeyes"
            or not _safe_windows_path_component(target.name)):
        raise ValueError("Enter an absolute destination with a valid .aeyes filename")
    if not protective and any(part.casefold().endswith(_PROTECTIVE_SUFFIX) for part in target.parts):
        raise ValueError("Choose a destination outside automatic protective backup folders")

    with pinned_root(target.parent) as parent:
        _require_vacant(target.parent, target)
        with _staging_directory(target.parent) as staging:
            staged = staging / "project.aeyes"
            with (closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True, timeout=30)) as original,
                  closing(sqlite3.connect(staged, timeout=30)) as copy):
                original.execute("BEGIN")
                project_id = _project_id(original)
                if expected_project_id is not None and expected_project_id != project_id:
                    raise ValueError("The selected database belongs to a different project")

                deadline = monotonic() + 30

                def check_busy(status, _remaining, _total):
                    if status in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED) and monotonic() >= deadline:
                        raise sqlite3.OperationalError("The database stayed busy during backup. Retry shortly.")

                original.backup(copy, pages=256, progress=check_busy, sleep=0.05)
                if copy.execute("PRAGMA journal_mode=DELETE").fetchone()[0] != "delete":
                    raise sqlite3.DatabaseError("Could not create a standalone project copy")
            with closing(connect_database(staged)) as copy:
                if [row[0] for row in copy.execute("PRAGMA integrity_check")] != ["ok"]:
                    raise sqlite3.DatabaseError("The project copy failed SQLite integrity verification")
                if copy.execute("PRAGMA foreign_key_check").fetchone() is not None:
                    raise sqlite3.DatabaseError("The project copy has invalid SQLite foreign keys")
                if _project_id(copy) != project_id:
                    raise ValueError("The project copy failed identity verification")
            # SQLite has closed its journal. Flush data before publishing the standalone file.
            with staged.open("r+b") as payload:
                os.fsync(payload.fileno())
            parent.check()
            _require_vacant(target.parent, target)
            if os.name == "nt":
                os.link(staged, target)
            else:
                os.link(staged.relative_to(target.parent), target.name,
                        src_dir_fd=parent.root.fd, dst_dir_fd=parent.root.fd, follow_symlinks=False)
                os.fsync(parent.root.fd)
    return {"path": str(target), "project_id": project_id}


def protect_project_database(db, project_id):
    """Back up committed state while the caller holds a fresh BEGIN IMMEDIATE reservation."""
    source = database_path(db)
    if source is None or not db.in_transaction:
        raise ValueError("Protective backup requires a reserved project file transaction")
    try:
        with pinned_root(source.parent) as parent:
            store = parent.shared_child(parent.root, source.name + _PROTECTIVE_SUFFIX)
            parent.check()
            previous = []
            for path in store.path.iterdir():
                if not _PROTECTIVE_NAME.fullmatch(path.name):
                    continue
                info = path.lstat()
                if stat.S_ISREG(info.st_mode) and not (
                    getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
                ):
                    previous.append(path.name)
            if len(previous) > _PROTECTIVE_LIMIT:
                raise ValueError(f"Rotation needs attention in {store.path}")
            target = store.path / f"before-{_timestamp()}-{uuid4().hex}.aeyes"
            result = copy_project_database(source, target, expected_project_id=project_id, protective=True)
            # The newly verified copy is retained even if rotation fails.
            for name in sorted(previous)[:max(0, len(previous) - (_PROTECTIVE_LIMIT - 1))]:
                parent.check()
                os.unlink(store.path / name if store.fd is None else name, dir_fd=store.fd)
            if store.fd is not None:
                os.fsync(store.fd)
            return result
    except (OSError, ValueError, sqlite3.Error) as exc:
        raise ValueError(f"Protective backup failed. Permanent deletion was blocked. {exc}") from exc
