"""Deterministic paths associated with a .aeyes project file."""
from __future__ import annotations

from pathlib import Path


def asset_root_for_project(database_path: str | Path) -> Path:
    """Return the default sibling asset directory for a project database."""
    database = Path(database_path).expanduser().resolve()
    return database.with_name(f"{database.stem}.assets")


def ensure_project_asset_root(database_path: str | Path) -> Path:
    """Provision the default sibling during creation or explicit maintenance."""
    from .staging_files import pinned_root

    root = asset_root_for_project(database_path)
    root.mkdir(exist_ok=True)
    with pinned_root(root):
        pass
    return root


def database_path(db):
    filename = db.execute("PRAGMA database_list").fetchone()[2]
    return Path(filename).resolve() if filename else None


def managed_asset_root(db):
    """Resolve a relinked root against the current database location."""
    database = database_path(db)
    if database is None:
        return None
    exists = db.execute("SELECT 1 FROM sqlite_schema WHERE name='project_asset_root'").fetchone()
    if exists:
        root = db.execute("SELECT path FROM project_asset_root WHERE singleton=1").fetchone()
        if root:
            return database.parent / root[0]
    return asset_root_for_project(database)


def relink_asset_root(db, directory):
    from .source import _write_scope
    from .staging_files import pinned_root

    database = database_path(db)
    if database is None:
        raise ValueError("A project file is required to relink assets")
    path = Path(directory).expanduser().absolute()
    with pinned_root(path), _write_scope(db):
        db.execute("""
            CREATE TABLE IF NOT EXISTS project_asset_root(
                singleton INTEGER PRIMARY KEY CHECK(singleton=1), path TEXT NOT NULL
            )
        """)
        locator = path.relative_to(database.parent) if path.is_relative_to(database.parent) else path
        db.execute("""
            INSERT INTO project_asset_root VALUES (1,?)
            ON CONFLICT(singleton) DO UPDATE SET path=excluded.path
        """, (str(locator),))
    return path
