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
