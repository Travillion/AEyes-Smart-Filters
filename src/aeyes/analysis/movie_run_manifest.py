from __future__ import annotations

import json
import os
import tempfile
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

from aeyes.analysis.artifacts import MovieIdentity, ProcessingMetadata
from aeyes.video.timestamps import TimeRange


MOVIE_RUN_MANIFEST_SCHEMA_VERSION = "1.0"


def create_movie_run_manifest(
    path: str | Path,
    *,
    run_id: str,
    movie: MovieIdentity,
    processing: ProcessingMetadata,
    analysis_range: TimeRange,
    expected_windows: list[tuple[Decimal, Decimal]],
    configuration: dict[str, Any],
) -> Path:
    """Create the durable movie-level record before any window is analyzed."""
    target = Path(path)
    if target.exists():
        raise FileExistsError(f"Movie run manifest already exists: {target}")
    manifest = {
        "schema_version": MOVIE_RUN_MANIFEST_SCHEMA_VERSION,
        "run_id": run_id,
        "status": "running",
        "created_at": _now(),
        "updated_at": _now(),
        "completed_at": None,
        "movie": {
            "source_path": movie.source_path,
            "file_size_bytes": movie.file_size_bytes,
            "modified_time_ns": movie.modified_time_ns,
            "fingerprint": movie.fingerprint,
            "duration_seconds": _decimal(movie.duration_seconds),
        },
        "analysis_range": {
            "start_seconds": _decimal(analysis_range.start),
            "end_seconds": _decimal(analysis_range.end),
        },
        "processing": {
            "stage": processing.stage,
            "created_at": processing.created_at,
            "model_id": processing.model_id,
            "prompt_version": processing.prompt_version,
            "response_schema_version": processing.response_schema_version,
            "sampling": dict(processing.sampling),
            "preprocessing_version": processing.preprocessing_version,
            "algorithm_version": processing.algorithm_version,
        },
        "configuration": configuration,
        "expected_window_count": len(expected_windows),
        "completed_window_count": 0,
        "windows": [
            {
                "index": index,
                "start_seconds": _decimal(start),
                "end_seconds": _decimal(end),
                "status": "pending",
                "artifact": None,
            }
            for index, (start, end) in enumerate(expected_windows)
        ],
        "error": None,
    }
    _write(target, manifest, exclusive=True)
    return target


def mark_movie_window_completed(
    path: str | Path,
    *,
    window_index: int,
    artifact_path: str | Path,
) -> None:
    """Record a window only after its immutable artifact has been persisted."""
    target = Path(path)
    manifest = _read(target)
    windows = manifest["windows"]
    if isinstance(window_index, bool) or not isinstance(window_index, int):
        raise ValueError("window_index must be an integer.")
    if window_index < 0 or window_index >= len(windows):
        raise ValueError(f"Unknown movie window index: {window_index}.")
    window = windows[window_index]
    if window["index"] != window_index:
        raise ValueError("Movie manifest window indices are inconsistent.")
    artifact = Path(artifact_path)
    if not artifact.is_file():
        raise FileNotFoundError(
            f"Cannot complete movie window {window_index}: artifact does not exist: {artifact}"
        )
    try:
        relative_artifact = artifact.resolve().relative_to(target.parent.resolve())
    except ValueError:
        relative_artifact = artifact.resolve()
    window["status"] = "completed"
    window["artifact"] = str(relative_artifact).replace("\\", "/")
    manifest["completed_window_count"] = sum(
        item["status"] == "completed" for item in windows
    )
    manifest["updated_at"] = _now()
    _write(target, manifest)


def finish_movie_run_manifest(
    path: str | Path,
    *,
    status: str,
    error: str | None = None,
) -> None:
    """Set the terminal state after completion or an execution failure."""
    if status not in {"completed", "failed", "interrupted"}:
        raise ValueError("Terminal movie manifest status must be completed, failed, or interrupted.")
    target = Path(path)
    manifest = _read(target)
    if status == "completed":
        if manifest["completed_window_count"] != manifest["expected_window_count"]:
            raise ValueError("Cannot complete a movie run while expected windows remain incomplete.")
    manifest["status"] = status
    manifest["updated_at"] = _now()
    manifest["completed_at"] = _now()
    manifest["error"] = error
    _write(target, manifest)


def _read(path: Path) -> dict[str, Any]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if data.get("schema_version") != MOVIE_RUN_MANIFEST_SCHEMA_VERSION:
        raise ValueError("Unsupported movie run manifest schema version.")
    return data


def _write(path: Path, data: dict[str, Any], *, exclusive: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    serialized = json.dumps(data, indent=2, ensure_ascii=False, allow_nan=False) + "\n"
    if exclusive:
        # Exclusive creation prevents accidentally reusing a prior run directory.
        with path.open("x", encoding="utf-8", newline="\n") as stream:
            stream.write(serialized)
        return
    fd, temporary_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=path.parent
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(serialized)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary_name, path)
    finally:
        if os.path.exists(temporary_name):
            os.unlink(temporary_name)


def _decimal(value: Decimal | None) -> str | None:
    return format(value, "f") if value is not None else None


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()
