from __future__ import annotations

import json
import os
import tempfile
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from aeyes.analysis.artifacts import (
    ArtifactValidationError,
    MovieIdentity,
    ProcessingMetadata,
    read_window_artifact,
    window_artifact_filename,
)
from aeyes.analysis.pass1_artifacts_v3 import (
    PASS1_V3_WINDOW_ARTIFACT_SCHEMA_VERSION,
    read_pass1_v3_window_artifact,
)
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
        "sessions": [],
        "active_session_id": None,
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
        "configuration_revisions": [
            {
                "revision": 1,
                "created_at": _now(),
                "parent_revision": None,
                "resume_boundary_seconds": _decimal(analysis_range.start),
                "reason": "initial",
                "overrides": {},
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
            }
        ],
        "active_configuration_revision": 1,
        "next_window_index": len(expected_windows),
        "expected_window_count": len(expected_windows),
        "completed_window_count": 0,
        "windows": [
            {
                "index": index,
                "window_id": _window_id(1, start, end),
                "configuration_revision": 1,
                "start_seconds": _decimal(start),
                "end_seconds": _decimal(end),
                "status": "pending",
                "artifact": None,
                "attempts": [],
            }
            for index, (start, end) in enumerate(expected_windows)
        ],
        "error": None,
    }
    _write(target, manifest, exclusive=True)
    return target


def _window_id(revision: int, start: Decimal, end: Decimal) -> str:
    """Stable identity independent of the globally unique numeric artifact index."""
    return f"r{revision}:{_decimal(start)}:{_decimal(end)}"


def migrate_movie_run_manifest_revisions(path: str | Path) -> bool:
    """Add revision-1 provenance to a legacy schema-1.0 manifest in place.

    The migration is additive: existing window indexes, statuses, attempts,
    artifact paths, and immutable artifact files are preserved byte-for-byte.
    Returns False when the manifest already has revision history.
    """
    target = Path(path)
    manifest = _read(target)
    if manifest.get("configuration_revisions") is not None:
        return False
    processing = manifest.get("processing")
    configuration = manifest.get("configuration")
    windows = manifest.get("windows")
    if not isinstance(processing, dict) or not isinstance(configuration, dict):
        raise ValueError(  # noqa: TRY004 - malformed persisted manifest data
            "Cannot migrate legacy manifest: processing/configuration provenance is missing."
        )
    if not isinstance(windows, list) or not windows:
        raise ValueError("Cannot migrate legacy manifest: window history is missing.")
    try:
        for index, window in enumerate(windows):
            if not isinstance(window, dict) or window.get("index") != index:
                raise ValueError("Legacy manifest window indexes are inconsistent.")
            start = Decimal(window["start_seconds"])
            end = Decimal(window["end_seconds"])
            if not start.is_finite() or not end.is_finite() or end <= start:
                raise ValueError("Legacy manifest contains invalid window bounds.")
        json.dumps(processing, allow_nan=False)
        json.dumps(configuration, allow_nan=False)
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError(f"Cannot migrate legacy manifest safely: {exc}") from exc

    range_start = Decimal(manifest["analysis_range"]["start_seconds"])
    revisions = [
        {
            "revision": 1,
            "created_at": manifest.get("created_at") or _now(),
            "parent_revision": None,
            "resume_boundary_seconds": _decimal(range_start),
            "reason": "legacy-schema-1.0-migration",
            "overrides": {},
            "processing": processing,
            "configuration": configuration,
        }
    ]
    migrated_windows = []
    for window in windows:
        window.setdefault(
            "window_id",
            _window_id(1, Decimal(window["start_seconds"]), Decimal(window["end_seconds"])),
        )
        window.setdefault("configuration_revision", 1)
        migrated_windows.append(window)
    manifest["configuration_revisions"] = revisions
    manifest["active_configuration_revision"] = 1
    manifest["next_window_index"] = max(window["index"] for window in migrated_windows) + 1
    manifest["expected_window_count"] = sum(
        window.get("status") != "superseded" for window in migrated_windows
    )
    manifest["completed_window_count"] = sum(
        window.get("status") == "completed" for window in migrated_windows
    )
    manifest["updated_at"] = _now()
    _write(target, manifest)
    return True


def append_movie_run_configuration_revision(
    path: str | Path,
    *,
    processing: ProcessingMetadata,
    configuration: dict[str, Any],
    resume_boundary: Decimal,
    new_windows: list[tuple[Decimal, Decimal]],
    reason: str,
    overrides: dict[str, Any] | None = None,
) -> list[int]:
    """Append a configuration revision and allocate never-reused window indexes.

    This is a persistence primitive only: callers remain responsible for
    validating movie identity/range and deriving a safe resume boundary before
    invoking it. Existing window records and artifacts are never rewritten.
    """
    target = Path(path)
    migrate_movie_run_manifest_revisions(target)
    manifest = _read(target)
    if manifest.get("status") not in {
        "running",
        "failed",
        "interrupted",
        "completed_with_exceptions",
    }:
        raise ValueError("Cannot revise a movie run that is not resumable.")
    if not isinstance(reason, str) or not reason.strip():
        raise ValueError("Configuration revision reason must be non-empty.")
    boundary = Decimal(str(resume_boundary))
    original_end = Decimal(manifest["analysis_range"]["end_seconds"])
    if (
        not boundary.is_finite()
        or boundary < Decimal(manifest["analysis_range"]["start_seconds"])
        or boundary >= original_end
    ):
        raise ValueError("Resume boundary must fall inside the immutable analysis range.")
    if not isinstance(configuration, dict) or not isinstance(overrides or {}, dict):
        raise TypeError("Configuration and overrides must be dictionaries.")
    try:
        import json

        json.dumps(configuration, allow_nan=False)
        json.dumps(overrides or {}, allow_nan=False)
    except (TypeError, ValueError):
        raise ValueError("Configuration revision values must be JSON-compatible.") from None

    revisions = manifest.setdefault("configuration_revisions", [])
    if not isinstance(revisions, list) or not revisions:
        raise ValueError("Movie run has no valid configuration revision history.")
    revision = max(item["revision"] for item in revisions) + 1
    parent_revision = manifest.get("active_configuration_revision", revisions[-1]["revision"])
    revision_record = {
        "revision": revision,
        "created_at": _now(),
        "parent_revision": parent_revision,
        "resume_boundary_seconds": _decimal(boundary),
        "reason": reason,
        "overrides": overrides or {},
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
    }
    if not new_windows:
        raise ValueError("A configuration revision must allocate at least one window.")
    normalized_windows = [(Decimal(str(start)), Decimal(str(end))) for start, end in new_windows]
    if normalized_windows[0][0] != boundary:
        raise ValueError("The first new window must begin exactly at the resume boundary.")
    previous_end = boundary
    for start_value, end_value in normalized_windows:
        if (
            not start_value.is_finite()
            or not end_value.is_finite()
            or start_value > previous_end
            or end_value <= previous_end
            or end_value > original_end
        ):
            raise ValueError(
                "New revision windows must continuously cover the remaining analysis range without gaps."
            )
        previous_end = end_value
    if previous_end != original_end:
        raise ValueError("New revision windows must end at the immutable analysis-range end.")

    first_index = manifest.get("next_window_index", len(manifest["windows"]))
    if (
        isinstance(first_index, bool)
        or not isinstance(first_index, int)
        or first_index < len(manifest["windows"])
    ):
        raise ValueError("Movie run next_window_index is invalid.")
    # Retire only unfinished windows from the previously active layout.
    # Completed history and its immutable artifacts remain untouched.
    for prior_window in manifest["windows"]:
        if (
            prior_window.get("configuration_revision", 1) == parent_revision
            and prior_window.get("status") == "pending"
        ):
            prior_window["status"] = "superseded"
            prior_window["superseded_by_revision"] = revision

    allocated = []
    for offset, (start_value, end_value) in enumerate(normalized_windows):
        index = first_index + offset
        manifest["windows"].append(
            {
                "index": index,
                "window_id": _window_id(revision, start_value, end_value),
                "configuration_revision": revision,
                "start_seconds": _decimal(start_value),
                "end_seconds": _decimal(end_value),
                "status": "pending",
                "artifact": None,
                "attempts": [],
                "supersedes": None,
            }
        )
        allocated.append(index)
    if len({item["window_id"] for item in manifest["windows"]}) != len(manifest["windows"]):
        raise ValueError("Configuration revision would create duplicate window identities.")
    revisions.append(revision_record)
    manifest["active_configuration_revision"] = revision
    manifest["next_window_index"] = first_index + len(allocated)
    manifest["expected_window_count"] = len(allocated)
    manifest["updated_at"] = _now()
    _write(target, manifest)
    return allocated


def start_movie_window_attempt(path: str | Path, *, window_index: int) -> int:
    """Durably begin the next attempt for a pending movie window."""
    target = Path(path)
    manifest = _read(target)
    window = _window_for_index(manifest, window_index)
    if window["status"] == "completed":
        raise ValueError(
            f"Movie window {window_index} is already completed and cannot be attempted."
        )
    if window["status"] == "superseded":
        raise ValueError(f"Movie window {window_index} is superseded and cannot be attempted.")
    attempts = window.setdefault("attempts", [])
    if not isinstance(attempts, list):
        raise ValueError(  # noqa: TRY004 - malformed persisted attempt history
            f"Movie window {window_index} attempts must be a list."
        )
    if attempts and attempts[-1].get("status") == "running":
        raise ValueError(f"Movie window {window_index} already has a running attempt.")
    attempt_number = len(attempts) + 1
    attempts.append(
        {
            "attempt": attempt_number,
            "status": "running",
            "started_at": _now(),
            "ended_at": None,
            "error": None,
        }
    )
    manifest["updated_at"] = _now()
    _write(target, manifest)
    return attempt_number


def fail_movie_window_attempt(
    path: str | Path,
    *,
    window_index: int,
    error: str,
    status: str = "failed",
) -> None:
    """Close the active attempt without changing a previously completed artifact."""
    if status not in {"failed", "interrupted"}:
        raise ValueError("Attempt terminal status must be failed or interrupted.")
    target = Path(path)
    manifest = _read(target)
    window = _window_for_index(manifest, window_index)
    attempts = window.setdefault("attempts", [])
    if not attempts or attempts[-1].get("status") != "running":
        raise ValueError(f"Movie window {window_index} has no running attempt.")
    attempts[-1]["status"] = status
    attempts[-1]["ended_at"] = _now()
    attempts[-1]["error"] = error
    manifest["updated_at"] = _now()
    _write(target, manifest)


def _window_for_index(manifest: dict[str, Any], window_index: int) -> dict[str, Any]:
    windows = manifest.get("windows")
    if not isinstance(window_index, int) or isinstance(window_index, bool):
        raise TypeError("window_index must be an integer.")
    if not isinstance(windows, list) or window_index < 0 or window_index >= len(windows):
        raise ValueError(f"Unknown movie window index: {window_index}.")
    window = windows[window_index]
    if not isinstance(window, dict) or window.get("index") != window_index:
        raise ValueError("Movie manifest window indices are inconsistent.")
    return window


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
        raise TypeError("window_index must be an integer.")
    if window_index < 0 or window_index >= len(windows):
        raise ValueError(f"Unknown movie window index: {window_index}.")
    window = _window_for_index(manifest, window_index)
    if window["status"] in {"completed", "superseded"}:
        raise ValueError(
            f"Movie window {window_index} is {window['status']} and cannot be completed."
        )
    attempts = window.setdefault("attempts", [])
    if attempts and attempts[-1].get("status") == "running":
        attempts[-1]["status"] = "completed"
        attempts[-1]["ended_at"] = _now()
        attempts[-1]["error"] = None
    artifact = Path(artifact_path)
    if not artifact.is_file():
        raise FileNotFoundError(
            f"Cannot complete movie window {window_index}: artifact does not exist: {artifact}"
        )
    try:
        relative_artifact = artifact.resolve().relative_to(target.parent.resolve())
    except ValueError:
        raise ValueError(
            "Movie window artifacts must be stored inside the run directory."
        ) from None
    _validate_manifest_window_artifact(manifest, window, artifact)
    _validate_cutsheet_window(manifest, target.parent, window_index)
    window["status"] = "completed"
    window["artifact"] = str(relative_artifact).replace("\\", "/")
    active_revision = manifest.get("active_configuration_revision")
    manifest["completed_window_count"] = sum(
        item["status"] == "completed" and item.get("configuration_revision", 1) == active_revision
        for item in windows
    )
    manifest["updated_at"] = _now()
    _write(target, manifest)


def reconcile_movie_run_manifest(path: str | Path) -> list[int]:
    """Validate persisted window artifacts and recover manifest updates.

    A valid canonical artifact for a pending window is treated as the durable
    completion record. Invalid, mismatched, or missing artifacts are never
    promoted to completed. Existing completed entries are revalidated too.
    """
    target = Path(path)
    manifest = _read(target)
    windows = manifest.get("windows")
    if not isinstance(windows, list):
        raise ValueError(  # noqa: TRY004 - malformed persisted manifest data
            "Movie run manifest windows must be a list."
        )
    active_revision = manifest.get("active_configuration_revision", 1)
    active_windows = [
        window
        for window in windows
        if isinstance(window, dict)
        and window.get("configuration_revision", 1) == active_revision
        and window.get("status") != "superseded"
    ]
    if manifest.get("expected_window_count") != len(active_windows):
        raise ValueError("Movie run manifest expected_window_count is inconsistent.")

    recovered: list[int] = []
    recovery_history_changed = False
    for index, window in enumerate(windows):
        if not isinstance(window, dict) or window.get("index") != index:
            raise ValueError("Movie manifest window indices are inconsistent.")
        status = window.get("status")
        if status not in {"pending", "completed", "needs_attention", "superseded"}:
            raise ValueError(f"Unsupported movie window status for index {index}: {status!r}.")
        attempts = window.setdefault("attempts", [])
        if not isinstance(attempts, list):
            raise ValueError(  # noqa: TRY004 - malformed persisted attempt history
                f"Movie window {index} attempts must be a list."
            )
        for attempt_number, attempt in enumerate(attempts, start=1):
            if (
                not isinstance(attempt, dict)
                or attempt.get("attempt") != attempt_number
                or attempt.get("status") not in {"running", "completed", "failed", "interrupted"}
                or not isinstance(attempt.get("started_at"), str)
            ):
                raise ValueError(f"Movie window {index} has invalid attempt history.")
            if attempt.get("status") == "running" and attempt_number != len(attempts):
                raise ValueError(f"Movie window {index} has a non-final running attempt.")

        if status in {"superseded", "needs_attention"}:
            continue

        if status == "completed":
            artifact_value = window.get("artifact")
            if not isinstance(artifact_value, str) or not artifact_value:
                raise ValueError(f"Completed movie window {index} has no artifact path.")
            artifact_path = Path(artifact_value)
            if not artifact_path.is_absolute():
                artifact_path = target.parent / artifact_path
            try:
                artifact_path.resolve().relative_to(target.parent.resolve())
            except ValueError:
                raise ValueError(
                    f"Movie window {index} artifact path escapes the run directory."
                ) from None
        else:
            artifact_path = target.parent / window_artifact_filename(
                index, Decimal(window["start_seconds"])
            )
            if not artifact_path.is_file():
                # A hard process termination can leave the durable attempt
                # marked running even though no artifact was published. Close
                # that attempt before a later resume supersedes this window.
                if attempts and attempts[-1].get("status") == "running":
                    attempts[-1]["status"] = "interrupted"
                    attempts[-1]["ended_at"] = _now()
                    attempts[-1]["error"] = (
                        "Process ended before the window artifact was published; "
                        "attempt closed during manifest reconciliation."
                    )
                    recovery_history_changed = True
                continue

        _validate_manifest_window_artifact(manifest, window, artifact_path)
        _validate_cutsheet_window(manifest, target.parent, index)
        if status == "pending":
            window["status"] = "completed"
            window["artifact"] = (
                artifact_path.resolve().relative_to(target.parent.resolve()).as_posix()
            )
            if attempts and attempts[-1].get("status") in {"running", "failed", "interrupted"}:
                # A valid immutable artifact is the durable completion record.
                # This also repairs the case where artifact publication
                # succeeded but the subsequent manifest update failed.
                attempts[-1]["status"] = "completed"
                attempts[-1]["ended_at"] = attempts[-1].get("ended_at") or _now()
                attempts[-1]["error"] = None
            recovered.append(index)

    pending_seen = False
    active_revision = manifest.get("active_configuration_revision", 1)
    active_windows = [
        window
        for window in windows
        if window.get("configuration_revision", 1) == active_revision
        and window["status"] != "superseded"
    ]
    for window in active_windows:
        if window["status"] == "pending":
            pending_seen = True
        elif pending_seen:
            raise ValueError(
                "Movie run manifest has a completed window after a pending window; "
                "sequential resume would change window successor context."
            )

    completed_count = sum(item["status"] == "completed" for item in active_windows)
    changed = (
        bool(recovered)
        or recovery_history_changed
        or manifest.get("completed_window_count") != completed_count
    )
    if changed:
        manifest["completed_window_count"] = completed_count
        manifest["updated_at"] = _now()
        _write(target, manifest)
    return recovered


def movie_run_resume_boundary(path: str | Path) -> Decimal:
    """Return the first unfinished window's start after validating prior artifacts.

    A completed window does not discharge the overlap obligation shared with
    its unfinished successor. Therefore the resume boundary is the start of
    the first pending window, not the greatest end of a completed window.
    """
    target = Path(path)
    reconcile_movie_run_manifest(target)
    manifest = _read(target)
    windows = manifest.get("windows")
    if not isinstance(windows, list):
        raise ValueError(  # noqa: TRY004 - malformed persisted manifest data
            "Movie run manifest windows must be a list."
        )
    active_revision = manifest.get("active_configuration_revision", 1)
    for window in windows:
        if (
            window.get("configuration_revision", 1) == active_revision
            and window.get("status") != "completed"
            and window.get("status") != "superseded"
        ):
            return Decimal(window["start_seconds"])
    raise ValueError("Cannot resume movie run: all windows are already completed.")


def read_movie_run_manifest(path: str | Path) -> dict[str, Any]:
    """Read a run manifest without modifying it."""
    return _read(Path(path))


def resume_movie_run_manifest(
    path: str | Path,
    *,
    run_id: str,
    movie: MovieIdentity,
    processing: ProcessingMetadata,
    analysis_range: TimeRange,
    expected_windows: list[tuple[Decimal, Decimal]],
    configuration: dict[str, Any],
) -> list[int]:
    """Reconcile and reopen a compatible interrupted run; return completed indexes."""
    target = Path(path)
    manifest = _read(target)
    if manifest.get("run_id") != run_id:
        raise ValueError("Resume run_id does not match the existing manifest.")
    if manifest.get("status") not in {
        "running",
        "failed",
        "interrupted",
        "completed_with_exceptions",
    }:
        raise ValueError(f"Cannot resume movie run with status {manifest.get('status')!r}.")

    expected_movie = {
        "source_path": movie.source_path,
        "file_size_bytes": movie.file_size_bytes,
        "modified_time_ns": movie.modified_time_ns,
        "fingerprint": movie.fingerprint,
        "duration_seconds": _decimal(movie.duration_seconds),
    }
    expected_processing = {
        "stage": processing.stage,
        "created_at": processing.created_at,
        "model_id": processing.model_id,
        "prompt_version": processing.prompt_version,
        "response_schema_version": processing.response_schema_version,
        "sampling": dict(processing.sampling),
        "preprocessing_version": processing.preprocessing_version,
        "algorithm_version": processing.algorithm_version,
    }
    expected_range = {
        "start_seconds": _decimal(analysis_range.start),
        "end_seconds": _decimal(analysis_range.end),
    }
    expected_window_records = [
        {
            "index": index,
            "start_seconds": _decimal(start),
            "end_seconds": _decimal(end),
            "status": "pending",
            "artifact": None,
            "attempts": [],
        }
        for index, (start, end) in enumerate(expected_windows)
    ]
    actual_windows = [
        {key: window.get(key) for key in ("index", "start_seconds", "end_seconds")}
        for window in manifest.get("windows", [])
    ]
    expected_windows_identity = [
        {key: window[key] for key in ("index", "start_seconds", "end_seconds")}
        for window in expected_window_records
    ]
    if manifest.get("movie") != expected_movie:
        raise ValueError("Cannot resume: movie identity differs from the original run.")
    if manifest.get("processing") != expected_processing:
        raise ValueError("Cannot resume: processing metadata differs from the original run.")
    if manifest.get("analysis_range") != expected_range:
        raise ValueError("Cannot resume: analysis range differs from the original run.")
    if manifest.get("configuration") != configuration:
        raise ValueError("Cannot resume: analysis configuration differs from the original run.")
    if actual_windows != expected_windows_identity:
        raise ValueError("Cannot resume: expected window layout differs from the original run.")

    # Only reconcile after confirming that this invocation targets the same
    # immutable movie/configuration identity. A rejected resume must not mutate
    # an unrelated run's manifest.
    reconcile_movie_run_manifest(target)
    manifest = _read(target)
    manifest["status"] = "running"
    manifest["sessions"] = manifest.get("sessions", [])
    previous_session_id = manifest.get("active_session_id")
    previous_session = next(
        (item for item in manifest["sessions"] if item.get("session_id") == previous_session_id),
        None,
    )
    if previous_session is not None and previous_session.get("ended_at") is None:
        previous_session["ended_at"] = _now()
        previous_session["ended_reason"] = "superseded_by_resume"
    session_number = len(manifest["sessions"]) + 1
    session = {
        "session_id": f"session-{session_number:04d}",
        "started_at": _now(),
        "ended_at": None,
        "unresolved_window_count": 0,
        "consecutive_unresolved_window_count": 0,
        "circuit_breaker_triggered": False,
    }
    manifest["sessions"].append(session)
    manifest["active_session_id"] = session["session_id"]
    manifest["updated_at"] = _now()
    manifest["completed_at"] = None
    manifest["error"] = None
    _write(target, manifest)
    return sorted(
        index for index, window in enumerate(manifest["windows"]) if window["status"] == "completed"
    )


def _validate_cutsheet_window(
    manifest: dict[str, Any],
    run_directory: Path,
    window_index: int,
) -> None:
    """Require all configured cutsheet outputs before accepting completion."""
    window = _window_for_index(manifest, window_index)
    revision_number = window.get("configuration_revision")
    revisions = manifest.get("configuration_revisions")
    revision_record = (
        next(
            (item for item in revisions if item.get("revision") == revision_number),
            None,
        )
        if isinstance(revisions, list) and revision_number is not None
        else None
    )
    configuration = (
        revision_record["configuration"]
        if revision_record is not None
        else manifest.get("configuration", {})
    )
    if configuration.get("cutsheet_enabled") is not True:
        return
    root = run_directory / "cutsheet"
    cutsheet_manifest = root / "manifest.json"
    index_page = root / "index.html"
    if not cutsheet_manifest.is_file() or not index_page.is_file():
        raise ValueError(f"Movie window {window_index} is missing its required cutsheet outputs.")
    try:
        data = json.loads(cutsheet_manifest.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(
            f"Movie window {window_index} cutsheet manifest is invalid: {exc}"
        ) from exc
    completed_windows = data.get("windows")
    if not isinstance(completed_windows, list) or window_index not in completed_windows:
        raise ValueError(f"Movie window {window_index} has no durable cutsheet completion marker.")
    frames = data.get("frames")
    if not isinstance(frames, list):
        raise ValueError(  # noqa: TRY004 - malformed persisted cutsheet data
            "Cutsheet frames must be a list."
        )
    for frame in frames:
        if not isinstance(frame, dict) or frame.get("window_index") != window_index:
            continue
        image = frame.get("image")
        if not isinstance(image, str) or not image:
            raise ValueError(f"Movie window {window_index} cutsheet frame has no image path.")
        image_path = root / image
        try:
            image_path.resolve().relative_to(root.resolve())
        except ValueError:
            raise ValueError(
                f"Movie window {window_index} cutsheet image path escapes its directory."
            ) from None
        if not image_path.is_file():
            raise ValueError(f"Movie window {window_index} cutsheet image is missing: {image_path}")


def _successful_attempt_model_id(
    artifact_path: Path,
    *,
    run_id: str,
    window_index: int,
    attempt_number: int | None,
    expected_processing: dict[str, Any],
) -> str:
    """Return the model recorded by the single validated attempt for this artifact.

    The run-level processing record identifies the configured primary model and
    remains immutable across resume. A window artifact may legitimately have
    been produced by the configured fallback, so its model identity is checked
    against the durable, validated attempt record rather than the run primary.
    Legacy artifacts without attempt records retain the original exact-match
    behavior.
    """
    attempts_directory = artifact_path.parent / "attempts"
    pattern = f"window-{window_index:06d}-attempt-*.json"
    successful_records = []
    if attempts_directory.is_dir():
        for attempt_path in attempts_directory.glob(pattern):
            try:
                record = json.loads(attempt_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                raise ValueError(
                    f"Movie window {window_index} attempt record is unreadable: {attempt_path.name}."
                ) from exc
            if not isinstance(record, dict):
                raise TypeError(
                    f"Movie window {window_index} attempt record must contain an object."
                )
            window_data = record.get("window")
            if (
                record.get("run_id") != run_id
                or not isinstance(window_data, dict)
                or window_data.get("index") != window_index
            ):
                raise ValueError(
                    f"Movie window {window_index} attempt provenance does not match manifest."
                )
            validation = record.get("validation")
            if isinstance(validation, dict) and validation.get("status") == "passed":
                successful_records.append(record)

    if not successful_records:
        if attempt_number not in {None, 1}:
            raise ValueError(
                f"Movie window {window_index} has no retained provenance for attempt {attempt_number}."
            )
        return expected_processing["model_id"]
    if len(successful_records) != 1:
        raise ValueError(
            f"Movie window {window_index} must have exactly one successful analysis attempt."
        )

    successful = successful_records[0]
    if attempt_number is not None and successful.get("attempt") != attempt_number:
        raise ValueError(
            f"Movie window {window_index} successful attempt number does not match artifact."
        )
    attempt_processing = successful.get("processing")
    if not isinstance(attempt_processing, dict):
        raise TypeError(
            f"Movie window {window_index} successful attempt has no processing provenance."
        )
    model_id = attempt_processing.get("model_id")
    if not isinstance(model_id, str) or not model_id.strip():
        raise ValueError(
            f"Movie window {window_index} successful attempt has an invalid model identity."
        )
    for field in (
        "prompt_version",
        "response_schema_version",
        "algorithm_version",
        "preprocessing_version",
    ):
        if attempt_processing.get(field) != expected_processing[field]:
            raise ValueError(
                f"Movie window {window_index} successful attempt {field} does not match manifest."
            )
    return model_id


def _validate_manifest_window_artifact(
    manifest: dict[str, Any],
    window: dict[str, Any],
    artifact_path: Path,
) -> None:
    try:
        # Keep the existing v2 artifact reader unchanged. V3 has a distinct
        # schema because its category assessments are per-target-frame records,
        # not legacy FrameObservation/Finding objects.
        with artifact_path.open("r", encoding="utf-8") as stream:
            artifact_header = json.load(stream)
        if (
            isinstance(artifact_header, dict)
            and artifact_header.get("schema_version") == PASS1_V3_WINDOW_ARTIFACT_SCHEMA_VERSION
        ):
            artifact = read_pass1_v3_window_artifact(artifact_path)
        else:
            artifact = read_window_artifact(artifact_path)
    except (ArtifactValidationError, OSError, ValueError, json.JSONDecodeError) as exc:
        raise ValueError(f"Movie window {window['index']} artifact is invalid: {exc}") from exc

    expected_movie = manifest["movie"]
    actual_movie = artifact.movie
    actual_processing = artifact.processing
    revision_number = window.get("configuration_revision")
    revisions = manifest.get("configuration_revisions")
    if isinstance(revisions, list) and revision_number is not None:
        revision_record = next(
            (item for item in revisions if item.get("revision") == revision_number),
            None,
        )
        if revision_record is None:
            raise ValueError(
                f"Movie window {window['index']} references unknown configuration revision {revision_number}."
            )
        expected_processing = revision_record["processing"]
    else:
        # Schema-1.0 manifests predate revision history; their single
        # run-level processing record remains authoritative.
        expected_processing = manifest["processing"]
    if artifact.run_id != manifest["run_id"]:
        raise ValueError(f"Movie window {window['index']} artifact run_id does not match manifest.")
    if (
        actual_movie.source_path != expected_movie["source_path"]
        or actual_movie.file_size_bytes != expected_movie.get("file_size_bytes")
        or actual_movie.modified_time_ns != expected_movie.get("modified_time_ns")
        or actual_movie.fingerprint != expected_movie.get("fingerprint")
        or _decimal(actual_movie.duration_seconds) != expected_movie.get("duration_seconds")
    ):
        raise ValueError(
            f"Movie window {window['index']} artifact movie identity does not match manifest."
        )
    successful_attempt_model = _successful_attempt_model_id(
        artifact_path,
        run_id=manifest["run_id"],
        window_index=window["index"],
        # Older v3 artifacts predate the explicit attempt_number field. Their
        # successful attempt record, when present, remains authoritative.
        attempt_number=artifact_header.get("attempt_number"),
        expected_processing=expected_processing,
    )
    if (
        actual_processing.stage != expected_processing["stage"]
        or actual_processing.created_at != expected_processing["created_at"]
        or actual_processing.model_id != successful_attempt_model
        or actual_processing.prompt_version != expected_processing["prompt_version"]
        or actual_processing.response_schema_version
        != expected_processing["response_schema_version"]
        or dict(actual_processing.sampling) != expected_processing["sampling"]
        or actual_processing.preprocessing_version != expected_processing["preprocessing_version"]
        or actual_processing.algorithm_version != expected_processing["algorithm_version"]
    ):
        raise ValueError(
            f"Movie window {window['index']} artifact processing metadata does not match manifest."
        )
    if (
        artifact.window_index != window["index"]
        or artifact.start_seconds != Decimal(window["start_seconds"])
        or artifact.end_seconds != Decimal(window["end_seconds"])
    ):
        raise ValueError(
            f"Movie window {window['index']} artifact window identity does not match manifest."
        )


def finish_movie_run_manifest(
    path: str | Path,
    *,
    status: str,
    error: str | None = None,
) -> None:
    """Set the terminal state after completion or an execution failure."""
    if status not in {"completed", "completed_with_exceptions", "failed", "interrupted"}:
        raise ValueError("Unsupported terminal movie manifest status.")
    target = Path(path)
    manifest = _read(target)
    if status in {"completed", "completed_with_exceptions"}:
        active_revision = manifest.get("active_configuration_revision", 1)
        active_windows = [
            window
            for window in manifest["windows"]
            if window.get("configuration_revision", 1) == active_revision
            and window.get("status") != "superseded"
        ]
        completed_count = sum(window.get("status") == "completed" for window in active_windows)
        unresolved_count = sum(
            window.get("status") == "needs_attention" for window in active_windows
        )
        if completed_count + unresolved_count != manifest["expected_window_count"]:
            raise ValueError(
                "Cannot complete a movie run while expected windows remain incomplete."
            )
        if status == "completed" and unresolved_count:
            raise ValueError("Use completed_with_exceptions when windows need attention.")
        if status == "completed_with_exceptions" and not unresolved_count:
            raise ValueError("completed_with_exceptions requires unresolved windows.")
    manifest["status"] = status
    manifest["updated_at"] = _now()
    manifest["completed_at"] = _now()
    manifest["error"] = error
    _write(target, manifest)


def start_movie_run_session(path: str | Path) -> str:
    """Start a fresh processing session with clean circuit-breaker counters."""
    target = Path(path)
    manifest = _read(target)
    sessions = manifest.setdefault("sessions", [])
    session_number = len(sessions) + 1
    session_id = f"session-{session_number:04d}"
    sessions.append(
        {
            "session_id": session_id,
            "started_at": _now(),
            "ended_at": None,
            "unresolved_window_count": 0,
            "consecutive_unresolved_window_count": 0,
            "circuit_breaker_triggered": False,
        }
    )
    manifest["active_session_id"] = session_id
    manifest["updated_at"] = _now()
    _write(target, manifest)
    return session_id


def record_movie_window_needs_attention(path: str | Path, *, window_index: int) -> None:
    """Mark an exhausted response-validation window without losing its attempt history."""
    target = Path(path)
    manifest = _read(target)
    window = _window_for_index(manifest, window_index)
    if window.get("status") not in {"pending", "needs_attention"}:
        raise ValueError("Only unfinished windows can be marked needs_attention.")
    window["status"] = "needs_attention"
    manifest["updated_at"] = _now()
    _write(target, manifest)


def record_movie_session_unresolved(
    path: str | Path,
    *,
    consecutive_limit: int,
    total_limit: int,
) -> bool:
    """Increment session-scoped circuit-breaker counters; return whether to stop."""
    target = Path(path)
    manifest = _read(target)
    session_id = manifest.get("active_session_id")
    session = next(
        (item for item in manifest.get("sessions", []) if item.get("session_id") == session_id),
        None,
    )
    if session is None:
        raise ValueError("Movie run has no active processing session.")
    session["unresolved_window_count"] += 1
    session["consecutive_unresolved_window_count"] += 1
    triggered = (
        session["consecutive_unresolved_window_count"] >= consecutive_limit
        or session["unresolved_window_count"] >= total_limit
    )
    session["circuit_breaker_triggered"] = triggered
    manifest["updated_at"] = _now()
    _write(target, manifest)
    return triggered


def record_movie_session_success(path: str | Path) -> None:
    """Reset only the consecutive unresolved counter after a successful window."""
    target = Path(path)
    manifest = _read(target)
    session_id = manifest.get("active_session_id")
    session = next(
        (item for item in manifest.get("sessions", []) if item.get("session_id") == session_id),
        None,
    )
    if session is None:
        raise ValueError("Movie run has no active processing session.")
    session["consecutive_unresolved_window_count"] = 0
    manifest["updated_at"] = _now()
    _write(target, manifest)


def finish_movie_run_session(path: str | Path, *, circuit_breaker_triggered: bool = False) -> None:
    """Close the active session without altering prior session counters."""
    target = Path(path)
    manifest = _read(target)
    session_id = manifest.get("active_session_id")
    session = next(
        (item for item in manifest.get("sessions", []) if item.get("session_id") == session_id),
        None,
    )
    if session is not None and session.get("ended_at") is None:
        session["ended_at"] = _now()
        session["circuit_breaker_triggered"] = circuit_breaker_triggered
    manifest["active_session_id"] = None
    manifest["updated_at"] = _now()
    _write(target, manifest)


def _read(path: Path) -> dict[str, Any]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if data.get("schema_version") != MOVIE_RUN_MANIFEST_SCHEMA_VERSION:
        raise ValueError("Unsupported movie run manifest schema version.")
    return data


def _write(path: Path, data: dict[str, Any], *, exclusive: bool = False) -> None:
    serialized = json.dumps(data, indent=2, ensure_ascii=False, allow_nan=False) + "\n"
    path.parent.mkdir(parents=True, exist_ok=True)
    # Stage every manifest update in the same directory, flush the complete
    # document, then publish it atomically. Initial creation uses a hard link
    # so it remains exclusive (never replacing an existing run manifest).
    fd, temporary_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(serialized)
            stream.flush()
            os.fsync(stream.fileno())
        if exclusive:
            try:
                os.link(temporary_name, path)
            except OSError:
                # Windows can report an existing hard-link destination as
                # WinError 183; normalize that platform-specific error.
                if path.exists():
                    raise FileExistsError(f"Movie run manifest already exists: {path}") from None
                raise
        else:
            os.replace(temporary_name, path)
    finally:
        if os.path.exists(temporary_name):
            os.unlink(temporary_name)


def _decimal(value: Decimal | None) -> str | None:
    return format(value, "f") if value is not None else None


def _now() -> str:
    return datetime.now(UTC).isoformat()
