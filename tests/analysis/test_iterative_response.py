from decimal import Decimal
from fractions import Fraction

import numpy as np
import pytest

from aeyes.analysis.iterative import AnalysisDecision, parse_iterative_analyzer_response
from aeyes.analysis.response import AnalyzerResponseError
from aeyes.analysis.windows import AnalysisWindow
from aeyes.video.sampler import SampledFrame
from aeyes.video.timestamps import TimeRange


def make_frame(index: int, timestamp: str) -> SampledFrame:
    return SampledFrame(
        index,
        Decimal(timestamp),
        Decimal(timestamp),
        index,
        Fraction(1, 24),
        2,
        2,
        np.zeros((2, 2, 3), dtype=np.uint8),
    )


@pytest.fixture
def window():
    return AnalysisWindow(
        0, TimeRange(Decimal(0), Decimal(15)), tuple(make_frame(i, str(i + 1)) for i in range(12))
    )


def parse(payload, window, **kwargs):
    return parse_iterative_analyzer_response(
        payload, window, primary_region_end=Decimal(12), has_successor=True, **kwargs
    )


def test_complete_accepts_empty_findings(window):
    result = parse({"decision": "complete", "findings": []}, window)
    assert result.decision is AnalysisDecision.COMPLETE
    assert result.findings == ()


def test_complete_resolves_exact_frame_evidence(window):
    payload = {
        "decision": "complete",
        "findings": [
            {
                "category": "nudity",
                "subcategory": "female_breast",
                "confidence": 0.9,
                "description": "Visible breast exposure.",
                "frame_indices": [2, 4],
            }
        ],
    }
    result = parse(payload, window)
    assert [x.sample_index for x in result.findings[0].evidence_frames] == [2, 4]
    assert [x.timestamp for x in result.findings[0].evidence_frames] == [Decimal(3), Decimal(5)]


def test_finding_rejects_interval_fields(window):
    payload = {
        "decision": "complete",
        "findings": [
            {
                "category": "nudity",
                "start": 3,
                "end": 5,
                "confidence": 0.9,
                "description": "No interval fields are allowed.",
                "frame_indices": [2],
            }
        ],
    }
    with pytest.raises(AnalyzerResponseError, match="unsupported"):
        parse(payload, window)


def test_finding_rejects_handoff_frame(window):
    payload = {
        "decision": "complete",
        "findings": [
            {
                "category": "gore",
                "confidence": 0.8,
                "description": "Graphic injury.",
                "frame_indices": [11],
            }
        ],
    }
    with pytest.raises(AnalyzerResponseError, match="primary"):
        parse(payload, window)


def test_request_more_accepts_timestamp_and_range(window):
    payload = {
        "decision": "request_more",
        "requests": [
            {"timestamp": 8.25, "reason": "Clarify ambiguous evidence."},
            {"start": 9, "end": 10, "frame_count": 2, "reason": "Inspect transition."},
        ],
    }
    result = parse(payload, window, remaining_image_budget=3, request_round=0)
    assert result.decision is AnalysisDecision.REQUEST_MORE
    assert sum(x.frame_count for x in result.requests) == 3


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"remaining_image_budget": 0}, "No additional image budget"),
        ({"remaining_image_budget": 1}, "exceed"),
        ({"request_round": 2}, "Maximum additional request rounds"),
    ],
)
def test_request_more_enforces_budget_and_round_limit(window, kwargs, message):
    payload = {
        "decision": "request_more",
        "requests": [
            {"timestamp": 8.5, "reason": "Need closer evidence."},
            {"timestamp": 9.5, "reason": "Need another view."},
        ],
    }
    with pytest.raises(AnalyzerResponseError, match=message):
        parse(payload, window, **kwargs)


def test_uncertain_candidate_references_ambiguous_frames(window):
    payload = {
        "decision": "uncertain",
        "candidates": [
            {
                "category": "nudity",
                "subcategory": "female_breast",
                "reason": "Possible exposure obscured by low lighting.",
                "frame_indices": [2, 4],
            }
        ],
    }
    result = parse(payload, window)
    assert result.decision is AnalysisDecision.UNCERTAIN
    assert [x.sample_index for x in result.candidates[0].evidence_frames] == [2, 4]


def test_uncertain_candidate_rejects_handoff_frame(window):
    payload = {
        "decision": "uncertain",
        "candidates": [
            {
                "category": "nudity",
                "reason": "Possible exposure.",
                "frame_indices": [11],
            }
        ],
    }
    with pytest.raises(AnalyzerResponseError, match="primary"):
        parse(payload, window)


def test_defer_accepts_only_handoff_frames(window):
    payload = {
        "decision": "defer",
        "observations": [
            {
                "reason": "Possible content in handoff frame.",
                "category": "nudity",
                "frame_indices": [11],
            }
        ],
    }
    result = parse(payload, window)
    assert result.decision is AnalysisDecision.DEFER
    assert result.observations[0].evidence_frames[0].sample_index == 11


def test_defer_rejects_primary_frame_and_final_window(window):
    payload = {
        "decision": "defer",
        "observations": [
            {
                "reason": "Not in handoff.",
                "frame_indices": [2],
            }
        ],
    }
    with pytest.raises(AnalyzerResponseError, match="handoff"):
        parse(payload, window)
    with pytest.raises(AnalyzerResponseError, match="final movie window"):
        parse_iterative_analyzer_response(payload, window, has_successor=False)


@pytest.mark.parametrize(
    "payload",
    [
        {"decision": "complete", "findings": [], "extra": 1},
        {"decision": "request_more", "requests": [], "findings": []},
        {"decision": "uncertain", "candidates": [], "extra": True},
        {"decision": "defer", "observations": []},
        {"decision": "unknown", "findings": []},
        [],
        "{",
    ],
)
def test_parser_rejects_malformed_responses(payload, window):
    with pytest.raises(AnalyzerResponseError):
        parse(payload, window)


def test_non_final_window_requires_primary_boundary(window):
    with pytest.raises(AnalyzerResponseError, match="primary_region_end is required"):
        parse_iterative_analyzer_response(
            {"decision": "complete", "findings": []}, window, has_successor=True
        )


def test_final_window_allows_last_frame_as_primary(window):
    payload = {
        "decision": "complete",
        "findings": [
            {
                "category": "gore",
                "confidence": 0.8,
                "description": "Graphic injury in final frame.",
                "frame_indices": [11],
            }
        ],
    }
    result = parse_iterative_analyzer_response(payload, window, has_successor=False)
    assert result.findings[0].evidence_frames[0].sample_index == 11
