from __future__ import annotations

import json
import os
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from enum import StrEnum
from pathlib import Path
from typing import Any

from PIL import Image

from aeyes.analysis.artifacts import (
    ArtifactValidationError,
    FrameObservation,
    ObservationStatus,
    read_window_artifact,
)
from aeyes.analysis.movie_run_manifest import read_movie_run_manifest
from aeyes.video.sampler import iter_frames_at_timestamps

REVIEW_DECISIONS_SCHEMA_VERSION = "1.0.0"
REVIEWABLE_STATUSES = frozenset(
    {
        ObservationStatus.QUALIFYING,
        ObservationStatus.SUSPICIOUS,
    }
)


class ReviewDataError(ValueError):
    """Raised when a Pass 1 run or its review state is invalid."""


class ReviewOutcome(StrEnum):
    KEEP = "keep"
    REJECT = "reject"


@dataclass(frozen=True)
class ReviewItem:
    """One immutable Pass 1 frame observation presented for human triage."""

    observation: FrameObservation
    run_id: str
    movie_path: str
    window_start: Decimal
    window_end: Decimal
    artifact_path: str
    evidence_path: Path | None

    @property
    def observation_id(self) -> str:
        return self.observation.observation_id

    @property
    def timestamp(self) -> Decimal:
        return self.observation.timestamp


@dataclass(frozen=True)
class ReviewSession:
    """Read-only view of a Pass 1 run plus its eligible review items."""

    run_directory: Path
    run_id: str
    run_status: str
    movie_path: str
    movie_duration: Decimal | None
    items: tuple[ReviewItem, ...]
    completed_window_count: int = 0
    total_window_count: int = 0


@dataclass(frozen=True)
class ReviewDecision:
    """A human decision stored separately from the immutable model observation."""

    observation_id: str
    outcome: ReviewOutcome
    updated_at: str
    note: str = ""
    corrected_category: str | None = None


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _safe_child(root: Path, relative: str, *, description: str) -> Path:
    if not isinstance(relative, str) or not relative.strip():
        raise ReviewDataError(f"{description} must be a non-empty relative path.")
    candidate = (root / relative).resolve()
    try:
        candidate.relative_to(root.resolve())
    except ValueError:
        raise ReviewDataError(f"{description} escapes the Pass 1 run directory.") from None
    return candidate


def _load_cutsheet_evidence(run_directory: Path) -> dict[str, Path]:
    """Map stable observation IDs to manifest-referenced evidence image paths."""
    manifest_path = run_directory / "cutsheet" / "manifest.json"
    if not manifest_path.is_file():
        return {}
    try:
        payload = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ReviewDataError(f"Unable to read cutsheet manifest: {exc}") from exc
    if not isinstance(payload, Mapping):
        raise ReviewDataError("Cutsheet manifest root must be an object.")
    frames = payload.get("frames", [])
    if not isinstance(frames, list):
        raise ReviewDataError("Cutsheet manifest frames must be a list.")

    result: dict[str, Path] = {}
    cutsheet_root = run_directory / "cutsheet"
    for frame in frames:
        if not isinstance(frame, Mapping):
            continue
        observation_ids = frame.get("observation_ids", [])
        image_relative = frame.get("image")
        if not isinstance(observation_ids, list) or not isinstance(image_relative, str):
            continue
        image_path = _safe_child(cutsheet_root, image_relative, description="Cutsheet image path")
        for observation_id in observation_ids:
            if isinstance(observation_id, str) and observation_id:
                result[observation_id] = image_path
    return result


def load_review_session(
    run_directory: str | Path,
    *,
    previous_session=None,
) -> ReviewSession:
    """Load reviewable observations from completed windows in a Pass 1 run.

    The run manifest is authoritative for completion and artifact membership.
    The source artifacts are validated and never modified. Evidence images are
    optional: an observation remains reviewable when its cutsheet image is gone.
    """
    root = Path(run_directory).expanduser().resolve()
    manifest_path = root / "run-manifest.json"
    try:
        manifest = read_movie_run_manifest(manifest_path)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        raise ReviewDataError(f"Unable to read Pass 1 run manifest: {exc}") from exc

    configuration = manifest.get("configuration")
    if isinstance(configuration, Mapping) and "selection_window_plan" in configuration:
        from aeyes.analysis.review_v3 import load_review_session_v3

        return load_review_session_v3(
            root,
            manifest=manifest,
            previous_session=previous_session,
        )

    run_id = manifest.get("run_id")
    movie = manifest.get("movie")
    windows = manifest.get("windows")
    if not isinstance(run_id, str) or not run_id:
        raise ReviewDataError("Run manifest is missing a valid run_id.")
    if not isinstance(movie, Mapping) or not isinstance(movie.get("source_path"), str):
        raise ReviewDataError("Run manifest is missing movie identity.")
    if not isinstance(windows, list):
        raise ReviewDataError("Run manifest windows must be a list.")
    processing = manifest.get("processing")
    if not isinstance(processing, Mapping) or processing.get("stage") != "pass1":
        raise ReviewDataError("Review interface requires a Pass 1 run manifest.")

    evidence_by_id = _load_cutsheet_evidence(root)
    items: list[ReviewItem] = []
    seen_ids: set[str] = set()

    for window_record in windows:
        if not isinstance(window_record, Mapping):
            raise ReviewDataError("Run manifest contains a malformed window record.")
        if window_record.get("status") != "completed":
            continue
        artifact_relative = window_record.get("artifact")
        artifact_path = _safe_child(root, artifact_relative, description="Window artifact path")
        try:
            artifact = read_window_artifact(artifact_path)
        except (OSError, ArtifactValidationError, ValueError) as exc:
            raise ReviewDataError(
                f"Unable to validate completed window artifact {artifact_relative!r}: {exc}"
            ) from exc

        expected_index = window_record.get("index")
        if (
            artifact.run_id != run_id
            or artifact.window_index != expected_index
            or artifact.start_seconds != Decimal(str(window_record.get("start_seconds")))
            or artifact.end_seconds != Decimal(str(window_record.get("end_seconds")))
            or artifact.movie.source_path != movie["source_path"]
        ):
            raise ReviewDataError(
                f"Window artifact {artifact_relative!r} does not match its run manifest entry."
            )

        for observation in artifact.observations:
            if observation.status not in REVIEWABLE_STATUSES:
                continue
            if observation.observation_id in seen_ids:
                raise ReviewDataError(
                    f"Duplicate observation ID across completed artifacts: "
                    f"{observation.observation_id!r}."
                )
            seen_ids.add(observation.observation_id)
            items.append(
                ReviewItem(
                    observation=observation,
                    run_id=run_id,
                    movie_path=movie["source_path"],
                    window_start=artifact.start_seconds,
                    window_end=artifact.end_seconds,
                    artifact_path=artifact_relative.replace("\\", "/"),
                    evidence_path=evidence_by_id.get(observation.observation_id),
                )
            )

    items.sort(
        key=lambda item: (
            item.timestamp,
            item.observation.source_window_index,
            item.observation.source_frame_index,
            item.observation_id,
        )
    )
    duration_raw = movie.get("duration_seconds")
    duration = Decimal(str(duration_raw)) if duration_raw is not None else None
    return ReviewSession(
        run_directory=root,
        run_id=run_id,
        run_status=str(manifest.get("status", "unknown")),
        movie_path=movie["source_path"],
        movie_duration=duration,
        items=tuple(items),
        completed_window_count=sum(
            isinstance(record, Mapping) and record.get("status") == "completed"
            for record in windows
        ),
        total_window_count=len(windows),
    )


def rebuild_review_evidence(session: ReviewSession, observation_id: str) -> Path:
    """Recreate one missing cutsheet image from its exact source movie frame."""
    item = next(
        (candidate for candidate in session.items if candidate.observation_id == observation_id),
        None,
    )
    if item is None:
        raise ReviewDataError(f"Unknown review observation ID: {observation_id!r}.")
    if getattr(item, "frame_metadata", None) is not None:
        from aeyes.analysis.review_v3 import rebuild_review_evidence_v3

        return rebuild_review_evidence_v3(session, observation_id)
    target = item.evidence_path
    if target is None:
        raise ReviewDataError(
            "No cutsheet manifest entry exists for this observation; its snapshot "
            "cannot be rebuilt individually."
        )
    if target.is_file():
        return target

    source = Path(session.movie_path).expanduser().resolve()
    if not source.is_file():
        raise ReviewDataError(f"Original movie is unavailable: {source}")
    try:
        run_manifest = read_movie_run_manifest(session.run_directory / "run-manifest.json")
    except (OSError, ValueError) as exc:
        raise ReviewDataError(f"Unable to verify original movie identity: {exc}") from exc
    movie = run_manifest.get("movie")
    if not isinstance(movie, Mapping):
        raise ReviewDataError("Run manifest is missing movie identity.")
    stat = source.stat()
    if (
        movie.get("source_path") != str(source)
        or movie.get("file_size_bytes") != stat.st_size
        or movie.get("modified_time_ns") != stat.st_mtime_ns
    ):
        raise ReviewDataError(
            "The original movie no longer matches the file used for this Pass 1 run. "
            "Snapshot reconstruction was stopped to avoid using the wrong source."
        )

    try:
        frames = tuple(iter_frames_at_timestamps(source, (item.timestamp,), decoder="software"))
    except (OSError, RuntimeError, ValueError) as exc:
        raise ReviewDataError(f"Unable to extract the original frame: {exc}") from exc
    if len(frames) != 1:
        raise ReviewDataError("Frame extraction did not return exactly one image.")
    frame = frames[0]
    observation = item.observation
    if (
        frame.timestamp != observation.timestamp
        or frame.pts != observation.pts
        or frame.time_base.numerator != observation.time_base_numerator
        or frame.time_base.denominator != observation.time_base_denominator
        or frame.width <= 0
        or frame.height <= 0
    ):
        raise ReviewDataError(
            "The extracted frame does not match the recorded PTS/time-base identity. "
            "The snapshot was not written."
        )

    target.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{target.stem}.", suffix=".png", dir=target.parent
    )
    os.close(descriptor)
    try:
        Image.fromarray(frame.image).save(temporary_name, format="PNG")
        with open(temporary_name, "rb+") as stream:
            os.fsync(stream.fileno())
        os.replace(temporary_name, target)
    finally:
        if os.path.exists(temporary_name):
            os.unlink(temporary_name)
    return target


def review_decisions_path(run_directory: str | Path) -> Path:
    return Path(run_directory).expanduser().resolve() / "review" / "decisions.json"


def _decision_to_dict(decision: ReviewDecision) -> dict[str, Any]:
    return {
        "outcome": decision.outcome.value,
        "updated_at": decision.updated_at,
        "note": decision.note,
        "corrected_category": decision.corrected_category,
    }


def _load_decision_file(path: Path, run_id: str) -> dict[str, ReviewDecision]:
    if not path.exists():
        return {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ReviewDataError(f"Unable to read review decisions: {exc}") from exc
    if not isinstance(payload, Mapping):
        raise ReviewDataError("Review decisions root must be an object.")
    if payload.get("schema_version") != REVIEW_DECISIONS_SCHEMA_VERSION:
        raise ReviewDataError("Unsupported review decisions schema version.")
    if payload.get("run_id") != run_id:
        raise ReviewDataError("Review decisions belong to a different Pass 1 run.")
    raw_decisions = payload.get("decisions")
    if not isinstance(raw_decisions, Mapping):
        raise ReviewDataError("Review decisions must contain a decisions object.")

    result: dict[str, ReviewDecision] = {}
    for observation_id, raw in raw_decisions.items():
        if (
            not isinstance(observation_id, str)
            or not observation_id
            or not isinstance(raw, Mapping)
        ):
            raise ReviewDataError(
                "Review decision entries must be objects keyed by observation ID."
            )
        try:
            outcome = ReviewOutcome(raw["outcome"])
        except (KeyError, ValueError, TypeError):
            raise ReviewDataError(
                f"Invalid review outcome for observation {observation_id!r}."
            ) from None
        updated_at = raw.get("updated_at")
        note = raw.get("note", "")
        corrected_category = raw.get("corrected_category")
        if not isinstance(updated_at, str) or not updated_at:
            raise ReviewDataError(f"Decision {observation_id!r} has no updated_at timestamp.")
        if not isinstance(note, str):
            raise ReviewDataError(f"Decision {observation_id!r} note must be text.")
        if corrected_category is not None and (
            not isinstance(corrected_category, str) or not corrected_category.strip()
        ):
            raise ReviewDataError(
                f"Decision {observation_id!r} corrected_category must be non-empty text or null."
            )
        result[observation_id] = ReviewDecision(
            observation_id=observation_id,
            outcome=outcome,
            updated_at=updated_at,
            note=note,
            corrected_category=corrected_category,
        )
    return result


def load_review_decisions(session: ReviewSession) -> dict[str, ReviewDecision]:
    """Load saved decisions and ensure every decision still targets a review item."""
    decisions = _load_decision_file(review_decisions_path(session.run_directory), session.run_id)
    known_ids = {item.observation_id for item in session.items}
    unknown_ids = set(decisions) - known_ids
    if unknown_ids:
        raise ReviewDataError(
            "Review decisions reference observations absent from this run: "
            + ", ".join(sorted(unknown_ids))
        )
    return decisions


def _persist_decisions(path: Path, run_id: str, decisions: Mapping[str, ReviewDecision]) -> None:
    payload = {
        "schema_version": REVIEW_DECISIONS_SCHEMA_VERSION,
        "run_id": run_id,
        "updated_at": _now(),
        "decisions": {key: _decision_to_dict(value) for key, value in sorted(decisions.items())},
    }
    serialized = json.dumps(payload, indent=2, ensure_ascii=False, allow_nan=False) + "\n"
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=path.parent
    )
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(serialized)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary_name, path)
    finally:
        if os.path.exists(temporary_name):
            os.unlink(temporary_name)


def save_review_decision(
    session: ReviewSession,
    observation_id: str,
    outcome: ReviewOutcome | str,
    *,
    note: str = "",
    corrected_category: str | None = None,
) -> ReviewDecision:
    """Atomically create or replace one human decision without changing Pass 1 data."""
    known_ids = {item.observation_id for item in session.items}
    if observation_id not in known_ids:
        raise ReviewDataError(f"Unknown review observation ID: {observation_id!r}.")
    try:
        normalized_outcome = ReviewOutcome(outcome)
    except ValueError:
        raise ReviewDataError(f"Unsupported review outcome: {outcome!r}.") from None
    if not isinstance(note, str):
        raise ReviewDataError("Review note must be text.")
    if corrected_category is not None and (
        not isinstance(corrected_category, str) or not corrected_category.strip()
    ):
        raise ReviewDataError("Corrected category must be non-empty text or null.")

    path = review_decisions_path(session.run_directory)
    decisions = _load_decision_file(path, session.run_id)
    unknown_ids = set(decisions) - known_ids
    if unknown_ids:
        raise ReviewDataError(
            "Review decisions reference observations absent from this run: "
            + ", ".join(sorted(unknown_ids))
        )
    decision = ReviewDecision(
        observation_id=observation_id,
        outcome=normalized_outcome,
        updated_at=_now(),
        note=note,
        corrected_category=corrected_category,
    )
    decisions[observation_id] = decision
    _persist_decisions(path, session.run_id, decisions)
    return decision


def clear_review_decision(session: ReviewSession, observation_id: str) -> bool:
    """Remove an explicit decision, returning the observation to unreviewed state."""
    known_ids = {item.observation_id for item in session.items}
    if observation_id not in known_ids:
        raise ReviewDataError(f"Unknown review observation ID: {observation_id!r}.")

    path = review_decisions_path(session.run_directory)
    decisions = _load_decision_file(path, session.run_id)
    unknown_ids = set(decisions) - known_ids
    if unknown_ids:
        raise ReviewDataError(
            "Review decisions reference observations absent from this run: "
            + ", ".join(sorted(unknown_ids))
        )
    if observation_id not in decisions:
        return False

    del decisions[observation_id]
    _persist_decisions(path, session.run_id, decisions)
    return True
