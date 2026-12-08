from __future__ import annotations

import json

import pytest

from aeyes.analysis.pass1_assessment_v3 import (
    AssessmentContractError,
    AssessmentValue,
    CategoryAssessment,
    FrameAssessment,
    Pass1AssessmentResponse,
    parse_pass1_assessment_response,
)
from aeyes.analysis.taxonomy import FindingCategory

FRAME_IDS = ("opaque-a", "opaque-b")


def valid_payload():
    return {
        "frame_assessments": [
            {"frame_id": "opaque-a", "category_assessments": []},
            {
                "frame_id": "opaque-b",
                "category_assessments": [
                    {
                        "category": "nudity",
                        "assessment": "suspicious",
                        "reason": "Possible exposure is partly obscured.",
                    },
                    {
                        "category": "gore",
                        "assessment": "qualifying",
                        "reason": "Blood is visibly spraying from an injury.",
                    },
                ],
            },
        ]
    }


def test_parser_accepts_empty_and_multiple_independent_category_assessments():
    result = parse_pass1_assessment_response(valid_payload(), FRAME_IDS)

    assert isinstance(result, Pass1AssessmentResponse)
    assert result.frame_assessments == (
        FrameAssessment("opaque-a", ()),
        FrameAssessment(
            "opaque-b",
            (
                CategoryAssessment(
                    FindingCategory.NUDITY,
                    AssessmentValue.SUSPICIOUS,
                    "Possible exposure is partly obscured.",
                ),
                CategoryAssessment(
                    FindingCategory.GORE,
                    AssessmentValue.QUALIFYING,
                    "Blood is visibly spraying from an injury.",
                ),
            ),
        ),
    )


def test_parser_accepts_json_text():
    result = parse_pass1_assessment_response(json.dumps(valid_payload()), FRAME_IDS)
    assert [frame.frame_id for frame in result.frame_assessments] == list(FRAME_IDS)


@pytest.mark.parametrize(
    ("payload", "error_class"),
    [
        ("{", "invalid_json"),
        ([], "invalid_top_level"),
        ({}, "invalid_top_level"),
        ({"frame_assessments": [], "extra": True}, "invalid_top_level"),
        ({"frame_assessments": {}}, "invalid_top_level"),
        (
            {"frame_assessments": [valid_payload()["frame_assessments"][0]]},
            "frame_coverage",
        ),
        (
            {
                "frame_assessments": [
                    valid_payload()["frame_assessments"][0],
                    valid_payload()["frame_assessments"][0],
                ]
            },
            "frame_coverage",
        ),
        (
            {
                "frame_assessments": [
                    valid_payload()["frame_assessments"][1],
                    valid_payload()["frame_assessments"][0],
                ]
            },
            "frame_coverage",
        ),
        (
            {
                "frame_assessments": [
                    {"frame_id": "opaque-a", "category_assessments": []},
                    {"frame_id": "unknown", "category_assessments": []},
                ]
            },
            "frame_coverage",
        ),
    ],
)
def test_parser_rejects_invalid_top_level_and_frame_coverage(payload, error_class):
    with pytest.raises(AssessmentContractError) as exc_info:
        parse_pass1_assessment_response(payload, FRAME_IDS)
    assert exc_info.value.error_class == error_class


@pytest.mark.parametrize(
    "frame",
    [
        None,
        [],
        {"frame_id": "", "category_assessments": []},
        {"frame_id": 123, "category_assessments": []},
        {"frame_id": "opaque-a", "category_assessments": [], "extra": True},
        {"frame_id": "opaque-a"},
        {"frame_id": "opaque-a", "category_assessments": {}},
    ],
)
def test_parser_rejects_invalid_frame_records(frame):
    payload = {
        "frame_assessments": [
            frame,
            {"frame_id": "opaque-b", "category_assessments": []},
        ]
    }
    with pytest.raises(AssessmentContractError) as exc_info:
        parse_pass1_assessment_response(payload, FRAME_IDS)
    assert exc_info.value.error_class == "invalid_frame_record"


@pytest.mark.parametrize(
    ("entry", "error_class"),
    [
        (None, "invalid_category_assessment"),
        (
            {"category": "nudity", "assessment": "clear", "reason": "Clear."},
            "invalid_category_assessment",
        ),
        (
            {"category": "unknown", "assessment": "qualifying", "reason": "Reason."},
            "invalid_category_assessment",
        ),
        (
            {"category": "nudity", "assessment": "qualifying", "reason": "Reason.", "extra": 1},
            "invalid_category_assessment",
        ),
        ({"category": "nudity", "assessment": "qualifying", "reason": ""}, "invalid_reason"),
        ({"category": "nudity", "assessment": "qualifying", "reason": " "}, "invalid_reason"),
        ({"category": "nudity", "assessment": "qualifying", "reason": "x" * 301}, "invalid_reason"),
        ({"category": "nudity", "assessment": "qualifying", "reason": 7}, "invalid_reason"),
    ],
)
def test_parser_rejects_invalid_category_assessments_and_reasons(entry, error_class):
    payload = {
        "frame_assessments": [
            {"frame_id": "opaque-a", "category_assessments": []},
            {"frame_id": "opaque-b", "category_assessments": [entry]},
        ]
    }
    with pytest.raises(AssessmentContractError) as exc_info:
        parse_pass1_assessment_response(payload, FRAME_IDS)
    assert exc_info.value.error_class == error_class


def test_parser_rejects_duplicate_category_within_frame():
    entry = {
        "category": "nudity",
        "assessment": "suspicious",
        "reason": "Possible exposure.",
    }
    payload = {
        "frame_assessments": [
            {"frame_id": "opaque-a", "category_assessments": []},
            {"frame_id": "opaque-b", "category_assessments": [entry, entry]},
        ]
    }
    with pytest.raises(AssessmentContractError) as exc_info:
        parse_pass1_assessment_response(payload, FRAME_IDS)
    assert exc_info.value.error_class == "invalid_category_assessment"


@pytest.mark.parametrize(
    "expected_ids",
    [
        (),
        ("opaque-a", "opaque-a"),
        ("opaque-a", ""),
        ("opaque-a", 7),
    ],
)
def test_parser_rejects_invalid_expected_frame_ids(expected_ids):
    with pytest.raises((TypeError, ValueError)):
        parse_pass1_assessment_response({"frame_assessments": []}, expected_ids)
