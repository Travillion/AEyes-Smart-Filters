"""Editable export destinations and a history of files produced by the dashboard."""

import os
import re
import stat
from pathlib import Path
from uuid import uuid4

from .asset_files import file_identity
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
    existing = export_file_snapshot(path)
    if existing is not None and not overwrite:
        raise FileExistsError(f"Destination exists. Confirm replacement of the existing file: {path}")
    return path


def export_file_snapshot(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if (not stat.S_ISREG(info.st_mode)
            or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise ValueError(f"Export destination is not a regular file: {path}")
    return file_identity(info)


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
        export_file_snapshot(target)
        os.replace(staged, target)
    else:
        os.link(staged, target)


def record_export(db, result_id, kind, destination, asset_root, *, digest=None):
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
        export_id = str(uuid4())
        db.execute("INSERT INTO dashboard_export(export_id,result_id,kind,path,asset_relative) VALUES (?,?,?,?,?)",
                   (export_id, result_id, kind, str(path), int(relative)))
        if digest is not None:
            db.execute("""CREATE TABLE IF NOT EXISTS dashboard_export_digest(
                export_id TEXT PRIMARY KEY NOT NULL REFERENCES dashboard_export(export_id) ON DELETE CASCADE,
                sha256 TEXT NOT NULL
            )""")
            db.execute("INSERT INTO dashboard_export_digest VALUES (?,?)", (export_id, digest))
