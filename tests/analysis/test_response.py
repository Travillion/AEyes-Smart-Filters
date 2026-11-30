from decimal import Decimal
from fractions import Fraction

import numpy as np
import pytest

from aeyes.analysis.response import AnalyzerResponseError, parse_analyzer_response
from aeyes.analysis.windows import AnalysisWindow
from aeyes.video.sampler import SampledFrame
from aeyes.video.timestamps import TimeRange


def make_frame(index: int, timestamp: str) -> SampledFrame:
    return SampledFrame(
        index=index,
        requested_timestamp=Decimal(timestamp),
        timestamp=Decimal(timestamp),
        pts=index,
        time_base=Fraction(1, 24),
        width=2,
        height=2,
        image=np.zeros((2, 2, 3), dtype=np.uint8),
    )


@pytest.fixture
def window() -> AnalysisWindow:
    return AnalysisWindow(
        index=3,
        time_range=TimeRange(Decimal("15"), Decimal("27")),
        frames=(make_frame(30, "15.5"), make_frame(31, "16.0"), make_frame(32, "26.5")),
    )


def valid_payload() -> dict:
    return {
        "findings": [
            {
                "category": "nudity",
                "subcategory": "female_breast",
                "start": 16.0,
                "end": 18.25,
                "confidence": 0.92,
                "description": "Majority of the breast is visibly exposed.",
                "evidence_frame_indices": [0, 1],
            }
        ]
    }


def test_parser_builds_findings_and_resolves_window_frame_references(window):
    findings = parse_analyzer_response(valid_payload(), window)

    assert len(findings) == 1
    finding = findings[0]
    assert finding.category.value == "nudity"
    assert finding.subcategory.value == "female_breast"
    assert finding.time_range == TimeRange(Decimal("16.0"), Decimal("18.25"))
    assert finding.confidence == Decimal("0.92")
    assert finding.evidence_frames[0].sample_index == 30
    assert finding.evidence_frames[1].timestamp == Decimal("16.0")


def test_parser_accepts_json_text(window):
    import json

    finding = parse_analyzer_response(json.dumps(valid_payload()), window)[0]
    assert finding.category.value == "nudity"


def test_parser_accepts_empty_findings(window):
    assert parse_analyzer_response({"findings": []}, window) == ()


@pytest.mark.parametrize(
    "response",
    ["{", "[]", {}, {"findings": {}}, {"findings": [], "extra": 1}, None],
)
def test_parser_rejects_invalid_top_level_response(response, window):
    with pytest.raises(AnalyzerResponseError):
        parse_analyzer_response(response, window)


@pytest.mark.parametrize(
    "change",
    [
        {"start": 14},
        {"end": 28},
        {"start": 18, "end": 17},
        {"confidence": True},
        {"confidence": 1.2},
        {"category": "unknown"},
        {"subcategory": "lingerie"},
        {"category": "sexual_activity", "subcategory": "female_breast"},
        {"description": " "},
        {"evidence_frame_indices": [3]},
        {"evidence_frame_indices": [1, 1]},
        {"evidence_frame_indices": [True]},
        {"unsupported": "value"},
    ],
)
def test_parser_rejects_invalid_finding_fields(change, window):
    payload = valid_payload()
    payload["findings"][0].update(change)

    with pytest.raises(AnalyzerResponseError):
        parse_analyzer_response(payload, window)


def test_parser_rejects_missing_required_fields(window):
    payload = valid_payload()
    del payload["findings"][0]["description"]

    with pytest.raises(AnalyzerResponseError, match="missing fields"):
        parse_analyzer_response(payload, window)


def test_parser_allows_null_subcategory_and_no_evidence_frames(window):
    payload = {
        "findings": [
            {
                "category": "gore",
                "subcategory": None,
                "start": 20,
                "end": 21,
                "confidence": 0.7,
                "description": "A graphic wound is visible.",
            }
        ]
    }

    finding = parse_analyzer_response(payload, window)[0]
    assert finding.subcategory is None
    assert finding.evidence_frames == ()
