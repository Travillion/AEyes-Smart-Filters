"""Inventory and explicit cleanup of a movie project's tracked storage."""

import os
import stat
import sys
from pathlib import Path
from shutil import which
from subprocess import DEVNULL, Popen, TimeoutExpired
from threading import Thread

from .database import read_snapshot
from .frame_cache import delete_snapshot_file, frame_locator
from .native_worker import native_operation_lock, worker_lock_directory
from .navigation import native_activity
from .operations import OperationConflictError
from .output_storage import output_sizes
from .paths import database_path, managed_asset_root
from .snapshots import _has_table, _install_snapshot_table, _prepared_files
from .source import _write_scope
from .staging_files import pinned_root


def _snapshot_files(db, root):
    """Map each known managed name to its digest and canonical owners."""
    files = {}

    def add(namespace, digest, frame=None):
        loc = Path(frame_locator(namespace, digest))
        for path in (loc, loc.with_name("recovered-" + loc.name)):
            _, owners = files.setdefault(path, (digest, set()))
            if frame is not None:
                owners.add(frame)

    sources = [row[0] for row in db.execute("SELECT source_revision_id FROM source_media_revision")]
    for source in sources:
        for frame, digests in _prepared_files(db, source).items():
            for digest in digests:
                add(source, digest, frame)
    if _has_table(db, "review_snapshot"):
        for scope, acquisition, digest, frame in db.execute("""
            SELECT scope, acquisition_id, digest, frame_id FROM review_snapshot
            JOIN frame_acquisition USING(acquisition_id) WHERE digest IS NOT NULL
        """):
            add(f"display:{scope}:{acquisition}", digest, frame)
    # Trash may remove an acquisition while leaving its registered, reusable cache entry.
    for source, digest, relative in db.execute("""
        SELECT source_revision_id, sha256, relative_path FROM artifact
        WHERE role='dsa_frame' AND source_revision_id IS NOT NULL AND sha256 IS NOT NULL
    """):
        if relative == frame_locator(source, digest):
            add(source, digest)

    protected = {Path(path) for path, in db.execute("""
        SELECT relative_path FROM artifact WHERE role <> 'dsa_frame'
    """)}
    for path, in db.execute("SELECT path FROM source_media_location"):
        source = Path(path)
        if source.is_relative_to(root):
            protected.add(source.relative_to(root))
    return {path: record for path, record in files.items() if path not in protected}


def _present_snapshots(db, tree, directory):
    files = _snapshot_files(db, tree.root.path)
    tree.check()
    # The file list can be far smaller than the number of saved acquisitions.
    for name in os.listdir(directory.path if directory.fd is None else directory.fd):
        if record := files.get(Path("frames") / name):
            yield name, record


def _regular_info(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if (not stat.S_ISREG(info.st_mode)
            or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        return None
    return info


def _worker_storage(database):
    count = total = 0
    try:
        with pinned_root(worker_lock_directory(database)) as tree:
            for name in os.listdir(tree.root.path if tree.root.fd is None else tree.root.fd):
                if (len(name) == 69 and name.endswith(".lock")
                        and all(c in "0123456789abcdef" for c in name[:-5])
                        and (info := _regular_info(tree.root.path / name)) is not None):
                    count += 1
                    total += info.st_size
            tree.check()
    except (OSError, ValueError):
        return 0, 0
    return count, total


@read_snapshot
def project_storage(db):
    database = database_path(db)
    root = managed_asset_root(db)
    database_bytes = sum(info.st_size for suffix in ("", "-wal", "-shm", "-journal")
                         if (info := _regular_info(database.with_name(database.name + suffix))) is not None)
    snapshot_bytes = snapshot_count = 0
    outputs = {"preview_bytes": 0, "preview_files": 0, "export_bytes": 0, "export_files": 0}
    worker_files, worker_bytes = _worker_storage(database)
    availability = "present"
    try:
        with pinned_root(root) as tree:
            try:
                frames = tree.child_for_read(tree.root, "frames")
            except FileNotFoundError:
                pass
            else:
                for name, _ in _present_snapshots(db, tree, frames):
                    info = _regular_info(frames.path / name)
                    if info is not None and info.st_nlink == 1:
                        snapshot_bytes += info.st_size
                        snapshot_count += 1
                tree.check()
            outputs = output_sizes(db, root)
    except FileNotFoundError:
        availability = "missing"
    except (OSError, ValueError):
        availability = "inaccessible"
    return {
        "asset_root": str(root), "asset_availability": availability,
        "database_bytes": database_bytes, "snapshot_bytes": snapshot_bytes,
        "snapshot_files": snapshot_count, **outputs,
        "worker_files": worker_files, "worker_bytes": worker_bytes,
        "total_bytes": database_bytes + snapshot_bytes + outputs["preview_bytes"] + outputs["export_bytes"]
        + worker_bytes,
    }


def delete_project_snapshots(db, expected_root, *, confirmed):
    """Apply the shared frame lifecycle to all verified snapshot files in the current assets."""
    if confirmed is not True:
        raise ValueError("Confirm deletion of all regenerable snapshots")
    with native_operation_lock(db, "project-frame-snapshots"), _write_scope(db):
        root = managed_asset_root(db)
        if str(root) != expected_root:
            raise OperationConflictError("Project assets moved. Refresh storage and try again.")
        if any(row["status"] == "running" for row in native_activity(db)):
            raise OperationConflictError("Stop active movie work before deleting all snapshots.")
        with pinned_root(root) as tree:
            try:
                directory = tree.child_for_read(tree.root, "frames")
            except FileNotFoundError:
                return {"deleted_files": 0, "deleted_bytes": 0, "skipped_files": 0}
            deleted_files = deleted_bytes = skipped = 0
            changed, blocked = set(), set()
            for name, (digest, owners) in _present_snapshots(db, tree, directory):
                try:
                    size = delete_snapshot_file(tree, directory, name, digest)
                except (OSError, ValueError):
                    # Directory identity failures must stop the operation entirely.
                    tree.check()
                    blocked.update(owners)
                    skipped += 1
                    continue
                if size is not None:
                    deleted_files += 1
                    deleted_bytes += size
                    changed.update(owners)
            if frames := changed - blocked:
                _install_snapshot_table(db)
                db.executemany("""
                    INSERT INTO frame_snapshot VALUES (?,NULL,NULL)
                    ON CONFLICT(frame_id) DO UPDATE SET digest=NULL,decoder=NULL
                """, ((frame,) for frame in frames))
    return {"deleted_files": deleted_files, "deleted_bytes": deleted_bytes, "skipped_files": skipped}


def open_assets_folder(db):
    """Reveal the registered local assets directory in the OS file manager."""
    root = managed_asset_root(db)
    with pinned_root(root) as tree:
        tree.check()
        if os.name == "nt":
            os.startfile(root)
        else:
            command = which("open" if sys.platform == "darwin" else "xdg-open")
            if not command:
                raise OSError("A desktop file manager could not be found")
            process = Popen([command, str(root)], stdin=DEVNULL, stdout=DEVNULL, stderr=DEVNULL)
            try:
                if process.wait(timeout=0.5) != 0:
                    raise OSError("The desktop file manager could not open the assets folder")
            except TimeoutExpired:
                Thread(target=process.wait, daemon=True).start()
