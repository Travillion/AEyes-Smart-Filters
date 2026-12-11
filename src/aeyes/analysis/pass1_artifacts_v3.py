from __future__ import annotations

import json
import os
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from aeyes.analysis.artifacts import (
    MovieIdentity,
    ProcessingMetadata,
    window_artifact_filename,
)
from aeyes.analysis.ollama_pass1_v3 import Pass1V3AnalyzerResult
from aeyes.analysis.pass1_assessment_v3 import (
    MAX_ASSESSMENT_REASON_LENGTH,
    AssessmentValue,
)
from aeyes.analysis.pass1_evidence_v3 import Pass1V3AssessmentEvidence
from aeyes.analysis.pass1_manifest_v3 import ManifestFrameRole
from aeyes.analysis.taxonomy import FindingCategory
from aeyes.analysis.windows import AnalysisWindow

PASS1_V3_WINDOW_ARTIFACT_SCHEMA_VERSION = "pass1-v3-window-1.0.0"


def _decimal(value: Any, field: str) -> Decimal:
    if isinstance(value, bool):
        raise ValueError(  # noqa: TRY004 - invalid serialized numeric value
            f"{field} must be a finite decimal."
        )
    try:
        result = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        raise ValueError(f"{field} must be a finite decimal.") from None
    if not result.is_finite():
        raise ValueError(f"{field} must be a finite decimal.")
    return result


def _frame_metadata(frame: Any) -> dict[str, Any]:
    from fractions import Fraction

    time_base = Fraction(frame.time_base)
    return {
        "source_frame_index": frame.index,
        "requested_timestamp": str(frame.requested_timestamp),
        "actual_timestamp": str(frame.timestamp),
        "pts": frame.pts,
        "time_base_numerator": time_base.numerator,
        "time_base_denominator": time_base.denominator,
        "width": frame.width,
        "height": frame.height,
    }


@dataclass(frozen=True)
class Pass1V3WindowArtifact:
    """Durable, self-contained record of one validated v3 window assessment."""

    run_id: str
    movie: MovieIdentity
    window_index: int
    start_seconds: Decimal
    end_seconds: Decimal
    processing: ProcessingMetadata
    input_manifest: Mapping[str, Any]
    submitted_frames: tuple[Mapping[str, Any], ...]
    raw_response: str
    frame_assessments: tuple[Mapping[str, Any], ...]
    attempt_number: int = 1
    schema_version: str = PASS1_V3_WINDOW_ARTIFACT_SCHEMA_VERSION

    def __post_init__(self) -> None:
        if not isinstance(self.run_id, str) or not self.run_id.strip():
            raise ValueError("Pass 1 v3 artifact run_id cannot be empty.")
        if self.schema_version != PASS1_V3_WINDOW_ARTIFACT_SCHEMA_VERSION:
            raise ValueError(f"Unsupported Pass 1 v3 artifact schema: {self.schema_version!r}.")
        if (
            isinstance(self.window_index, bool)
            or not isinstance(self.window_index, int)
            or self.window_index < 0
        ):
            raise ValueError("Pass 1 v3 artifact window_index must be a non-negative integer.")
        start = _decimal(self.start_seconds, "start_seconds")
        end = _decimal(self.end_seconds, "end_seconds")
        if start < 0 or end <= start:
            raise ValueError("Pass 1 v3 artifact requires 0 <= start_seconds < end_seconds.")
        object.__setattr__(self, "start_seconds", start)
        object.__setattr__(self, "end_seconds", end)
        if not isinstance(self.movie, MovieIdentity) or not isinstance(
            self.processing, ProcessingMetadata
        ):
            raise TypeError("Pass 1 v3 artifact requires MovieIdentity and ProcessingMetadata.")
        if self.processing.stage != "pass1":
            raise ValueError("Pass 1 v3 artifact processing stage must be 'pass1'.")
        if (
            isinstance(self.attempt_number, bool)
            or not isinstance(self.attempt_number, int)
            or self.attempt_number < 1
        ):
            raise ValueError("Pass 1 v3 artifact attempt_number must be a positive integer.")
        if not isinstance(self.input_manifest, Mapping):
            raise TypeError("input_manifest must be an object.")
        if not isinstance(self.submitted_frames, tuple) or not self.submitted_frames:
            raise ValueError("submitted_frames must be a non-empty tuple.")
        if not isinstance(self.raw_response, str) or not self.raw_response.strip():
            raise ValueError("raw_response must be a non-empty string.")
        if not isinstance(self.frame_assessments, tuple) or not self.frame_assessments:
            raise ValueError("frame_assessments must retain every target frame.")
        try:
            json.dumps(self.to_dict(), ensure_ascii=False, allow_nan=False)
        except (TypeError, ValueError):
            raise ValueError("Pass 1 v3 artifact contains non-JSON data.") from None
        self._validate_manifest_coverage()

    def _validate_manifest_coverage(self) -> None:
        if set(self.input_manifest) != {"images"}:
            raise ValueError("input_manifest must contain only the images list.")
        images = self.input_manifest.get("images")
        if not isinstance(images, list) or len(images) != len(self.submitted_frames):
            raise ValueError("input_manifest images must align with submitted_frames.")
        target_ids = []
        target_frame_metadata = {}
        for image, frame in zip(images, self.submitted_frames, strict=True):
            if not isinstance(image, Mapping) or not isinstance(frame, Mapping):
                raise ValueError(  # noqa: TRY004 - malformed persisted artifact structure
                    "Manifest entries and submitted frame metadata must be objects."
                )
            if image.get("role") != frame.get("role") or image.get("frame_id") != frame.get(
                "frame_id"
            ):
                raise ValueError("Submitted frame metadata does not match input_manifest order.")
            if image.get("role") == ManifestFrameRole.TARGET.value:
                frame_id = image.get("frame_id")
                if not isinstance(frame_id, str) or not frame_id:
                    raise ValueError("Target manifest entries require frame IDs.")
                target_ids.append(frame_id)
                target_frame_metadata[frame_id] = frame
            elif (
                image.get("role") != ManifestFrameRole.CONTEXT.value
                or image.get("frame_id") is not None
            ):
                raise ValueError("Input manifest contains an invalid context entry.")
        if len(set(target_ids)) != len(target_ids):
            raise ValueError("Input manifest target frame IDs must be unique.")
        assessment_ids = [
            item.get("frame_id") if isinstance(item, Mapping) else None
            for item in self.frame_assessments
        ]
        if assessment_ids != target_ids:
            raise ValueError(
                "Frame assessments must cover target IDs exactly and in manifest order."
            )

        for frame in self.submitted_frames:
            required_frame_fields = {
                "role",
                "frame_id",
                "source_frame_index",
                "requested_timestamp",
                "actual_timestamp",
                "pts",
                "time_base_numerator",
                "time_base_denominator",
                "width",
                "height",
            }
            if set(frame) != required_frame_fields:
                raise ValueError("Submitted frame metadata has an invalid field set.")
            for field in (
                "source_frame_index",
                "time_base_numerator",
                "time_base_denominator",
                "width",
                "height",
            ):
                value = frame[field]
                if (
                    isinstance(value, bool)
                    or not isinstance(value, int)
                    or value < (1 if field != "source_frame_index" else 0)
                ):
                    raise ValueError(f"Submitted frame {field} is invalid.")
            if isinstance(frame["pts"], bool) or not isinstance(frame["pts"], int):
                raise ValueError(  # noqa: TRY004 - malformed persisted frame metadata
                    "Submitted frame PTS must be an integer."
                )
            for field in ("requested_timestamp", "actual_timestamp"):
                timestamp = _decimal(frame[field], f"submitted frame {field}")
                if timestamp < 0 or not self.start_seconds <= timestamp < self.end_seconds:
                    raise ValueError(f"Submitted frame {field} must be inside its source window.")

        for assessment in self.frame_assessments:
            if not isinstance(assessment, Mapping) or set(assessment) != {
                "frame_id",
                "source_frame_index",
                "timestamp",
                "category_assessments",
            }:
                raise ValueError("Frame assessment has an invalid field set.")
            source_index = assessment["source_frame_index"]
            if (
                isinstance(source_index, bool)
                or not isinstance(source_index, int)
                or source_index < 0
            ):
                raise ValueError("Frame assessment source_frame_index is invalid.")
            assessment_timestamp = _decimal(assessment["timestamp"], "assessment timestamp")
            if assessment_timestamp < 0:
                raise ValueError("Frame assessment timestamp cannot be negative.")
            source_frame = target_frame_metadata[assessment["frame_id"]]
            if source_index != source_frame[
                "source_frame_index"
            ] or assessment_timestamp != _decimal(
                source_frame["actual_timestamp"], "submitted frame actual_timestamp"
            ):
                raise ValueError(
                    "Frame assessment evidence does not match its submitted target frame."
                )
            categories = assessment["category_assessments"]
            if not isinstance(categories, list):
                raise ValueError(  # noqa: TRY004 - malformed persisted assessment structure
                    "category_assessments must be a list."
                )
            seen_categories = set()
            for category in categories:
                if not isinstance(category, Mapping) or set(category) != {
                    "category",
                    "assessment",
                    "reason",
                }:
                    raise ValueError("Category assessment has an invalid field set.")
                try:
                    category_value = FindingCategory(category["category"])
                    AssessmentValue(category["assessment"])
                except (TypeError, ValueError):
                    raise ValueError("Category assessment has an unsupported value.") from None
                if category_value in seen_categories:
                    raise ValueError("Frame assessment repeats a category.")
                seen_categories.add(category_value)
                reason = category["reason"]
                if (
                    not isinstance(reason, str)
                    or not reason.strip()
                    or len(reason) > MAX_ASSESSMENT_REASON_LENGTH
                ):
                    raise ValueError("Category assessment reason is invalid.")

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "run_id": self.run_id,
            "movie": {
                "source_path": self.movie.source_path,
                "file_size_bytes": self.movie.file_size_bytes,
                "modified_time_ns": self.movie.modified_time_ns,
                "fingerprint": self.movie.fingerprint,
                "duration_seconds": (
                    str(self.movie.duration_seconds)
                    if self.movie.duration_seconds is not None
                    else None
                ),
            },
            "window": {
                "index": self.window_index,
                "start_seconds": str(self.start_seconds),
                "end_seconds": str(self.end_seconds),
            },
            "attempt_number": self.attempt_number,
            "processing": {
                "stage": self.processing.stage,
                "created_at": self.processing.created_at,
                "model_id": self.processing.model_id,
                "prompt_version": self.processing.prompt_version,
                "response_schema_version": self.processing.response_schema_version,
                "sampling": dict(self.processing.sampling),
                "preprocessing_version": self.processing.preprocessing_version,
                "algorithm_version": self.processing.algorithm_version,
            },
            "input_manifest": dict(self.input_manifest),
            "submitted_frames": [dict(item) for item in self.submitted_frames],
            "raw_response": self.raw_response,
            "frame_assessments": [dict(item) for item in self.frame_assessments],
        }


def build_pass1_v3_window_artifact(
    result: Pass1V3AnalyzerResult,
    evidence: Pass1V3AssessmentEvidence,
    *,
    run_id: str,
    movie: MovieIdentity,
    window: AnalysisWindow,
    processing: ProcessingMetadata,
    attempt_number: int = 1,
) -> Pass1V3WindowArtifact:
    """Build the durable v3 artifact without translating assessments into v2 findings."""
    if not isinstance(result, Pass1V3AnalyzerResult):
        raise TypeError("result must be a Pass1V3AnalyzerResult.")
    if not isinstance(evidence, Pass1V3AssessmentEvidence):
        raise TypeError("evidence must be a Pass1V3AssessmentEvidence.")
    if evidence.manifest is not result.manifest:
        raise ValueError(
            "Resolved evidence must retain the analyzer result's exact request manifest."
        )
    if len(result.manifest.entries) != len(window.frames) or any(
        entry.frame is not frame
        for entry, frame in zip(result.manifest.entries, window.frames, strict=True)
    ):
        raise ValueError(
            "Analyzer result manifest must match the exact supplied window frame sequence."
        )

    submitted_frames = tuple(
        {
            "role": entry.role.value,
            "frame_id": entry.frame_id,
            **_frame_metadata(entry.frame),
        }
        for entry in result.manifest.entries
    )
    frame_assessments = tuple(
        {
            "frame_id": item.frame_id,
            "source_frame_index": item.evidence_frame.sample_index,
            "timestamp": str(item.evidence_frame.timestamp),
            "category_assessments": [
                {
                    "category": assessment.category.value,
                    "assessment": assessment.assessment.value,
                    "reason": assessment.reason,
                }
                for assessment in item.category_assessments
            ],
        }
        for item in evidence.frame_assessments
    )
    return Pass1V3WindowArtifact(
        run_id=run_id,
        movie=movie,
        window_index=window.index,
        start_seconds=window.start,
        end_seconds=window.end,
        processing=processing,
        input_manifest=result.manifest.to_dict(),
        submitted_frames=submitted_frames,
        raw_response=result.raw_response,
        frame_assessments=frame_assessments,
        attempt_number=attempt_number,
    )


def pass1_v3_window_artifact_from_dict(data: Mapping[str, Any]) -> Pass1V3WindowArtifact:
    """Validate and reconstruct a persisted v3 window artifact."""
    if (
        not isinstance(data, Mapping)
        or data.get("schema_version") != PASS1_V3_WINDOW_ARTIFACT_SCHEMA_VERSION
    ):
        raise ValueError("Not a supported Pass 1 v3 window artifact.")
    try:
        movie_data = data["movie"]
        window_data = data["window"]
        processing_data = data["processing"]
        if not all(
            isinstance(item, Mapping) for item in (movie_data, window_data, processing_data)
        ):
            raise ValueError("movie, window, and processing must be objects.")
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
        return Pass1V3WindowArtifact(
            schema_version=data["schema_version"],
            run_id=data["run_id"],
            movie=movie,
            window_index=window_data["index"],
            start_seconds=_decimal(window_data["start_seconds"], "window.start_seconds"),
            end_seconds=_decimal(window_data["end_seconds"], "window.end_seconds"),
            processing=ProcessingMetadata(**processing_data),
            attempt_number=data.get("attempt_number", 1),
            input_manifest=data["input_manifest"],
            submitted_frames=tuple(data["submitted_frames"]),
            raw_response=data["raw_response"],
            frame_assessments=tuple(data["frame_assessments"]),
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError(f"Malformed Pass 1 v3 window artifact: {exc}") from exc


def read_pass1_v3_window_artifact(path: str | Path) -> Pass1V3WindowArtifact:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"Unable to read Pass 1 v3 window artifact: {exc}") from exc
    return pass1_v3_window_artifact_from_dict(data)


def write_pass1_v3_window_artifact(
    directory: str | Path,
    artifact: Pass1V3WindowArtifact,
) -> Path:
    """Publish an immutable v3 artifact atomically using the canonical window path."""
    target_dir = Path(directory)
    target_dir.mkdir(parents=True, exist_ok=True)
    path = target_dir / window_artifact_filename(artifact.window_index, artifact.start_seconds)
    serialized = (
        json.dumps(artifact.to_dict(), indent=2, ensure_ascii=False, allow_nan=False) + "\n"
    )
    if path.exists():
        if path.read_text(encoding="utf-8") != serialized:
            raise FileExistsError(f"Refusing to overwrite immutable window artifact: {path}")
        return path
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=target_dir
    )
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(serialized)
            stream.flush()
            os.fsync(stream.fileno())
        try:
            os.link(temporary_name, path)
        except FileExistsError:
            if path.read_text(encoding="utf-8") != serialized:
                raise FileExistsError(f"Refusing to overwrite immutable window artifact: {path}")
    finally:
        if os.path.exists(temporary_name):
            os.unlink(temporary_name)
    return path
