from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from aeyes.analysis.taxonomy import FindingCategory


MAX_ASSESSMENT_REASON_LENGTH = 300


class AssessmentValue(StrEnum):
    QUALIFYING = "qualifying"
    SUSPICIOUS = "suspicious"


class AssessmentContractError(ValueError):
    """A model response that violates the Pass 1 v3 assessment contract."""

    def __init__(self, message: str, *, error_class: str) -> None:
        super().__init__(message)
        self.error_class = error_class


@dataclass(frozen=True)
class CategoryAssessment:
    """One category's current assessment for a specific target frame."""

    category: FindingCategory
    assessment: AssessmentValue
    reason: str


@dataclass(frozen=True)
class FrameAssessment:
    """The complete current category-assessment set for one target frame."""

    frame_id: str
    category_assessments: tuple[CategoryAssessment, ...]


@dataclass(frozen=True)
class Pass1AssessmentResponse:
    """A fully validated v3 response, in submitted target-frame order."""

    frame_assessments: tuple[FrameAssessment, ...]


def parse_pass1_assessment_response(
    response: str | Mapping[str, Any],
    expected_frame_ids: Sequence[str],
) -> Pass1AssessmentResponse:
    """Parse v3 JSON and enforce exact target coverage, order, and field shapes.

    Frame IDs are supplied by Python and are opaque to the model. This parser
    deliberately does not map IDs to timestamps or derive findings; those
    remain Python-owned responsibilities of the caller.
    """
    _validate_expected_frame_ids(expected_frame_ids)
    payload = _load_payload(response)

    if not isinstance(payload, Mapping) or set(payload) != {"frame_assessments"}:
        raise AssessmentContractError(
            "Response must be an object containing only 'frame_assessments'.",
            error_class="invalid_top_level",
        )

    raw_frames = payload["frame_assessments"]
    if not isinstance(raw_frames, list):
        raise AssessmentContractError(
            "'frame_assessments' must be a list.",
            error_class="invalid_top_level",
        )

    if len(raw_frames) != len(expected_frame_ids):
        raise AssessmentContractError(
            "Frame assessment count does not match the submitted target count.",
            error_class="frame_coverage",
        )

    parsed: list[FrameAssessment] = []
    seen_ids: set[str] = set()
    for index, raw_frame in enumerate(raw_frames):
        parsed_frame = _parse_frame_assessment(raw_frame, index)
        frame_id = parsed_frame.frame_id
        if frame_id in seen_ids:
            raise AssessmentContractError(
                f"Duplicate frame_id {frame_id!r} in frame_assessments.",
                error_class="frame_coverage",
            )
        seen_ids.add(frame_id)
        expected_id = expected_frame_ids[index]
        if frame_id != expected_id:
            raise AssessmentContractError(
                f"Frame record {index} has frame_id {frame_id!r}; "
                f"expected {expected_id!r} in submitted order.",
                error_class="frame_coverage",
            )
        parsed.append(parsed_frame)

    if seen_ids != set(expected_frame_ids):
        raise AssessmentContractError(
            "Frame assessments do not cover the submitted target IDs exactly.",
            error_class="frame_coverage",
        )

    return Pass1AssessmentResponse(frame_assessments=tuple(parsed))


def _validate_expected_frame_ids(expected_frame_ids: Sequence[str]) -> None:
    if isinstance(expected_frame_ids, (str, bytes)) or not isinstance(
        expected_frame_ids, Sequence
    ):
        raise TypeError("expected_frame_ids must be a sequence of frame ID strings.")
    if not expected_frame_ids:
        raise ValueError("At least one assessment-target frame ID is required.")
    if any(not isinstance(frame_id, str) or not frame_id for frame_id in expected_frame_ids):
        raise ValueError("Expected frame IDs must be non-empty strings.")
    if len(set(expected_frame_ids)) != len(expected_frame_ids):
        raise ValueError("Expected frame IDs must be unique.")


def _load_payload(response: str | Mapping[str, Any]) -> Any:
    if isinstance(response, str):
        try:
            return json.loads(response)
        except json.JSONDecodeError as exc:
            raise AssessmentContractError(
                f"Response is not valid JSON: {exc.msg}.",
                error_class="invalid_json",
            ) from exc
    if isinstance(response, Mapping):
        return response
    raise AssessmentContractError(
        "Response must be a JSON string or object.",
        error_class="invalid_top_level",
    )


def _parse_frame_assessment(raw: Any, index: int) -> FrameAssessment:
    prefix = f"Frame assessment {index}"
    if not isinstance(raw, Mapping):
        raise AssessmentContractError(
            f"{prefix} must be an object.",
            error_class="invalid_frame_record",
        )
    if set(raw) != {"frame_id", "category_assessments"}:
        raise AssessmentContractError(
            f"{prefix} must contain exactly 'frame_id' and 'category_assessments'.",
            error_class="invalid_frame_record",
        )

    frame_id = raw["frame_id"]
    if not isinstance(frame_id, str) or not frame_id:
        raise AssessmentContractError(
            f"{prefix} frame_id must be a non-empty string.",
            error_class="invalid_frame_record",
        )

    raw_categories = raw["category_assessments"]
    if not isinstance(raw_categories, list):
        raise AssessmentContractError(
            f"{prefix} category_assessments must be a list.",
            error_class="invalid_frame_record",
        )

    categories: list[CategoryAssessment] = []
    seen_categories: set[FindingCategory] = set()
    for category_index, raw_category in enumerate(raw_categories):
        parsed = _parse_category_assessment(
            raw_category, f"{prefix} category assessment {category_index}"
        )
        if parsed.category in seen_categories:
            raise AssessmentContractError(
                f"{prefix} repeats category {parsed.category.value!r}.",
                error_class="invalid_category_assessment",
            )
        seen_categories.add(parsed.category)
        categories.append(parsed)

    return FrameAssessment(frame_id=frame_id, category_assessments=tuple(categories))


def _parse_category_assessment(raw: Any, prefix: str) -> CategoryAssessment:
    if not isinstance(raw, Mapping) or set(raw) != {
        "category",
        "assessment",
        "reason",
    }:
        raise AssessmentContractError(
            f"{prefix} must contain exactly 'category', 'assessment', and 'reason'.",
            error_class="invalid_category_assessment",
        )

    try:
        category = FindingCategory(raw["category"])
        assessment = AssessmentValue(raw["assessment"])
    except (TypeError, ValueError):
        raise AssessmentContractError(
            f"{prefix} has an unsupported category or assessment value.",
            error_class="invalid_category_assessment",
        ) from None

    reason = raw["reason"]
    if (
        not isinstance(reason, str)
        or not reason.strip()
        or len(reason) > MAX_ASSESSMENT_REASON_LENGTH
    ):
        raise AssessmentContractError(
            f"{prefix} reason must be a non-empty string of at most "
            f"{MAX_ASSESSMENT_REASON_LENGTH} characters.",
            error_class="invalid_reason",
        )

    return CategoryAssessment(
        category=category,
        assessment=assessment,
        reason=reason,
    )
