"""Local artifact policy v1. Observation never creates or repairs a path."""
from __future__ import annotations

import hashlib
import os
import stat
from pathlib import Path

from .operations import _safe_windows_path_component
from .staging_files import pinned_root

OPTIONAL_EXPORT = "pass2.cut_intervals.export"
EXPORT_MEDIA = "application/json"
DISPOSABLE_ROLES = frozenset({OPTIONAL_EXPORT, "dsa_frame"})


def locator_key(relative: str) -> str:
    if (not isinstance(relative, str) or not relative.strip()
            or any(not _safe_windows_path_component(part) for part in relative.split("/"))
            or ".staging" in relative.casefold().split("/")):
        raise ValueError("unsafe artifact path")
    return relative.casefold()


def conflicting_locators(rows):
    owners = {}
    conflicts = set()
    for row in rows:
        key = str(row["relative_path"]).replace("\\", "/").casefold()
        current = row["artifact_id"]
        other = owners.setdefault(key, current)
        if other != current:
            conflicts.update((current, other))
    return conflicts


def observe(root: Path, relative: str, *, digest: bool) -> tuple[int | None, str | None, str | None]:
    """Inspect one opened object and recheck the name, handle and ancestors."""
    inside = False
    try:
        locator_key(relative)
        parts = relative.split("/")
        with pinned_root(root) as tree:
            inside = True
            directory = tree.root
            for part in parts[:-1]:
                directory = tree.child_for_read(directory, part)
            with directory.open_read(parts[-1]) as handle:
                before = os.fstat(handle.fileno())
                if not stat.S_ISREG(before.st_mode) or not before.st_ino or before.st_nlink != 1:
                    raise ValueError("untrusted file type, identity or link count")
                directory.check_file(before, parts[-1])
                if os.name == "nt":
                    from .windows_staging import check_payload_streams

                    check_payload_streams(handle)
                measured = hashlib.file_digest(handle, "sha256").hexdigest() if digest else None
                after = os.fstat(handle.fileno())
                if (before.st_size, before.st_mtime_ns, before.st_ctime_ns) != (
                    after.st_size, after.st_mtime_ns, after.st_ctime_ns
                ):
                    raise ValueError("file changed during observation")
                directory.check_file(before, parts[-1])
                tree.check()
                return before.st_size, measured, None
    except FileNotFoundError:
        return None, None, "artifact file is missing" if inside else "configured asset root is unavailable"
    except (OSError, ValueError, OverflowError) as exc:
        return None, None, f"unsafe or inaccessible artifact: {exc}"
