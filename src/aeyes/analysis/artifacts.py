from __future__ import annotations

import json
import os
import re
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from enum import StrEnum
from pathlib import Path
from typing import Any

from aeyes.analysis.taxonomy import normalize_category, normalize_subcategory

ARTIFACT_SCHEMA_VERSION = "1.0.0"
WINDOW_FILENAME_RE = re.compile(
    r"^window-(?P<index>\d{6,})-(?P<hours>\d{2,})-(?P<minutes>\d{2})-"
    r"(?P<seconds>\d{2})(?:-f(?P<fraction>\d+))?\.json$"
)


class ArtifactValidationError(ValueError):
    """Raised when a persisted analysis artifact is malformed or inconsistent."""


class ImageAvailability(StrEnum):
    RETAINED = "retained"
    DISCARDED = "discarded"
    UNAVAILABLE = "unavailable"


class ObservationStatus(StrEnum):
    QUALIFYING = "qualifying"
    SUSPICIOUS = "suspicious"
    CONTEXT_ONLY = "context_only"
    CLEAR = "clear"


def _decimal(value: Any, field: str) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, (str, int, float, Decimal)):
        raise ArtifactValidationError(f"{field} must be a decimal-compatible number.")
    try:
        result = Decimal(str(value))
    except (InvalidOperation, ValueError):
        raise ArtifactValidationError(f"{field} must be a valid decimal.") from None
    if not result.is_finite():
        raise ArtifactValidationError(f"{field} must be finite.")
    return result


def _non_empty(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ArtifactValidationError(f"{field} must be a non-empty string.")
    return value


def _integer(value: Any, field: str, minimum: int = 0) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise ArtifactValidationError(f"{field} must be an integer >= {minimum}.")
    return value


def _signed_integer(value: Any, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ArtifactValidationError(f"{field} must be an integer.")
    return value


@dataclass(frozen=True)
class MovieIdentity:
    """Stable identity and source metadata for the movie analyzed."""

    source_path: str
    file_size_bytes: int | None = None
    modified_time_ns: int | None = None
    fingerprint: str | None = None
    duration_seconds: Decimal | None = None

    def __post_init__(self) -> None:
        _non_empty(self.source_path, "Movie source_path")
        if self.file_size_bytes is not None:
            _integer(self.file_size_bytes, "Movie file_size_bytes")
        if self.modified_time_ns is not None:
            _integer(self.modified_time_ns, "Movie modified_time_ns")
        if self.fingerprint is not None:
            _non_empty(self.fingerprint, "Movie fingerprint")
        if self.duration_seconds is not None:
            duration = _decimal(self.duration_seconds, "Movie duration_seconds")
            if duration <= 0:
                raise ArtifactValidationError("Movie duration_seconds must be positive.")
            object.__setattr__(self, "duration_seconds", duration)


@dataclass(frozen=True)
class ProcessingMetadata:
    """Versions and settings needed to interpret or reproduce a processing stage."""

    stage: str
    created_at: str
    model_id: str
    prompt_version: str
    response_schema_version: str
    sampling: Mapping[str, Any]
    preprocessing_version: str
    algorithm_version: str

    def __post_init__(self) -> None:
        for name in (
            "stage",
            "created_at",
            "model_id",
            "prompt_version",
            "response_schema_version",
            "preprocessing_version",
            "algorithm_version",
        ):
            _non_empty(getattr(self, name), f"ProcessingMetadata {name}")
        if not isinstance(self.sampling, Mapping):
            raise ArtifactValidationError("ProcessingMetadata sampling must be an object.")
        # Ensure metadata can be represented as JSON without silently stringifying objects.
        try:
            json.dumps(dict(self.sampling), allow_nan=False)
        except (TypeError, ValueError):
            raise ArtifactValidationError(
                "ProcessingMetadata sampling must contain JSON values."
            ) from None


@dataclass(frozen=True)
class ImageReference:
    """Optional image cache reference plus enough information to attempt re-extraction."""

    image_id: str
    availability: ImageAvailability
    requested_timestamp: Decimal
    actual_timestamp: Decimal
    pts: int
    time_base_numerator: int
    time_base_denominator: int
    width: int
    height: int
    relative_path: str | None = None
    decoder: str = "software"
    preprocessing_version: str = "unknown"

    def __post_init__(self) -> None:
        _non_empty(self.image_id, "ImageReference image_id")
        try:
            status = ImageAvailability(self.availability)
        except ValueError:
            raise ArtifactValidationError("ImageReference availability is invalid.") from None
        object.__setattr__(self, "availability", status)
        for field in ("requested_timestamp", "actual_timestamp"):
            value = _decimal(getattr(self, field), f"ImageReference {field}")
            if value < 0:
                raise ArtifactValidationError(f"ImageReference {field} cannot be negative.")
            object.__setattr__(self, field, value)
        _signed_integer(self.pts, "ImageReference pts")
        _integer(self.width, "ImageReference width", 1)
        _integer(self.height, "ImageReference height", 1)
        _integer(self.time_base_numerator, "ImageReference time_base_numerator", 1)
        _integer(self.time_base_denominator, "ImageReference time_base_denominator", 1)
        _non_empty(self.decoder, "ImageReference decoder")
        _non_empty(self.preprocessing_version, "ImageReference preprocessing_version")
        if self.relative_path is not None:
            _non_empty(self.relative_path, "ImageReference relative_path")
        if status is ImageAvailability.RETAINED and not self.relative_path:
            raise ArtifactValidationError("Retained images require a relative_path.")
        if status is not ImageAvailability.RETAINED and self.relative_path is not None:
            raise ArtifactValidationError("Non-retained images cannot have a relative_path.")


@dataclass(frozen=True)
class FrameObservation:
    """Canonical, image-independent assessment of one sampled movie frame."""

    observation_id: str
    timestamp: Decimal
    pts: int
    time_base_numerator: int
    time_base_denominator: int
    status: ObservationStatus
    reason: str
    source_window_index: int
    source_frame_index: int
    request_round: int
    model_id: str
    category: str | None = None
    subcategory: str | None = None
    confidence: Decimal | None = None
    image: ImageReference | None = None

    def __post_init__(self) -> None:
        _non_empty(self.observation_id, "FrameObservation observation_id")
        timestamp = _decimal(self.timestamp, "FrameObservation timestamp")
        if timestamp < 0:
            raise ArtifactValidationError("FrameObservation timestamp cannot be negative.")
        object.__setattr__(self, "timestamp", timestamp)
        try:
            status = ObservationStatus(self.status)
        except ValueError:
            raise ArtifactValidationError("FrameObservation status is invalid.") from None
        object.__setattr__(self, "status", status)
        _non_empty(self.reason, "FrameObservation reason")
        _signed_integer(self.pts, "FrameObservation pts")
        _integer(self.time_base_numerator, "FrameObservation time_base_numerator", 1)
        _integer(self.time_base_denominator, "FrameObservation time_base_denominator", 1)
        _integer(self.source_window_index, "FrameObservation source_window_index")
        _integer(self.source_frame_index, "FrameObservation source_frame_index")
        _integer(self.request_round, "FrameObservation request_round")
        _non_empty(self.model_id, "FrameObservation model_id")
        if self.category is not None:
            _non_empty(self.category, "FrameObservation category")
            try:
                category = normalize_category(self.category)
            except (TypeError, ValueError) as exc:
                raise ArtifactValidationError(
                    f"FrameObservation category is invalid: {exc}"
                ) from exc
            object.__setattr__(self, "category", category.value)
        if self.subcategory is not None:
            _non_empty(self.subcategory, "FrameObservation subcategory")
            if self.category is None:
                raise ArtifactValidationError("A subcategory requires a category.")
            try:
                subcategory = normalize_subcategory(
                    normalize_category(self.category), self.subcategory
                )
            except (TypeError, ValueError) as exc:
                raise ArtifactValidationError(
                    f"FrameObservation subcategory is invalid: {exc}"
                ) from exc
            object.__setattr__(self, "subcategory", subcategory.value)
        if self.confidence is not None:
            confidence = _decimal(self.confidence, "FrameObservation confidence")
            if not Decimal(0) <= confidence <= Decimal(1):
                raise ArtifactValidationError(
                    "FrameObservation confidence must be between 0 and 1."
                )
            object.__setattr__(self, "confidence", confidence)
        if self.image is not None and not isinstance(self.image, ImageReference):
            raise ArtifactValidationError(
                "FrameObservation image must be an ImageReference or null."
            )


@dataclass(frozen=True)
class ModelInteraction:
    """One complete model exchange, including raw response and parsed interpretation."""

    request_round: int
    request: Mapping[str, Any]
    raw_response: str
    parsed_response: Mapping[str, Any]
    remaining_image_budget: int

    def __post_init__(self) -> None:
        _integer(self.request_round, "ModelInteraction request_round")
        _integer(self.remaining_image_budget, "ModelInteraction remaining_image_budget")
        if not isinstance(self.request, Mapping) or not isinstance(self.parsed_response, Mapping):
            raise ArtifactValidationError(
                "ModelInteraction request and parsed_response must be objects."
            )
        _non_empty(self.raw_response, "ModelInteraction raw_response")
        try:
            json.dumps(dict(self.request), allow_nan=False)
            json.dumps(dict(self.parsed_response), allow_nan=False)
        except (TypeError, ValueError):
            raise ArtifactValidationError(
                "ModelInteraction objects must contain JSON values."
            ) from None


@dataclass(frozen=True)
class WindowArtifact:
    """Self-contained, versioned record of one completed analysis window."""

    run_id: str
    movie: MovieIdentity
    window_index: int
    start_seconds: Decimal
    end_seconds: Decimal
    processing: ProcessingMetadata
    interactions: tuple[ModelInteraction, ...]
    observations: tuple[FrameObservation, ...]
    schema_version: str = ARTIFACT_SCHEMA_VERSION

    def __post_init__(self) -> None:
        _non_empty(self.run_id, "WindowArtifact run_id")
        _non_empty(self.schema_version, "WindowArtifact schema_version")
        if self.schema_version != ARTIFACT_SCHEMA_VERSION:
            raise ArtifactValidationError(
                f"Unsupported artifact schema version: {self.schema_version!r}."
            )
        _integer(self.window_index, "WindowArtifact window_index")
        start = _decimal(self.start_seconds, "WindowArtifact start_seconds")
        end = _decimal(self.end_seconds, "WindowArtifact end_seconds")
        if start < 0 or end <= start:
            raise ArtifactValidationError(
                "WindowArtifact requires 0 <= start_seconds < end_seconds."
            )
        object.__setattr__(self, "start_seconds", start)
        object.__setattr__(self, "end_seconds", end)
        if not isinstance(self.movie, MovieIdentity):
            raise ArtifactValidationError("WindowArtifact movie must be MovieIdentity.")
        if not isinstance(self.processing, ProcessingMetadata):
            raise ArtifactValidationError("WindowArtifact processing must be ProcessingMetadata.")
        if not isinstance(self.interactions, tuple) or not all(
            isinstance(item, ModelInteraction) for item in self.interactions
        ):
            raise ArtifactValidationError(
                "WindowArtifact interactions must be a tuple of ModelInteraction."
            )
        if not isinstance(self.observations, tuple) or not all(
            isinstance(item, FrameObservation) for item in self.observations
        ):
            raise ArtifactValidationError(
                "WindowArtifact observations must be a tuple of FrameObservation."
            )
        for observation in self.observations:
            if not start <= observation.timestamp < end:
                raise ArtifactValidationError(
                    "Observation timestamp must fall inside its source window."
                )
            if observation.source_window_index != self.window_index:
                raise ArtifactValidationError(
                    "Observation source_window_index must match its window artifact."
                )


def window_artifact_filename(window_index: int, start_seconds: Decimal) -> str:
    """Return a sortable index + human-readable HH-MM-SS filename.

    Fractional seconds are appended losslessly as '-f<digits>' only when needed.
    The index is the primary identity and prevents collisions between windows.
    """
    _integer(window_index, "window_index")
    timestamp = _decimal(start_seconds, "start_seconds")
    if timestamp < 0:
        raise ArtifactValidationError("start_seconds cannot be negative.")
    whole_seconds = int(timestamp)
    hours, remainder = divmod(whole_seconds, 3600)
    minutes, seconds = divmod(remainder, 60)
    fraction = timestamp - whole_seconds
    suffix = ""
    if fraction:
        digits = format(fraction, "f").split(".", 1)[1].rstrip("0")
        suffix = f"-f{digits}"
    return f"window-{window_index:06d}-{hours:02d}-{minutes:02d}-{seconds:02d}{suffix}.json"


def _decimal_string(value: Decimal) -> str:
    return format(value, "f")


def artifact_to_dict(artifact: WindowArtifact) -> dict[str, Any]:
    """Convert an artifact to JSON-compatible data with exact decimals as strings."""

    def image_dict(image: ImageReference | None) -> dict[str, Any] | None:
        if image is None:
            return None
        return {
            "image_id": image.image_id,
            "availability": image.availability.value,
            "requested_timestamp": _decimal_string(image.requested_timestamp),
            "actual_timestamp": _decimal_string(image.actual_timestamp),
            "pts": image.pts,
            "time_base_numerator": image.time_base_numerator,
            "time_base_denominator": image.time_base_denominator,
            "width": image.width,
            "height": image.height,
            "relative_path": image.relative_path,
            "decoder": image.decoder,
            "preprocessing_version": image.preprocessing_version,
        }

    return {
        "schema_version": artifact.schema_version,
        "run_id": artifact.run_id,
        "movie": {
            "source_path": artifact.movie.source_path,
            "file_size_bytes": artifact.movie.file_size_bytes,
            "modified_time_ns": artifact.movie.modified_time_ns,
            "fingerprint": artifact.movie.fingerprint,
            "duration_seconds": (
                _decimal_string(artifact.movie.duration_seconds)
                if artifact.movie.duration_seconds is not None
                else None
            ),
        },
        "window": {
            "index": artifact.window_index,
            "start_seconds": _decimal_string(artifact.start_seconds),
            "end_seconds": _decimal_string(artifact.end_seconds),
        },
        "processing": {
            "stage": artifact.processing.stage,
            "created_at": artifact.processing.created_at,
            "model_id": artifact.processing.model_id,
            "prompt_version": artifact.processing.prompt_version,
            "response_schema_version": artifact.processing.response_schema_version,
            "sampling": dict(artifact.processing.sampling),
            "preprocessing_version": artifact.processing.preprocessing_version,
            "algorithm_version": artifact.processing.algorithm_version,
        },
        "interactions": [
            {
                "request_round": item.request_round,
                "request": dict(item.request),
                "raw_response": item.raw_response,
                "parsed_response": dict(item.parsed_response),
                "remaining_image_budget": item.remaining_image_budget,
            }
            for item in artifact.interactions
        ],
        "observations": [
            {
                "observation_id": item.observation_id,
                "timestamp": _decimal_string(item.timestamp),
                "pts": item.pts,
                "time_base_numerator": item.time_base_numerator,
                "time_base_denominator": item.time_base_denominator,
                "status": item.status.value,
                "reason": item.reason,
                "source_window_index": item.source_window_index,
                "source_frame_index": item.source_frame_index,
                "request_round": item.request_round,
                "model_id": item.model_id,
                "category": item.category,
                "subcategory": item.subcategory,
                "confidence": _decimal_string(item.confidence)
                if item.confidence is not None
                else None,
                "image": image_dict(item.image),
            }
            for item in artifact.observations
        ],
    }


def artifact_from_dict(data: Mapping[str, Any]) -> WindowArtifact:
    """Validate and reconstruct a WindowArtifact from decoded JSON data."""
    try:
        if not isinstance(data, Mapping):
            raise ArtifactValidationError("Artifact root must be an object.")
        movie_data = data["movie"]
        window_data = data["window"]
        processing_data = data["processing"]
        if not all(
            isinstance(value, Mapping) for value in (movie_data, window_data, processing_data)
        ):
            raise ArtifactValidationError("movie, window, and processing must be objects.")
        movie = MovieIdentity(
            source_path=movie_data["source_path"],
            file_size_bytes=movie_data.get("file_size_bytes"),
            modified_time_ns=movie_data.get("modified_time_ns"),
            fingerprint=movie_data.get("fingerprint"),
            duration_seconds=(
                _decimal(movie_data["duration_seconds"], "movie.duration_seconds")
                if movie_data.get("duration_seconds") is not None
                else None
            ),
        )
        processing = ProcessingMetadata(**processing_data)
        interactions = tuple(ModelInteraction(**item) for item in data["interactions"])
        observations = []
        for item in data["observations"]:
            image_data = item.get("image")
            image = ImageReference(**image_data) if image_data is not None else None
            observations.append(
                FrameObservation(
                    observation_id=item["observation_id"],
                    timestamp=_decimal(item["timestamp"], "observation.timestamp"),
                    pts=item["pts"],
                    time_base_numerator=item["time_base_numerator"],
                    time_base_denominator=item["time_base_denominator"],
                    status=item["status"],
                    reason=item["reason"],
                    source_window_index=item["source_window_index"],
                    source_frame_index=item["source_frame_index"],
                    request_round=item["request_round"],
                    model_id=item["model_id"],
                    category=item.get("category"),
                    subcategory=item.get("subcategory"),
                    confidence=(
                        _decimal(item["confidence"], "observation.confidence")
                        if item.get("confidence") is not None
                        else None
                    ),
                    image=image,
                )
            )
        return WindowArtifact(
            schema_version=data["schema_version"],
            run_id=data["run_id"],
            movie=movie,
            window_index=window_data["index"],
            start_seconds=_decimal(window_data["start_seconds"], "window.start_seconds"),
            end_seconds=_decimal(window_data["end_seconds"], "window.end_seconds"),
            processing=processing,
            interactions=interactions,
            observations=tuple(observations),
        )
    except ArtifactValidationError:
        raise
    except (KeyError, TypeError, ValueError) as exc:
        raise ArtifactValidationError(f"Malformed window artifact: {exc}") from exc


def write_window_artifact(directory: str | Path, artifact: WindowArtifact) -> Path:
    """Write a validated artifact idempotently without mutating completed records."""
    target_dir = Path(directory)
    target_dir.mkdir(parents=True, exist_ok=True)
    path = target_dir / window_artifact_filename(artifact.window_index, artifact.start_seconds)
    payload = json.dumps(artifact_to_dict(artifact), indent=2, ensure_ascii=False, allow_nan=False)
    serialized = payload + "\n"
    if path.exists():
        existing = path.read_text(encoding="utf-8")
        if existing != serialized:
            raise FileExistsError(
                f"Refusing to overwrite immutable window artifact with different content: {path}"
            )
        return path
    # Write beside the destination, flush it to stable storage, then publish
    # it atomically. A crash can leave a temporary file, but never a partial
    # artifact at the canonical path.
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=target_dir
    )
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(serialized)
            stream.flush()
            os.fsync(stream.fileno())
        if path.exists():
            existing = path.read_text(encoding="utf-8")
            if existing != serialized:
                raise FileExistsError(
                    f"Refusing to overwrite immutable window artifact with different content: {path}"
                )
        else:
            # Hard-link publication is atomic and fails rather than replacing a
            # concurrently-created immutable artifact.
            try:
                os.link(temporary_name, path)
            except FileExistsError:
                existing = path.read_text(encoding="utf-8")
                if existing != serialized:
                    raise FileExistsError(
                        f"Refusing to overwrite immutable window artifact with different content: {path}"
                    )
    finally:
        if os.path.exists(temporary_name):
            os.unlink(temporary_name)
    return path


def read_window_artifact(path: str | Path) -> WindowArtifact:
    """Read and validate a persisted window artifact."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ArtifactValidationError(f"Unable to read window artifact: {exc}") from exc
    return artifact_from_dict(data)
