"""Editable export destinations and a history of files produced by the dashboard."""

import os
import re
from pathlib import Path
from uuid import uuid4

from .operations import _safe_windows_path_component
from .source import _write_scope


def _filename(stem, suffix):
    safe = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", stem).strip(" .")[:160].rstrip(" .")
    name = (safe or "Scene") + suffix
    if not _safe_windows_path_component(name):
        name = "_" + name
    return name


def export_destinations(source, asset_root, title):
    return {
        "edl": str(Path(asset_root) / _filename(title, "-scene.edl")),
        "preview": str(Path(asset_root) / _filename(title, "-preview.mp4")),
        "exact": str(Path(asset_root) / _filename(title, "-cut-intervals.json")),
    }


def export_target(value, suffix, overwrite):
    path = Path(value).expanduser()
    if (not path.is_absolute() or ".." in path.parts or path.suffix.lower() != suffix
            or not _safe_windows_path_component(path.name)):
        raise ValueError(f"Enter an absolute destination with a valid {suffix} filename")
    if path.is_symlink() or (path.exists() and (not path.is_file() or not overwrite)):
        raise FileExistsError(f"Destination exists. Confirm replacement of the existing file: {path}")
    return path


def imported_edl_path(db, target):
    """Protect every input location even when multiple names share identical evidence."""
    tables = {name for name, in db.execute("SELECT name FROM sqlite_schema WHERE type='table'")}
    if "movie_import" not in tables:
        return False
    query = "SELECT path FROM movie_import"
    if "movie_import_location" in tables:
        query += " UNION SELECT path FROM movie_import_location"
    resolved = target.resolve()
    return any(Path(path).resolve() == resolved for path, in db.execute(query))


def publish_export(staged, target, *, overwrite):
    if overwrite:
        if target.is_symlink() or (target.exists() and not target.is_file()):
            raise ValueError("Export destination is not a regular file")
        os.replace(staged, target)
    else:
        os.link(staged, target)


def record_export(db, result_id, kind, destination, asset_root):
    with _write_scope(db):
        db.execute("""
            CREATE TABLE IF NOT EXISTS dashboard_export(
                export_id TEXT PRIMARY KEY, result_id TEXT NOT NULL REFERENCES pass2_editorial_result(result_id),
                kind TEXT NOT NULL, path TEXT NOT NULL, asset_relative INTEGER NOT NULL,
                created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
            )
        """)
        root = Path(asset_root)
        relative = destination.is_relative_to(root)
        path = destination.relative_to(root) if relative else destination
        db.execute("INSERT INTO dashboard_export(export_id,result_id,kind,path,asset_relative) VALUES (?,?,?,?,?)",
                   (str(uuid4()), result_id, kind, str(path), int(relative)))
