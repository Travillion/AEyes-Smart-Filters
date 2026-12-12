from __future__ import annotations

import hashlib
import json
import os
import tempfile
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from decimal import Decimal, InvalidOperation
from pathlib import Path

from PIL import Image

from aeyes.analysis.movie_run_manifest import read_movie_run_manifest
from aeyes.analysis.pass1_artifacts_v3 import read_pass1_v3_window_artifact
from aeyes.analysis.review import ReviewDataError
from aeyes.video.sampler import iter_frames_at_timestamps


@dataclass(frozen=True)
class Pass1V3ReviewItem:
    """One positive category assessment for one target frame in a v3 window."""

    observation_id: str
    timestamp: Decimal
    status: str
    category: str
    reason: str
    model_id: str
    window_index: int
    frame_index: int
    frame_sequence_index: int
    window_start: Decimal
    window_end: Decimal
    artifact_path: str
    evidence_path: Path
    frame_metadata: Mapping[str, object]
    subcategory: str | None = None
    confidence: Decimal | None = None
    request_round: int | None = None


@dataclass(frozen=True)
class Pass1V3ReviewSession:
    """Review view over validated, completed Pass 1 v3 window artifacts."""

    run_directory: Path
    run_id: str
    run_status: str
    movie_path: str
    movie_duration: Decimal | None
    items: tuple[Pass1V3ReviewItem, ...]
    completed_window_count: int
    total_window_count: int
    completed_window_indices: frozenset[int]
    analyzed_frames: tuple[tuple[Decimal, int, int, int], ...]


def _safe_child(root: Path, relative: str) -> Path:
    candidate = (root / relative).resolve()
    try:
        candidate.relative_to(root.resolve())
    except ValueError:
        raise ReviewDataError("Pass 1 v3 review evidence path escapes the run directory.") from None
    return candidate


def _artifact_relative_path(window_record: Mapping[str, object]) -> str:
    value = window_record.get("artifact")
    if not isinstance(value, str) or not value.strip():
        raise ReviewDataError("Completed Pass 1 v3 window has no artifact path.")
    return value



def pass1_v3_evidence_relative_path(window_index: int, frame_id: str) -> str:
    """Return the stable review/evidence path for one assessed target frame."""
    evidence_key = hashlib.sha256(f"{window_index}".encode()).hexdigest()[:12]
    frame_key = f"{window_index}:{frame_id}"
    frame_hash = hashlib.sha256(frame_key.encode("utf-8")).hexdigest()[:16]
    return f"review/evidence/window-{evidence_key}-{frame_hash}.png"


def persist_pass1_v3_window_evidence(
    output_directory: str | Path,
    artifact,
    frames_by_id: Mapping[str, object],
) -> tuple[Path, ...]:
    """Persist flagged target frames from the decoded RGB arrays used for inference.

    This runs before the window artifact is published, so the orchestrator cannot
    mark the window completed until every required evidence image is durable.
    Frames with no category assessments are clear and are intentionally omitted.
    """
    root = Path(output_directory)
    submitted = {
        frame["frame_id"]: frame
        for frame in artifact.submitted_frames
        if frame.get("role") == "target" and isinstance(frame.get("frame_id"), str)
    }
    written = []
    for assessment in artifact.frame_assessments:
        frame_id = assessment["frame_id"]
        categories = assessment["category_assessments"]
        if not categories:
            continue
        metadata = submitted.get(frame_id)
        frame = frames_by_id.get(frame_id)
        if metadata is None or frame is None:
            raise ReviewDataError(
                f"Cannot persist evidence for unknown target frame {frame_id!r}."
            )
        time_base = frame.time_base
        if (
            frame.index != metadata["source_frame_index"]
            or frame.timestamp != Decimal(str(metadata["actual_timestamp"]))
            or frame.pts != metadata["pts"]
            or time_base.numerator != metadata["time_base_numerator"]
            or time_base.denominator != metadata["time_base_denominator"]
            or frame.width != metadata["width"]
            or frame.height != metadata["height"]
        ):
            raise ReviewDataError(
                "Decoded evidence frame does not match the validated artifact metadata."
            )
        target = root / pass1_v3_evidence_relative_path(artifact.window_index, frame_id)
        if not target.is_file():
            _write_evidence_image(target, frame.image)
        written.append(target)
    return tuple(written)

def load_review_session_v3(
    run_directory: str | Path,
    *,
    manifest: Mapping[str, object] | None = None,
    previous_session: Pass1V3ReviewSession | None = None,
) -> Pass1V3ReviewSession:
    """Load newly completed v3 windows, reusing already validated items on refresh."""
    root = Path(run_directory).expanduser().resolve()
    if manifest is None:
        try:
            manifest = read_movie_run_manifest(root / "run-manifest.json")
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            raise ReviewDataError(f"Unable to read Pass 1 v3 run manifest: {exc}") from exc

    run_id = manifest.get("run_id")
    movie = manifest.get("movie")
    windows = manifest.get("windows")
    processing = manifest.get("processing")
    if not isinstance(run_id, str) or not run_id:
        raise ReviewDataError("Pass 1 v3 manifest is missing a valid run_id.")
    if not isinstance(movie, Mapping) or not isinstance(movie.get("source_path"), str):
        raise ReviewDataError("Pass 1 v3 manifest is missing movie identity.")
    if not isinstance(windows, list):
        raise ReviewDataError("Pass 1 v3 manifest windows must be a list.")
    if not isinstance(processing, Mapping) or processing.get("stage") != "pass1":
        raise ReviewDataError("Review interface requires a Pass 1 v3 manifest.")

    reuse = (
        previous_session is not None
        and previous_session.run_id == run_id
        and previous_session.run_directory == root
    )
    items = list(previous_session.items) if reuse else []
    completed_indexes = set(previous_session.completed_window_indices) if reuse else set()
    analyzed_frames = list(previous_session.analyzed_frames) if reuse else []
    seen_ids = {item.observation_id for item in items}

    for window_record in windows:
        if not isinstance(window_record, Mapping):
            raise ReviewDataError("Pass 1 v3 manifest contains a malformed window record.")
        if window_record.get("status") != "completed":
            continue
        window_index = window_record.get("index")
        if isinstance(window_index, bool) or not isinstance(window_index, int) or window_index < 0:
            raise ReviewDataError("Pass 1 v3 manifest contains an invalid window index.")
        if window_index in completed_indexes:
            continue

        artifact_relative = _artifact_relative_path(window_record)
        artifact_path = _safe_child(root, artifact_relative)
        try:
            artifact = read_pass1_v3_window_artifact(artifact_path)
        except (OSError, ValueError) as exc:
            raise ReviewDataError(
                f"Unable to validate completed Pass 1 v3 artifact {artifact_relative!r}: {exc}"
            ) from exc

        try:
            expected_start = Decimal(str(window_record.get("start_seconds")))
            expected_end = Decimal(str(window_record.get("end_seconds")))
        except InvalidOperation:
            raise ReviewDataError(
                f"Pass 1 v3 manifest window {window_index} has invalid time bounds."
            ) from None
        if (
            artifact.run_id != run_id
            or artifact.window_index != window_index
            or artifact.start_seconds != expected_start
            or artifact.end_seconds != expected_end
            or artifact.movie.source_path != movie["source_path"]
        ):
            raise ReviewDataError(
                f"Pass 1 v3 artifact {artifact_relative!r} does not match its manifest entry."
            )

        target_frames = {
            frame["frame_id"]: frame
            for frame in artifact.submitted_frames
            if frame.get("role") == "target" and isinstance(frame.get("frame_id"), str)
        }
        evidence_key = hashlib.sha256(f"{window_index}".encode()).hexdigest()[:12]
        for frame in target_frames.values():
            analyzed_frames.append(
                (
                    Decimal(str(frame["actual_timestamp"])),
                    frame["pts"],
                    frame["time_base_numerator"],
                    frame["time_base_denominator"],
                )
            )

        for frame_assessment in artifact.frame_assessments:
            frame_id = frame_assessment["frame_id"]
            frame = target_frames.get(frame_id)
            if frame is None:
                raise ReviewDataError(
                    f"Pass 1 v3 artifact {artifact_relative!r} has assessment "
                    f"for unknown target frame {frame_id!r}."
                )
            timestamp = Decimal(str(frame_assessment["timestamp"]))
            frame_key = f"{window_index}:{frame_id}"
            frame_hash = hashlib.sha256(frame_key.encode("utf-8")).hexdigest()[:16]
            evidence_path = _safe_child(
                root,
                pass1_v3_evidence_relative_path(window_index, frame_id),
            )
            for category_assessment in frame_assessment["category_assessments"]:
                category = category_assessment["category"]
                observation_id = f"v3:{window_index}:{frame_id}:{category}"
                if observation_id in seen_ids:
                    raise ReviewDataError(
                        f"Duplicate Pass 1 v3 review item ID: {observation_id!r}."
                    )
                seen_ids.add(observation_id)
                items.append(
                    Pass1V3ReviewItem(
                        observation_id=observation_id,
                        timestamp=timestamp,
                        status=category_assessment["assessment"],
                        category=category,
                        reason=category_assessment["reason"],
                        model_id=artifact.processing.model_id,
                        window_index=window_index,
                        frame_index=frame["source_frame_index"],
                        frame_sequence_index=-1,
                        window_start=artifact.start_seconds,
                        window_end=artifact.end_seconds,
                        artifact_path=artifact_relative.replace("\\", "/"),
                        evidence_path=evidence_path,
                        frame_metadata=frame,
                    )
                )
        completed_indexes.add(window_index)

    unique_frames = {}
    for timestamp, pts, time_base_numerator, time_base_denominator in analyzed_frames:
        identity = (pts, time_base_numerator, time_base_denominator)
        unique_frames.setdefault(identity, timestamp)
    ordered_frames = sorted(
        unique_frames.items(),
        key=lambda entry: (entry[1], entry[0]),
    )
    sequence_indices = {identity: index for index, (identity, _) in enumerate(ordered_frames)}
    items = [
        replace(
            item,
            frame_sequence_index=sequence_indices[
                (
                    item.frame_metadata["pts"],
                    item.frame_metadata["time_base_numerator"],
                    item.frame_metadata["time_base_denominator"],
                )
            ],
        )
        for item in items
    ]
    items.sort(
        key=lambda item: (
            item.timestamp,
            item.window_index,
            item.frame_index,
            item.category,
            item.observation_id,
        )
    )
    duration_raw = movie.get("duration_seconds")
    duration = Decimal(str(duration_raw)) if duration_raw is not None else None
    return Pass1V3ReviewSession(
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
        completed_window_indices=frozenset(completed_indexes),
        analyzed_frames=tuple(analyzed_frames),
    )


def _write_evidence_image(target: Path, image) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{target.stem}.", suffix=".png", dir=target.parent
    )
    os.close(descriptor)
    try:
        Image.fromarray(image).save(temporary_name, format="PNG")
        with open(temporary_name, "rb+") as stream:
            os.fsync(stream.fileno())
        os.replace(temporary_name, target)
    finally:
        if os.path.exists(temporary_name):
            os.unlink(temporary_name)


def rebuild_review_evidence_v3_batch(
    session: Pass1V3ReviewSession,
    observation_ids: tuple[str, ...] | list[str],
    *,
    progress_callback: Callable[[Decimal, int, int], None] | None = None,
) -> dict[str, Path]:
    """Rebuild missing v3 snapshots with one ordered decode of the source movie."""
    items_by_id = {item.observation_id: item for item in session.items}
    selected_items = []
    for observation_id in observation_ids:
        item = items_by_id.get(observation_id)
        if item is None:
            raise ReviewDataError(f"Unknown review observation ID: {observation_id!r}.")
        selected_items.append(item)

    result = {item.observation_id: item.evidence_path for item in selected_items}
    missing_by_timestamp = {}
    seen_paths = set()
    for item in selected_items:
        target = item.evidence_path
        if target.is_file() or target in seen_paths:
            continue
        seen_paths.add(target)
        missing_by_timestamp.setdefault(item.timestamp, []).append(item)

    if not missing_by_timestamp:
        return result

    source = Path(session.movie_path).expanduser().resolve()
    if not source.is_file():
        raise ReviewDataError(f"Original movie is unavailable: {source}")
    try:
        manifest = read_movie_run_manifest(session.run_directory / "run-manifest.json")
    except (OSError, ValueError) as exc:
        raise ReviewDataError(f"Unable to verify original movie identity: {exc}") from exc
    movie_data = manifest.get("movie")
    if not isinstance(movie_data, Mapping):
        raise ReviewDataError("Run manifest is missing movie identity.")
    stat = source.stat()
    if (
        movie_data.get("source_path") != str(source)
        or movie_data.get("file_size_bytes") != stat.st_size
        or movie_data.get("modified_time_ns") != stat.st_mtime_ns
    ):
        raise ReviewDataError(
            "The original movie no longer matches the file used for this Pass 1 run. "
            "Snapshot reconstruction was stopped to avoid using the wrong source."
        )

    timestamps = tuple(sorted(missing_by_timestamp))
    frames = iter(iter_frames_at_timestamps(source, timestamps, decoder="software"))
    for timestamp_index, timestamp in enumerate(timestamps, start=1):
        try:
            frame = next(frames)
        except StopIteration:
            raise ReviewDataError(
                "Frame extraction did not return every requested evidence frame."
            ) from None
        except (OSError, RuntimeError, ValueError) as exc:
            raise ReviewDataError(f"Unable to extract original evidence frames: {exc}") from exc
        targets_written = set()
        for item in missing_by_timestamp[timestamp]:
            metadata = item.frame_metadata
            if (
                frame.timestamp != item.timestamp
                or frame.pts != metadata.get("pts")
                or frame.time_base.numerator != metadata.get("time_base_numerator")
                or frame.time_base.denominator != metadata.get("time_base_denominator")
                or frame.width != metadata.get("width")
                or frame.height != metadata.get("height")
            ):
                raise ReviewDataError(
                    "The extracted frame does not match the recorded PTS/time-base identity. "
                    "The snapshot was not written."
                )
            target = item.evidence_path
            if target not in targets_written and not target.is_file():
                _write_evidence_image(target, frame.image)
                targets_written.add(target)
        if progress_callback is not None:
            progress_callback(timestamp, timestamp_index, len(timestamps))

    try:
        next(frames)
    except StopIteration:
        pass
    else:
        raise ReviewDataError("Frame extraction returned more frames than requested.")

    return result


def rebuild_review_evidence_v3(
    session: Pass1V3ReviewSession,
    observation_id: str,
) -> Path:
    """Recreate one v3 evidence image from the verified original source frame."""
    return rebuild_review_evidence_v3_batch(session, (observation_id,))[observation_id]
