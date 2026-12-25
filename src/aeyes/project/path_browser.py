"""Directory listings for the token-protected local project file browser."""

import os
from pathlib import Path


def browse_paths(database, location=None, *, directories_only=False):
    root = Path(database).parent
    selected = Path(location).expanduser() if location else root
    if not selected.is_absolute():
        selected = root / selected
    if not selected.is_dir():
        selected = next((parent for parent in selected.parents if parent.is_dir()), root)
    selected = selected.resolve(strict=True)
    entries = []
    with os.scandir(selected) as listing:
        for entry in listing:
            try:
                directory = entry.is_dir()
                available = directory or (not directories_only and entry.is_file())
            except OSError:
                continue
            if available:
                entries.append({"name": entry.name, "path": entry.path, "directory": directory})
    return {
        "directory": str(selected),
        "parent": str(selected.parent) if selected.parent != selected else None,
        "separator": os.sep,
        "places": [str(root), str(Path.home()), *getattr(os, "listdrives", lambda: [os.sep])()],
        "entries": sorted(entries, key=lambda entry: (not entry["directory"], entry["name"].casefold())),
    }
