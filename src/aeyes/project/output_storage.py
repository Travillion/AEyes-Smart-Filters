"""Explicit cleanup of reproducible exports in a project's own assets folder."""

import json
from hashlib import sha256
from pathlib import Path

from .asset_files import delete_asset_file
from .database import read_snapshot
from .native_exports import export_file_snapshot
from .native_worker import native_operation_lock
from .operations import OperationConflictError, _safe_windows_path_component
from .pass2_editorial import export_pass2_editorial_result
from .pass2_outputs import reconstruct_pass2_edl
from .paths import managed_asset_root
from .snapshots import _has_table
from .source import _write_scope
from .staging_files import pinned_root

_SUFFIX = {"preview": ".mp4", "edl": ".edl", "exact": ".json", "movie": ".edl"}


def _protected_paths(db, root):
    paths = {root / path for path, in db.execute("SELECT relative_path FROM artifact")}
    for path, in db.execute("SELECT path FROM source_media_location"):
        source = Path(path)
        paths.update((source, source.with_suffix(".edl")))
    for table in ("movie_import", "movie_import_location"):
        if _has_table(db, table):
            paths.update(Path(path) for path, in db.execute(f"SELECT path FROM {table}"))
    return paths


def _export_files(db, root):
    protected = _protected_paths(db, root)
    exports = {}
    if _has_table(db, "dashboard_export"):
        pins = _has_table(db, "dashboard_export_digest")
        digest = "d.sha256" if pins else "NULL"
        join = "LEFT JOIN dashboard_export_digest d USING(export_id)" if pins else ""
        for identity, kind, path, relative, saved_digest in db.execute(f"""
            SELECT result_id,kind,path,asset_relative,{digest}
            FROM dashboard_export {join} ORDER BY dashboard_export.rowid DESC
        """):
            path = root / path if relative else Path(path)
            exports.setdefault(path, (kind, identity, saved_digest))
    if _has_table(db, "movie_product"):
        for path, relative, digest in db.execute("SELECT path,relative,digest FROM movie_product ORDER BY rowid DESC"):
            path = root / path if relative else Path(path)
            exports.setdefault(path, ("movie", None, digest))
    for path, (kind, identity, digest) in sorted(exports.items()):
        if (kind not in _SUFFIX or path in protected or path == root or not path.is_relative_to(root)
                or path.suffix.lower() != _SUFFIX[kind] or ".." in path.parts
                or not _safe_windows_path_component(path.name)):
            continue
        try:
            with pinned_root(path.parent) as tree:
                snapshot = export_file_snapshot(path)
                tree.check()
        except (ValueError, OSError):
            continue
        if snapshot is not None:
            yield path, kind, identity, digest, snapshot


def _group_files(db, group, root):
    if group not in ("previews", "exports"):
        raise ValueError("Choose preview videos or generated exports")
    return [record for record in _export_files(db, root) if (record[1] == "preview") == (group == "previews")]


def _review_key(root, files):
    value = [str(root), [[str(path), kind, identity, digest, snapshot]
                         for path, kind, identity, digest, snapshot in files]]
    return sha256(json.dumps(value).encode()).hexdigest()


@read_snapshot
def review_output_cleanup(db, group):
    root = managed_asset_root(db)
    files = _group_files(db, group, root)
    return {
        "review_key": _review_key(root, files),
        "files": [{"path": str(path), "bytes": snapshot[2], "older_preview": kind == "preview" and digest is None}
                  for path, kind, _, digest, snapshot in files],
    }


def output_sizes(db, root):
    preview = other = preview_count = other_count = 0
    seen = set()
    for _, kind, _, _, snapshot in _export_files(db, root):
        if snapshot[:2] in seen:
            continue
        seen.add(snapshot[:2])
        if kind == "preview":
            preview += snapshot[2]
            preview_count += 1
        else:
            other += snapshot[2]
            other_count += 1
    return {"preview_bytes": preview, "preview_files": preview_count,
            "export_bytes": other, "export_files": other_count}


def delete_project_outputs(db, group, review_key, *, confirmed, include_older=False):
    if confirmed is not True or type(include_older) is not bool:
        raise ValueError("Review and confirm the export files to delete")
    with native_operation_lock(db, "project-output-files"), _write_scope(db):
        root = managed_asset_root(db)
        files = _group_files(db, group, root)
        if review_key != _review_key(root, files):
            raise OperationConflictError("The files changed. Review the cleanup list again.")
        deleted_files = deleted_bytes = skipped = 0
        for path, kind, identity, digest, snapshot in files:
            if kind == "preview" and digest is None and not include_older:
                skipped += 1
                continue
            try:
                if digest is None and kind != "preview":
                    if kind == "edl":
                        payload = reconstruct_pass2_edl(db, identity).encode()
                    elif kind == "exact":
                        payload = export_pass2_editorial_result(db, identity)
                    else:
                        raise ValueError("Movie EDL has no output digest")
                    digest = sha256(payload).hexdigest()
                with pinned_root(path.parent) as tree:
                    size = delete_asset_file(tree, tree.root, path.name, digest=digest, expected=snapshot)
            except (OSError, ValueError):
                skipped += 1
                continue
            if size is not None:
                deleted_files += 1
                deleted_bytes += size
    return {"deleted_files": deleted_files, "deleted_bytes": deleted_bytes, "skipped_files": skipped}
