from decimal import Decimal
from fractions import Fraction

import numpy as np
import pytest

from aeyes.analysis.iterative import (
    AnalysisDecision,
    parse_iterative_analyzer_response,
)
from aeyes.analysis.response import AnalyzerResponseError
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
        index=0,
        time_range=TimeRange(Decimal("0"), Decimal("15")),
        frames=tuple(make_frame(i, str(i + 1)) for i in range(12)),
    )


def parse(payload, window, **kwargs):
    return parse_iterative_analyzer_response(
        payload,
        window,
        primary_region_end=Decimal("12"),
        has_successor=True,
        **kwargs,
    )


def test_complete_accepts_empty_findings(window):
    result = parse({"decision": "complete", "findings": []}, window)

    assert result.decision is AnalysisDecision.COMPLETE
    assert result.findings == ()


def test_complete_parses_findings_and_resolves_evidence(window):
    payload = {
        "decision": "complete",
        "findings": [
            {
                "category": "nudity",
                "subcategory": "female_breast",
                "start": 8.5,
                "end": 10,
                "confidence": 0.9,
                "description": "Majority of the breast is visible.",
                "evidence_frame_indices": [7, 8],
            }
        ],
    }

    result = parse(payload, window)

    assert result.findings[0].evidence_frames[0].sample_index == 7
    assert result.findings[0].evidence_frames[1].timestamp == Decimal("9")


def test_complete_rejects_finding_starting_in_handoff_region(window):
    payload = {
        "decision": "complete",
        "findings": [
            {
                "category": "gore",
                "start": 12,
                "end": 13,
                "confidence": 0.8,
                "description": "Graphic injury.",
            }
        ],
    }

    with pytest.raises(AnalyzerResponseError, match="handoff"):
        parse(payload, window)


def test_request_more_accepts_timestamp_and_range_within_shared_budget(window):
    payload = {
        "decision": "request_more",
        "requests": [
            {"timestamp": 8.25, "reason": "Clarify the brief exposure."},
            {
                "start": 9,
                "end": 10,
                "frame_count": 2,
                "reason": "Inspect the transition more closely.",
            },
        ],
    }

    result = parse(payload, window, remaining_image_budget=3, request_round=0)

    assert result.decision is AnalysisDecision.REQUEST_MORE
    assert len(result.requests) == 2
    assert sum(request.frame_count for request in result.requests) == 3


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"remaining_image_budget": 0}, "No additional image budget"),
        ({"remaining_image_budget": 1}, "only 1 remain"),
        ({"request_round": 2}, "Maximum additional request rounds"),
    ],
)
def test_request_more_enforces_remaining_budget_and_round_limit(window, kwargs, message):
    payload = {
        "decision": "request_more",
        "requests": [
            {
                "start": 8,
                "end": 9,
                "frame_count": 2,
                "reason": "Need closer evidence.",
            }
        ],
    }

    with pytest.raises(AnalyzerResponseError, match=message):
        parse(payload, window, **kwargs)


@pytest.mark.parametrize(
    "frame_request",
    [
        {"timestamp": 15, "reason": "Outside window."},
        {"timestamp": 8, "reason": "Already sampled."},
        {"start": 11, "end": 16, "frame_count": 1, "reason": "Crosses boundary."},
        {"start": 10, "end": 9, "frame_count": 1, "reason": "Reversed."},
        {"start": 8, "end": 9, "frame_count": 0, "reason": "No frames."},
        {"start": 8, "end": 9, "frame_count": 1, "reason": " "},
        {"timestamp": 8, "reason": "Duplicate.", "frame_count": 1},
    ],
)
def test_request_more_rejects_invalid_requests(frame_request, window):
    with pytest.raises(AnalyzerResponseError):
        parse(
            {"decision": "request_more", "requests": [frame_request]},
            window,
            already_sampled_timestamps=(Decimal("8"),),
        )


def test_request_more_rejects_duplicate_and_overlapping_requests(window):
    payload = {
        "decision": "request_more",
        "requests": [
            {"timestamp": 8.5, "reason": "First."},
            {"timestamp": 8.5, "reason": "Duplicate."},
        ],
    }
    with pytest.raises(AnalyzerResponseError, match="duplicate"):
        parse(payload, window)

    payload["requests"] = [
        {"start": 8, "end": 10, "frame_count": 2, "reason": "First."},
        {"start": 9, "end": 11, "frame_count": 1, "reason": "Overlap."},
    ]
    with pytest.raises(AnalyzerResponseError, match="overlapping"):
        parse(payload, window)


def test_uncertain_candidate_is_review_required_and_keeps_evidence(window):
    payload = {
        "decision": "uncertain",
        "candidates": [
            {
                "category": "nudity",
                "subcategory": "female_breast",
                "start": 8.5,
                "end": 9.5,
                "reason": "Possible exposure obscured by low lighting.",
                "evidence_frame_indices": [7, 8],
            }
        ],
    }

    result = parse(payload, window)

    assert result.decision is AnalysisDecision.UNCERTAIN
    assert result.candidates[0].category.value == "nudity"
    assert result.candidates[0].evidence_frames[0].sample_index == 7


def test_uncertain_candidate_cannot_start_in_handoff_region(window):
    payload = {
        "decision": "uncertain",
        "candidates": [
            {
                "category": "nudity",
                "start": 12.1,
                "end": 13,
                "reason": "Possible exposure.",
            }
        ],
    }

    with pytest.raises(AnalyzerResponseError, match="handoff"):
        parse(payload, window)


def test_defer_accepts_observation_starting_in_handoff_region(window):
    payload = {
        "decision": "defer",
        "observations": [
            {
                "start": 12.1,
                "end": 14,
                "reason": "Possible event begins in the overlap.",
                "category": "nudity",
                "subcategory": "female_breast",
                "evidence_frame_indices": [11],
            }
        ],
    }

    result = parse(payload, window)

    assert result.decision is AnalysisDecision.DEFER
    assert result.observations[0].time_range == TimeRange(Decimal("12.1"), Decimal("14"))


def test_defer_rejects_observation_outside_handoff_and_final_window(window):
    payload = {
        "decision": "defer",
        "observations": [
            {"start": 11, "end": 13, "reason": "Not in handoff."}
        ],
    }
    with pytest.raises(AnalyzerResponseError, match="handoff"):
        parse(payload, window)

    with pytest.raises(AnalyzerResponseError, match="final movie window"):
        parse_iterative_analyzer_response(
            {
                "decision": "defer",
                "observations": [
                    {"start": 12.1, "end": 13, "reason": "No successor."}
                ],
            },
            window,
            has_successor=False,
        )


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
def test_parser_rejects_malformed_or_unknown_v2_responses(payload, window):
    with pytest.raises(AnalyzerResponseError):
        parse(payload, window)



def test_non_final_window_requires_explicit_primary_region_boundary(window):
    with pytest.raises(AnalyzerResponseError, match="primary_region_end is required"):
        parse_iterative_analyzer_response(
            {"decision": "complete", "findings": []},
            window,
            has_successor=True,
        )


def test_final_window_uses_its_full_duration_as_primary_region(window):
    payload = {
        "decision": "complete",
        "findings": [
            {
                "category": "gore",
                "start": 14,
                "end": 14.8,
                "confidence": 0.8,
                "description": "Graphic injury near the end of the movie.",
            }
        ],
    }

    result = parse_iterative_analyzer_response(
        payload,
        window,
        has_successor=False,
    )

    assert result.findings[0].time_range.start == Decimal("14")
