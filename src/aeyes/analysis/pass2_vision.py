from __future__ import annotations

import base64
import hashlib
import json
from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum
from io import BytesIO
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np
from PIL import Image

from aeyes.analysis.ollama import (
    DEFAULT_IMAGE_MAX_SIDE,
    DEFAULT_JPEG_QUALITY,
    DEFAULT_MODEL,
    DEFAULT_OLLAMA_URL,
    LocalOllamaAnalyzer,
    LocalOllamaError,
    _encode_image,
)
from aeyes.analysis.pass2_frame_provider import BoundaryFrameProvider
from aeyes.analysis.pass2_models import BoundarySide, BoundaryTask
from aeyes.project.progress import NativeOperationCancelled, check_cancelled
from aeyes.video.sampler import SampledFrame

if TYPE_CHECKING:
    from aeyes.analysis.directed_review import DirectedReviewSession


class CandidateClassification(StrEnum):
    CLEAR = "clear"
    FLAGGED = "flagged"


class BoundaryVisionError(ValueError):
    """Raised when one Pass 2 candidate cannot be classified or refined."""


@dataclass(frozen=True)
class BoundaryVisionConfig:
    """Local vision-model settings for one-candidate Pass 2 requests."""

    base_url: str = DEFAULT_OLLAMA_URL
    model: str = DEFAULT_MODEL
    timeout_seconds: float = 600.0
    image_max_side: int = DEFAULT_IMAGE_MAX_SIDE
    jpeg_quality: int = DEFAULT_JPEG_QUALITY

    def __post_init__(self) -> None:
        if not self.model.strip():
            raise ValueError("Pass 2 vision model must be non-empty.")
        if self.timeout_seconds <= 0:
            raise ValueError("Pass 2 vision timeout must be positive.")
        if self.image_max_side < 1:
            raise ValueError("Pass 2 image_max_side must be positive.")
        if not 1 <= self.jpeg_quality <= 100:
            raise ValueError("Pass 2 JPEG quality must be between 1 and 100.")


@dataclass(frozen=True)
class CandidateEvaluation:
    requested_timestamp: Decimal
    timestamp: Decimal
    pts: int
    time_base_numerator: int
    time_base_denominator: int
    classification: CandidateClassification


@dataclass(frozen=True)
class BoundaryFramePosition:
    requested_timestamp: Decimal
    timestamp: Decimal
    pts: int
    time_base_numerator: int
    time_base_denominator: int


@dataclass(frozen=True)
class ResolvedBoundaryBracket:
    side: BoundarySide
    keep: BoundaryFramePosition
    cut: BoundaryFramePosition

    @property
    def boundary_timestamp(self) -> Decimal:
        return self.cut.timestamp if self.side is BoundarySide.START else self.keep.timestamp


_SYSTEM_PROMPT = """You are the Pass 2 boundary frame classifier for AEyes Smart Filters.

Exactly three images are attached, in this order:
1. The original Block Builder KEEP reference.
2. The original Block Builder CUT reference.
3. The new candidate frame to evaluate.

The first two images are visual context only. Their KEEP/CUT decisions are authoritative,
immutable editorial decisions supplied by Block Builder. Never reclassify, challenge,
reinterpret, or override either reference frame. Do not return classifications for them.

Classify ONLY the third image against the supplied objectionable-content instructions.
Return "flagged" only when the described objectionable content is visibly present in
the candidate. Otherwise return "clear". Do not infer content from either reference
image or from the scene description alone.

Return exactly one JSON object with exactly one field:
{"classification":"clear"}
or
{"classification":"flagged"}

Do not return confidence, explanations, timestamps, additional fields, markdown, or prose."""


class IterativeBoundaryVisionRefiner:
    """Refine one Pass 2 boundary with orchestrator-owned candidate selection.

    Block Builder reference decisions remain fixed. Each model request attaches
    the KEEP reference, CUT reference, and exactly one candidate; only the
    candidate receives a clear/flagged classification.
    """

    def __init__(
        self,
        task: BoundaryTask,
        session: DirectedReviewSession,
        frame_provider: BoundaryFrameProvider,
        *,
        config: BoundaryVisionConfig | None = None,
        analyzer: LocalOllamaAnalyzer | None = None,
        retain_model_evidence: bool = False,
        scene_definition=None,
        reference_image_loader=None,
    ) -> None:
        self.task = task
        self.session = session
        self.frame_provider = frame_provider
        self.config = config or BoundaryVisionConfig()
        self.analyzer = analyzer or LocalOllamaAnalyzer(
            base_url=self.config.base_url,
            model=self.config.model,
            timeout_seconds=self.config.timeout_seconds,
            max_images=3,
            image_max_side=self.config.image_max_side,
            jpeg_quality=self.config.jpeg_quality,
        )
        if self.analyzer.max_images < 3:
            raise ValueError("Pass 2 vision analyzer must support three attached images.")

        self.retain_model_evidence = retain_model_evidence
        self.model_evidence: list[dict[str, Any]] = []
        self.evaluations: list[CandidateEvaluation] = []
        self.model_requests_attempted = 0
        self.resolved_bracket: ResolvedBoundaryBracket | None = None
        self.termination_reason: str | None = None
        self._frames_by_key = {frame.frame_key: frame for frame in session.frames}
        self._reference_image_loader = reference_image_loader
        if scene_definition is None:
            archive_directory = session.archive_directory
            if archive_directory is None:
                raise BoundaryVisionError("Directed scene archive directory is unavailable.")
            manifest_path = Path(archive_directory) / "archive-manifest.json"
            try:
                archive = json.loads(manifest_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                raise BoundaryVisionError(f"Unable to read directed archive metadata: {exc}") from exc
            scene = archive.get("scene") if isinstance(archive, dict) else None
            if not isinstance(scene, dict):
                raise BoundaryVisionError("Directed archive is missing scene metadata.")
            if archive.get("archive_id") != session.archive_id or scene.get("id") != session.scene_id:
                raise BoundaryVisionError(
                    "Directed archive identity does not match the Pass 2 session."
                )
        else:
            scene = scene_definition
        self._scene_title = str(scene.get("title", session.scene_title))
        self._scene_description = scene.get("description")
        self._filters = scene.get("filters")
        if not isinstance(self._scene_description, str) or not self._scene_description.strip():
            raise BoundaryVisionError("Directed scene description is missing.")
        if not isinstance(self._filters, list) or not self._filters:
            raise BoundaryVisionError("Directed scene content filters are missing.")

        keep_key = task.keep_reference_frame_key
        cut_key = task.cut_reference_frame_key
        if not cut_key:
            raise BoundaryVisionError("Original Block Builder CUT reference frame is required.")
        try:
            self._keep_reference = self._frames_by_key[keep_key] if keep_key else None
            self._cut_reference = self._frames_by_key[cut_key]
        except KeyError as exc:
            raise BoundaryVisionError(f"Block Builder reference frame is missing: {exc}") from exc
        if self._keep_reference is not None and (
            task.keep_reference_timestamp != self._keep_reference.actual_timestamp
        ):
            raise BoundaryVisionError("KEEP reference timestamp does not match its archived frame.")
        if task.cut_reference_timestamp != self._cut_reference.actual_timestamp:
            raise BoundaryVisionError("CUT reference timestamp does not match its archived frame.")

    def __call__(self, task: BoundaryTask) -> Decimal | None:
        """Return the resolved boundary timestamp, or None when no bracket is found."""
        if task.task_id != self.task.task_id:
            raise BoundaryVisionError("Vision refiner received a different boundary task.")

        keep = self._keep_reference
        cut = self._cut_reference
        self.evaluations.clear()
        self.model_evidence.clear()
        self.model_requests_attempted = 0
        self.resolved_bracket = None
        self.termination_reason = None
        if keep is None:
            self.termination_reason = "missing_keep_reference"
            return None
        if task.side is BoundarySide.START:
            left_timestamp = keep.actual_timestamp
            right_timestamp = cut.actual_timestamp
            if left_timestamp >= right_timestamp:
                self.termination_reason = "invalid_reference_order"
                return None
        else:
            left_timestamp = cut.actual_timestamp
            right_timestamp = keep.actual_timestamp
            if left_timestamp >= right_timestamp:
                self.termination_reason = "invalid_reference_order"
                return None

        left_frame: Any = keep if task.side is BoundarySide.START else cut
        right_frame: Any = cut if task.side is BoundarySide.START else keep
        evaluated: dict[tuple[int, int, int], CandidateEvaluation] = {}

        while True:
            check_cancelled()
            # The next source frame after the left bracket proves adjacency when
            # it is the right reference. Reference PTS is preserved by the archive.
            left_tick = self._time_base(left_frame)
            next_target = max(
                self._timestamp(left_frame) + left_tick,
                task.envelope.start + (Decimal(0) if task.envelope.include_start else left_tick),
            )
            reference_targets = {
                value
                for value in (
                    task.keep_reference_timestamp,
                    task.cut_reference_timestamp,
                    task.envelope.end
                    if task.side is BoundarySide.END
                    and task.envelope.upper_keep_frame_key is not None
                    else None,
                )
                if value is not None
            }
            if not task.envelope.contains(next_target) and next_target not in reference_targets:
                self.termination_reason = "search_envelope_exhausted"
                return None

            try:
                next_frame = self.frame_provider.extract(task, (next_target,)).frames[0]
            except NativeOperationCancelled:
                raise
            except Exception as exc:
                raise BoundaryVisionError(
                    f"Unable to acquire the next boundary frame: {exc}"
                ) from exc

            if self._same_source_frame(next_frame, right_frame):
                self.termination_reason = "adjacent_source_frames"
                self.resolved_bracket = self._build_bracket(task, left_frame, right_frame)
                return self.resolved_bracket.boundary_timestamp

            left_timestamp = self._timestamp(left_frame)
            right_timestamp = self._timestamp(right_frame)
            if not left_timestamp < next_frame.timestamp < right_timestamp:
                self.termination_reason = "no_intermediate_source_frame"
                return None

            midpoint = (left_timestamp + right_timestamp) / Decimal(2)
            if midpoint == next_target or not task.envelope.contains(midpoint):
                candidate = next_frame
            else:
                try:
                    candidate = self.frame_provider.extract(task, (midpoint,)).frames[0]
                except NativeOperationCancelled:
                    raise
                except Exception as exc:
                    raise BoundaryVisionError(
                        f"Unable to acquire a boundary candidate: {exc}"
                    ) from exc

            if not left_timestamp < candidate.timestamp < right_timestamp:
                candidate = next_frame
            if not left_timestamp < candidate.timestamp < right_timestamp:
                self.termination_reason = "no_intermediate_source_frame"
                return None

            key = self._frame_identity(candidate)
            previous = evaluated.get(key)
            if previous is None:
                try:
                    classification = self._classify_candidate(candidate)
                except NativeOperationCancelled:
                    raise
                except Exception as exc:
                    self.termination_reason = "candidate_classification_failed"
                    if isinstance(exc, BoundaryVisionError):
                        raise
                    raise BoundaryVisionError(f"Candidate classification failed: {exc}") from exc
                previous = CandidateEvaluation(
                    requested_timestamp=candidate.requested_timestamp,
                    timestamp=candidate.timestamp,
                    pts=candidate.pts,
                    time_base_numerator=candidate.time_base.numerator,
                    time_base_denominator=candidate.time_base.denominator,
                    classification=classification,
                )
                evaluated[key] = previous
                self.evaluations.append(previous)

            if task.side is BoundarySide.START:
                if previous.classification is CandidateClassification.CLEAR:
                    left_frame = candidate
                else:
                    right_frame = candidate
            else:
                if previous.classification is CandidateClassification.FLAGGED:
                    left_frame = candidate
                else:
                    right_frame = candidate

    def _classify_candidate(self, candidate: SampledFrame) -> CandidateClassification:
        images = [
            self._reference_image(self._keep_reference),
            self._reference_image(self._cut_reference),
            candidate.image,
        ]
        encoded = [
            _encode_image(image, self.config.image_max_side, self.config.jpeg_quality)
            for image in images
        ]
        filter_lines: list[str] = []
        for item in self._filters:
            if not isinstance(item, dict):
                raise BoundaryVisionError("Directed scene contains a malformed content filter.")
            category = item.get("category")
            instructions = item.get("instructions")
            exclusions = item.get("exclusions", [])
            if not isinstance(category, str) or not isinstance(instructions, str):
                raise BoundaryVisionError("Directed scene content filter is incomplete.")
            filter_lines.extend((f"Category: {category}", f"Target instructions: {instructions}"))
            if not isinstance(exclusions, list) or any(
                not isinstance(value, str) for value in exclusions
            ):
                raise BoundaryVisionError("Directed scene filter exclusions are malformed.")
            if exclusions:
                filter_lines.append("Explicit exclusions:")
                filter_lines.extend(f"- {value}" for value in exclusions)

        user_prompt = (
            f"Scene title: {self._scene_title}\n"
            f"Scene description: {self._scene_description}\n\n"
            f"Objectionable content to remove:\n{chr(10).join(filter_lines)}\n\n"
            f"Image 1 is the original Block Builder KEEP reference at "
            f"{self._keep_reference.actual_timestamp} seconds (context only). "
            f"Image 2 is the original Block Builder CUT reference at "
            f"{self._cut_reference.actual_timestamp} seconds (context only). "
            f"Image 3 is the only frame to classify: candidate timestamp {candidate.timestamp} seconds. "
            "Return only the candidate's classification."
        )
        request = {
            "model": self.analyzer.model,
            "stream": False,
            "format": "json",
            "think": False,
            "keep_alive": "10m",
            "options": {"temperature": 0},
            "messages": [
                {"role": "system", "content": _SYSTEM_PROMPT},
                {"role": "user", "content": user_prompt, "images": encoded},
            ],
        }
        attempt = None
        if self.retain_model_evidence:
            attempt = {
                "candidate": {
                    "pts": candidate.pts,
                    "time_base": [candidate.time_base.numerator, candidate.time_base.denominator],
                    "requested_timestamp": str(candidate.requested_timestamp),
                },
                "request": {
                    **request,
                    "messages": [
                        request["messages"][0],
                        {"role": "user", "content": user_prompt},
                    ],
                },
                "image_sha256": [
                    hashlib.sha256(base64.b64decode(image)).hexdigest() for image in encoded
                ],
            }
            self.model_evidence.append(attempt)
        self.model_requests_attempted += 1
        def save_body(body):
            attempt["http_body_base64"] = base64.b64encode(body).decode("ascii")

        try:
            if attempt is not None and self._reference_image_loader is not None:
                response = self.analyzer._request_json("POST", "/api/chat", request, capture_body=save_body)
            else:
                response = self.analyzer._request_json("POST", "/api/chat", request)
        except LocalOllamaError as exc:
            if attempt is not None:
                attempt["error"] = str(exc)
            raise BoundaryVisionError(f"Local vision request failed: {exc}") from exc
        if attempt is not None:
            attempt["response"] = response

        message = response.get("message")
        content = message.get("content") if isinstance(message, dict) else None
        if not isinstance(content, str) or not content.strip():
            raise BoundaryVisionError("Vision model returned an empty or non-text response.")
        try:
            payload = json.loads(content)
        except json.JSONDecodeError as exc:
            raise BoundaryVisionError("Vision model response was not valid JSON.") from exc
        if not isinstance(payload, dict) or set(payload) != {"classification"}:
            raise BoundaryVisionError(
                "Vision model response must contain only the classification field."
            )
        try:
            return CandidateClassification(payload["classification"])
        except (TypeError, ValueError):
            raise BoundaryVisionError(
                "Vision model classification must be exactly 'clear' or 'flagged'."
            ) from None

    def _reference_image(self, frame):
        if self._reference_image_loader is None:
            return self._load_reference_image(frame.image_path)
        return self._load_reference_image(BytesIO(self._reference_image_loader(frame.frame_key)))

    @staticmethod
    def _load_reference_image(path: Path | BytesIO) -> np.ndarray:
        try:
            with Image.open(path) as image:
                return np.asarray(image.convert("RGB"), dtype=np.uint8).copy()
        except OSError as exc:
            raise BoundaryVisionError(
                f"Unable to load Block Builder reference image: {exc}"
            ) from exc

    @staticmethod
    def _timestamp(frame: Any) -> Decimal:
        return frame.actual_timestamp if hasattr(frame, "actual_timestamp") else frame.timestamp

    @staticmethod
    def _time_base(frame: Any) -> Decimal:
        if hasattr(frame, "time_base_numerator"):
            numerator = frame.time_base_numerator
            denominator = frame.time_base_denominator
        else:
            numerator = frame.time_base.numerator
            denominator = frame.time_base.denominator
        return Decimal(numerator) / Decimal(denominator)

    @staticmethod
    def _frame_identity(frame: Any) -> tuple[int, int, int]:
        if hasattr(frame, "time_base_numerator"):
            numerator = frame.time_base_numerator
            denominator = frame.time_base_denominator
        else:
            numerator = frame.time_base.numerator
            denominator = frame.time_base.denominator
        return (frame.pts, numerator, denominator)

    @classmethod
    def _same_source_frame(cls, first: Any, second: Any) -> bool:
        return cls._frame_identity(first) == cls._frame_identity(second)

    @classmethod
    def _position(cls, frame: Any) -> BoundaryFramePosition:
        if hasattr(frame, "time_base_numerator"):
            numerator = frame.time_base_numerator
            denominator = frame.time_base_denominator
        else:
            numerator = frame.time_base.numerator
            denominator = frame.time_base.denominator
        return BoundaryFramePosition(
            requested_timestamp=frame.requested_timestamp,
            timestamp=cls._timestamp(frame),
            pts=frame.pts,
            time_base_numerator=numerator,
            time_base_denominator=denominator,
        )

    @classmethod
    def _build_bracket(
        cls,
        task: BoundaryTask,
        left_frame: Any,
        right_frame: Any,
    ) -> ResolvedBoundaryBracket:
        if task.side is BoundarySide.START:
            keep_frame, cut_frame = left_frame, right_frame
        else:
            cut_frame, keep_frame = left_frame, right_frame
        return ResolvedBoundaryBracket(
            side=task.side,
            keep=cls._position(keep_frame),
            cut=cls._position(cut_frame),
        )
