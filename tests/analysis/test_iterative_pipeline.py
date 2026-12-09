from decimal import Decimal
from fractions import Fraction

import numpy as np
import pytest

from aeyes.analysis.iterative import AnalysisDecision, parse_iterative_analyzer_response
from aeyes.analysis.iterative_pipeline import analyze_windows_iteratively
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


def make_window(index=0, start="0", end="15", frame_count=30):
    frames = tuple(
        make_frame(i, str(Decimal(start) + Decimal("0.1") + Decimal(i) / 2))
        for i in range(frame_count)
    )
    return AnalysisWindow(
        index=index,
        time_range=TimeRange(Decimal(start), Decimal(end)),
        frames=frames,
    )


class SequenceAnalyzer:
    def __init__(self, responses):
        self.responses = iter(responses)
        self.frame_counts = []
        self.submitted_timestamps = []
        self.contexts = []

    def analyze(self, window, context):
        self.frame_counts.append(len(window.frames))
        self.submitted_timestamps.append(tuple(frame.timestamp for frame in window.frames))
        self.contexts.append(context)
        return next(self.responses)


class MappingFrameProvider:
    def __init__(self, by_request):
        self.by_request = by_request
        self.calls = []

    def extract(self, window, request):
        self.calls.append(request)
        key = request.timestamp if request.timestamp is not None else request.time_range.start
        return tuple(self.by_request[key])


def test_iterative_pipeline_selects_initial_twelve_and_resubmits_all_evidence():
    window = make_window()
    analyzer = SequenceAnalyzer(
        [
            {
                "decision": "request_more",
                "requests": [
                    {
                        "start": 8,
                        "end": 9,
                        "frame_count": 2,
                        "reason": "Inspect the possible brief exposure.",
                    }
                ],
            },
            {
                "decision": "request_more",
                "requests": [{"timestamp": 12.5, "reason": "Check the transition."}],
            },
            {
                "decision": "complete",
                "findings": [
                    {
                        "category": "nudity",
                        "subcategory": "female_breast",
                        "confidence": 0.9,
                        "description": "Majority of the breast is visible.",
                        "frame_indices": [7, 8, 12],
                    }
                ],
            },
        ]
    )
    provider = MappingFrameProvider(
        {
            Decimal(8): [make_frame(100, "8.2"), make_frame(101, "8.4")],
            Decimal("12.5"): [make_frame(102, "12.6")],
        }
    )

    result = analyze_windows_iteratively([window], analyzer, provider)

    assert analyzer.frame_counts == [12, 14, 15]
    assert len(provider.calls) == 2
    assert result.windows[0].response.decision is AnalysisDecision.COMPLETE
    assert len(result.findings) == 1
    assert [frame.timestamp for frame in result.findings[0].evidence_frames] == [
        Decimal("8.2"),
        Decimal("8.4"),
        Decimal("12.6"),
    ]
    assert analyzer.submitted_timestamps[0] == tuple(sorted(analyzer.submitted_timestamps[0]))
    assert analyzer.submitted_timestamps[1] == tuple(sorted(analyzer.submitted_timestamps[1]))
    assert analyzer.submitted_timestamps[2] == tuple(sorted(analyzer.submitted_timestamps[2]))


def frame_assessments(count, suspicious_index=None):
    return [
        {
            "frame_index": index,
            "assessment": "suspicious" if index == suspicious_index else "clear",
            "category": "nudity" if index == suspicious_index else None,
            "reason": (
                "Possible breast exposure behind a curtain."
                if index == suspicious_index
                else "No relevant content visible in this frame."
            ),
        }
        for index in range(count)
    ]


@pytest.mark.parametrize("assessment", ["clear", "context_only"])
def test_complete_missing_findings_normalizes_only_when_all_frames_are_nonqualifying(assessment):
    window = make_window(frame_count=12)
    assessments = frame_assessments(12)
    assessments[4]["assessment"] = assessment
    analyzer = SequenceAnalyzer(
        [
            {
                "decision": "complete",
                "frame_assessments": assessments,
            }
        ]
    )

    result = analyze_windows_iteratively([window], analyzer, MappingFrameProvider({}))

    assert result.windows[0].response.decision is AnalysisDecision.COMPLETE
    assert result.findings == ()
    assert result.candidates == ()


def test_complete_missing_findings_does_not_hide_a_qualifying_assessment():
    window = make_window(frame_count=12)
    assessments = frame_assessments(12)
    assessments[4] = {
        "frame_index": 4,
        "assessment": "qualifying",
        "category": "gore",
        "reason": "Graphic blood and tissue damage are visible.",
    }
    analyzer = SequenceAnalyzer(
        [
            {
                "decision": "complete",
                "frame_assessments": assessments,
            }
        ]
    )

    with pytest.raises(AnalyzerResponseError, match="missing fields: findings"):
        analyze_windows_iteratively([window], analyzer, MappingFrameProvider({}))


def test_complete_missing_findings_still_triggers_follow_up_for_suspicious_frames():
    window = make_window(frame_count=12)
    analyzer = SequenceAnalyzer(
        [
            {
                "decision": "complete",
                "frame_assessments": frame_assessments(12, suspicious_index=3),
            },
            {
                "decision": "complete",
                "frame_assessments": frame_assessments(13),
                "findings": [],
            },
        ]
    )
    provider = MappingFrameProvider(
        {
            Decimal("1.35"): [make_frame(100, "1.4")],
        }
    )

    result = analyze_windows_iteratively([window], analyzer, provider)

    assert analyzer.frame_counts == [12, 13]
    assert [request.timestamp for request in provider.calls] == [Decimal("1.35")]
    assert result.windows[0].response.decision is AnalysisDecision.UNCERTAIN
    assert len(result.candidates) == 1


def test_alien_style_suspicious_assessment_requires_non_null_category():
    window = make_window(frame_count=14)
    assessments = frame_assessments(14)
    assessments[4] = {
        "frame_index": 4,
        "assessment": "suspicious",
        "category": None,
        "reason": (
            "A person is moving quickly, and the motion blur makes it difficult "
            "to discern if any anatomy is exposed."
        ),
    }
    analyzer = SequenceAnalyzer(
        [
            {
                "decision": "request_more",
                "requests": [
                    {
                        "start": 8,
                        "end": 9,
                        "frame_count": 2,
                        "reason": "Inspect the potentially exposed anatomy more closely.",
                    }
                ],
            },
            {
                "decision": "complete",
                "frame_assessments": assessments,
                "findings": [],
            },
        ]
    )
    provider = MappingFrameProvider(
        {
            Decimal(8): [make_frame(100, "8.2"), make_frame(101, "8.4")],
        }
    )

    with pytest.raises(
        AnalyzerResponseError,
        match="Suspicious assessment requires a non-null category",
    ):
        analyze_windows_iteratively([window], analyzer, provider)

    # The malformed follow-up must not be silently reclassified or trigger
    # further sampling using a category guessed by the pipeline.
    assert analyzer.frame_counts == [12, 14]
    assert len(provider.calls) == 1


def test_suspicious_assessment_forces_sampling_even_when_model_says_complete():
    window = make_window(frame_count=12)
    analyzer = SequenceAnalyzer(
        [
            {
                "decision": "complete",
                "frame_assessments": frame_assessments(12, suspicious_index=3),
                "findings": [],
            },
            {"decision": "complete", "frame_assessments": frame_assessments(13), "findings": []},
        ]
    )
    provider = MappingFrameProvider(
        {
            Decimal("1.35"): [make_frame(100, "1.4")],
        }
    )

    result = analyze_windows_iteratively([window], analyzer, provider)

    assert analyzer.frame_counts == [12, 13]
    assert [call.timestamp for call in provider.calls] == [Decimal("1.35")]
    assert result.windows[0].response.decision is AnalysisDecision.UNCERTAIN
    assert len(result.candidates) == 1


def test_malformed_complete_with_extra_uncertain_candidates_recovers_suspicious_sampling():
    window = make_window(frame_count=12)
    analyzer = SequenceAnalyzer(
        [
            {
                "decision": "complete",
                "frame_assessments": frame_assessments(12, suspicious_index=3),
                "findings": [],
                "uncertain_candidates": [
                    {
                        "category": "nudity",
                        "subcategory": "female_breast",
                        "reason": "The model emitted a non-contract field.",
                        "frame_indices": [3],
                    }
                ],
            },
            {
                "decision": "complete",
                "frame_assessments": frame_assessments(13),
                "findings": [],
            },
        ]
    )
    provider = MappingFrameProvider(
        {
            Decimal("1.35"): [make_frame(100, "1.4")],
        }
    )

    result = analyze_windows_iteratively([window], analyzer, provider)

    assert analyzer.frame_counts == [12, 13]
    assert [request.timestamp for request in provider.calls] == [Decimal("1.35")]
    assert result.windows[0].response.decision is AnalysisDecision.UNCERTAIN
    assert len(result.candidates) == 1


def test_invalid_overlapping_oversized_request_falls_back_to_suspicious_sampling():
    window = make_window(frame_count=12)
    analyzer = SequenceAnalyzer(
        [
            {
                "decision": "request_more",
                "frame_assessments": frame_assessments(12, suspicious_index=3),
                "requests": [
                    {
                        "start": 1,
                        "end": 4,
                        "frame_count": 5,
                        "reason": "Inspect the obscured shower scene.",
                    }
                ],
            },
            {"decision": "complete", "findings": []},
        ]
    )
    provider = MappingFrameProvider(
        {
            Decimal("1.35"): [make_frame(100, "1.35")],
            Decimal("1.85"): [make_frame(101, "1.85")],
        }
    )

    result = analyze_windows_iteratively([window], analyzer, provider)

    assert analyzer.frame_counts == [12, 13]
    assert [request.timestamp for request in provider.calls] == [Decimal("1.35")]
    assert result.windows[0].response.decision is AnalysisDecision.UNCERTAIN
    assert len(result.candidates) == 1


def test_extra_out_of_range_frame_assessment_is_ignored_without_shifting_real_frames():
    window = make_window(frame_count=12)
    assessments = frame_assessments(12)
    assessments.append(
        {
            "frame_index": 12,
            "assessment": "clear",
            "category": None,
            "reason": "Extra hallucinated frame not present in the supplied images.",
        }
    )
    analyzer = SequenceAnalyzer(
        [
            {
                "decision": "request_more",
                "frame_assessments": assessments,
                "requests": [
                    {"timestamp": 2.25, "reason": "Inspect a potentially ambiguous moment."}
                ],
            },
            {"decision": "complete", "findings": []},
        ]
    )
    provider = MappingFrameProvider(
        {
            Decimal("2.25"): [make_frame(100, "2.3")],
        }
    )

    result = analyze_windows_iteratively([window], analyzer, provider)

    assert analyzer.frame_counts == [12, 13]
    assert [request.timestamp for request in provider.calls] == [Decimal("2.25")]
    assert result.windows[0].response.decision is AnalysisDecision.COMPLETE


def test_frame_assessments_must_cover_every_supplied_image_exactly_once():
    window = make_window(frame_count=12)
    assessments = frame_assessments(11)
    assessments.append(
        {
            "frame_index": 12,
            "assessment": "clear",
            "category": None,
            "reason": "Extra hallucinated frame cannot replace a missing supplied frame.",
        }
    )
    analyzer = SequenceAnalyzer(
        [
            {
                "decision": "complete",
                "frame_assessments": assessments,
                "findings": [],
            }
        ]
    )

    with pytest.raises(AnalyzerResponseError, match="missing"):
        analyze_windows_iteratively([window], analyzer, MappingFrameProvider({}))


def test_suspicious_assessment_becomes_candidate_when_budget_is_exhausted():
    window = make_window(frame_count=12)
    analyzer = SequenceAnalyzer(
        [
            {
                "decision": "request_more",
                "requests": [
                    {
                        "start": 8,
                        "end": 9,
                        "frame_count": 4,
                        "reason": "Inspect an initially ambiguous scene.",
                    }
                ],
            },
            {
                "decision": "complete",
                "frame_assessments": frame_assessments(16, suspicious_index=5),
                "findings": [],
            },
        ]
    )
    extracted = [make_frame(100 + i, str(Decimal("8.1") + Decimal(i) / 10)) for i in range(4)]
    provider = MappingFrameProvider({Decimal(8): extracted})

    result = analyze_windows_iteratively([window], analyzer, provider)

    assert analyzer.frame_counts == [12, 16]
    assert result.windows[0].response.decision is AnalysisDecision.UNCERTAIN
    assert len(result.candidates) == 1
    assert result.candidates[0].reason.startswith("Unresolved suspicious frame")
    assert result.candidates[0].evidence_frames[0].sample_index == 5


def test_clear_reason_describing_possible_toplessness_is_normalized_to_suspicious():
    window = make_window(frame_count=12)
    assessments = frame_assessments(12)
    assessments[0] = {
        "frame_index": 0,
        "assessment": "clear",
        "category": None,
        "reason": "She appears to be topless, but the angle makes breast visibility difficult to confirm.",
    }
    analyzer = SequenceAnalyzer(
        [
            {"decision": "complete", "frame_assessments": assessments, "findings": []},
            {"decision": "complete", "frame_assessments": frame_assessments(13), "findings": []},
        ]
    )
    provider = MappingFrameProvider(
        {
            Decimal("0.35"): [make_frame(100, "0.36")],
        }
    )

    result = analyze_windows_iteratively([window], analyzer, provider)

    assert len(provider.calls) == 1
    assert result.windows[0].response.decision is AnalysisDecision.UNCERTAIN
    assert len(result.candidates) == 1
    assert result.candidates[0].category.value == "nudity"


def test_suspicious_evidence_from_first_round_survives_later_clear_reassessment():
    window = make_window(frame_count=12)
    analyzer = SequenceAnalyzer(
        [
            {
                "decision": "complete",
                "frame_assessments": frame_assessments(12, suspicious_index=3),
                "findings": [],
            },
            {"decision": "complete", "frame_assessments": frame_assessments(13), "findings": []},
        ]
    )
    provider = MappingFrameProvider(
        {
            Decimal("1.35"): [make_frame(100, "1.4")],
        }
    )

    result = analyze_windows_iteratively([window], analyzer, provider)

    candidate = result.candidates[0]
    assert result.windows[0].response.decision is AnalysisDecision.UNCERTAIN
    assert candidate.evidence_frames[0].timestamp == Decimal("1.6")
    assert candidate.evidence_frames[0].sample_index == 4


def test_follow_up_sampling_spreads_requests_across_suspicious_timeline():
    window = make_window(frame_count=12)
    assessments = frame_assessments(12)
    for index in (1, 3, 5, 7, 9):
        assessments[index] = {
            "frame_index": index,
            "assessment": "suspicious",
            "category": "nudity",
            "reason": "Possible breast exposure is obscured.",
        }
    analyzer = SequenceAnalyzer(
        [
            {"decision": "complete", "frame_assessments": assessments, "findings": []},
            {"decision": "complete", "frame_assessments": frame_assessments(16), "findings": []},
        ]
    )
    # The selected targets should represent distinct early, middle, and late
    # portions of the suspicious interval, rather than adjacent early frames.
    targets = [Decimal("0.35"), Decimal("1.35"), Decimal("2.35"), Decimal("4.35")]
    provider = MappingFrameProvider(
        {
            target: [make_frame(100 + i, str(target + Decimal("0.01")))]
            for i, target in enumerate(targets)
        }
    )

    analyze_windows_iteratively([window], analyzer, provider)

    actual = [call.timestamp for call in provider.calls]
    assert len(actual) == 4
    assert actual == sorted(actual)
    assert actual[0] < Decimal(2)
    assert actual[-1] > Decimal(3)


def test_iterative_pipeline_keeps_uncertain_candidates_separate_from_findings():
    window = make_window(frame_count=12)
    analyzer = SequenceAnalyzer(
        [
            {
                "decision": "uncertain",
                "candidates": [
                    {
                        "category": "nudity",
                        "subcategory": "buttocks",
                        "reason": "Low-light image leaves anatomy unclear.",
                        "frame_indices": [7],
                    }
                ],
            }
        ]
    )
    provider = MappingFrameProvider({})

    result = analyze_windows_iteratively([window], analyzer, provider)

    assert result.findings == ()
    assert len(result.candidates) == 1
    assert result.candidates[0].reason.startswith("Low-light")


def test_iterative_pipeline_preserves_deferred_observations_and_final_window():
    first = make_window(index=0, start="0", end="15", frame_count=30)
    second = make_window(index=1, start="12", end="27", frame_count=12)
    analyzer = SequenceAnalyzer(
        [
            {
                "decision": "defer",
                "observations": [
                    {
                        "reason": "Possible event begins in the handoff overlap.",
                        "category": "gore",
                        "frame_indices": [11],
                    }
                ],
            },
            {"decision": "complete", "findings": []},
        ]
    )

    result = analyze_windows_iteratively([first, second], analyzer, MappingFrameProvider({}))

    assert len(result.observations) == 1
    assert result.observations[0].category.value == "gore"
    assert [item.response.decision for item in result.windows] == [
        AnalysisDecision.DEFER,
        AnalysisDecision.COMPLETE,
    ]


@pytest.mark.parametrize(
    ("returned_frames", "expected_message"),
    [
        ([], "returned 0 images"),
        ([make_frame(50, "8.2"), make_frame(51, "8.2")], "duplicates"),
        ([make_frame(50, "9.2"), make_frame(51, "8.2")], "outside its requested time range"),
    ],
)
def test_iterative_pipeline_rejects_invalid_frame_provider_results(
    returned_frames, expected_message
):
    window = make_window(frame_count=12)
    analyzer = SequenceAnalyzer(
        [
            {
                "decision": "request_more",
                "requests": [
                    {
                        "start": 8,
                        "end": 9,
                        "frame_count": 2,
                        "reason": "Need more detail.",
                    }
                ],
            }
        ]
    )
    provider = MappingFrameProvider({Decimal(8): returned_frames})

    with pytest.raises(AnalyzerResponseError, match=expected_message):
        analyze_windows_iteratively([window], analyzer, provider)


def test_iterative_pipeline_converts_handoff_only_finding_to_deferred_observation():
    first = make_window(index=0, start="0", end="15", frame_count=30)
    second = make_window(index=1, start="12", end="27", frame_count=12)
    analyzer = SequenceAnalyzer(
        [
            {
                "decision": "complete",
                "findings": [
                    {
                        "category": "nudity",
                        "subcategory": "female_breast",
                        "confidence": 0.95,
                        "description": "A breast is visibly exposed.",
                        "frame_indices": [11],
                    }
                ],
            },
            {"decision": "complete", "findings": []},
        ]
    )

    result = analyze_windows_iteratively([first, second], analyzer, MappingFrameProvider({}))

    first_response = result.windows[0].response
    assert first_response.decision is AnalysisDecision.DEFER
    assert first_response.findings == ()
    assert len(first_response.observations) == 1
    assert first_response.observations[0].category.value == "nudity"
    assert first_response.observations[0].subcategory.value == "female_breast"
    assert first_response.observations[0].evidence_frames[0].timestamp >= Decimal(12)
    assert len(analyzer.frame_counts) == 2


def test_iterative_pipeline_splits_mixed_finding_by_frame_ownership():
    first = make_window(index=0, start="0", end="15", frame_count=30)
    second = make_window(index=1, start="12", end="27", frame_count=12)
    analyzer = SequenceAnalyzer(
        [
            {
                "decision": "complete",
                "frame_assessments": frame_assessments(12),
                "findings": [
                    {
                        "category": "gore",
                        "confidence": 0.8,
                        "description": "Graphic injury is visible.",
                        "frame_indices": [9, 11],
                    }
                ],
            },
            {"decision": "complete", "findings": []},
        ]
    )

    result = analyze_windows_iteratively([first, second], analyzer, MappingFrameProvider({}))

    response = result.windows[0].response
    assert response.decision is AnalysisDecision.DEFER
    assert len(response.findings) == 1
    assert response.findings[0].evidence_frames[0].timestamp < Decimal(12)
    assert len(response.observations) == 1
    assert response.observations[0].evidence_frames[0].timestamp >= Decimal(12)
    assert response.findings[0].confidence == Decimal("0.8")
    assert response.findings[0].description == "Graphic injury is visible."


def test_iterative_pipeline_splits_mixed_candidate_without_promoting_handoff_evidence():
    first = make_window(index=0, start="0", end="15", frame_count=30)
    second = make_window(index=1, start="12", end="27", frame_count=12)
    analyzer = SequenceAnalyzer(
        [
            {
                "decision": "uncertain",
                "candidates": [
                    {
                        "category": "nudity",
                        "reason": "Possible exposure is unclear.",
                        "frame_indices": [9, 11],
                    }
                ],
            },
            {"decision": "complete", "findings": []},
        ]
    )

    result = analyze_windows_iteratively([first, second], analyzer, MappingFrameProvider({}))

    response = result.windows[0].response
    assert response.decision is AnalysisDecision.DEFER
    assert response.findings == ()
    assert len(response.candidates) == 1
    assert response.candidates[0].evidence_frames[0].timestamp < Decimal(12)
    assert len(response.observations) == 1
    assert response.observations[0].evidence_frames[0].timestamp >= Decimal(12)


def test_iterative_pipeline_keeps_primary_observation_uncertain_not_confirmed():
    first = make_window(index=0, start="0", end="15", frame_count=30)
    second = make_window(index=1, start="12", end="27", frame_count=12)
    analyzer = SequenceAnalyzer(
        [
            {
                "decision": "defer",
                "observations": [
                    {
                        "reason": "Possible exposure is unclear.",
                        "category": "nudity",
                        "frame_indices": [9, 11],
                    }
                ],
            },
            {"decision": "complete", "findings": []},
        ]
    )

    result = analyze_windows_iteratively([first, second], analyzer, MappingFrameProvider({}))

    response = result.windows[0].response
    assert response.decision is AnalysisDecision.DEFER
    assert response.findings == ()
    assert len(response.candidates) == 1
    assert response.candidates[0].evidence_frames[0].timestamp < Decimal(12)
    assert len(response.observations) == 1
    assert response.observations[0].evidence_frames[0].timestamp >= Decimal(12)


def test_iterative_pipeline_does_not_normalize_malformed_evidence_indices():
    first = make_window(index=0, start="0", end="15", frame_count=30)
    second = make_window(index=1, start="12", end="27", frame_count=12)
    analyzer = SequenceAnalyzer(
        [
            {
                "decision": "complete",
                "findings": [
                    {
                        "category": "gore",
                        "confidence": 0.8,
                        "description": "Graphic injury is visible.",
                        "frame_indices": [99],
                    }
                ],
            }
        ]
    )

    with pytest.raises(AnalyzerResponseError, match="outside the supplied window"):
        analyze_windows_iteratively([first, second], analyzer, MappingFrameProvider({}))


def test_iterative_pipeline_rejects_findings_owned_by_next_window():
    first = make_window(index=0, start="0", end="15", frame_count=30)
    second = make_window(index=1, start="12", end="27", frame_count=12)
    analyzer = SequenceAnalyzer(
        [
            {
                "decision": "complete",
                "findings": [
                    {
                        "category": "gore",
                        "confidence": 0.8,
                        "description": "Graphic injury begins in the handoff region.",
                        "frame_indices": [11],
                    }
                ],
            },
            {"decision": "complete", "findings": []},
        ]
    )

    result = analyze_windows_iteratively([first, second], analyzer, MappingFrameProvider({}))
    assert result.windows[0].response.decision is AnalysisDecision.DEFER
    assert len(result.observations) == 1


def test_iterative_pipeline_passes_exact_ownership_and_budget_context():
    first = make_window(index=0, start="0", end="15", frame_count=12)
    second = make_window(index=1, start="12", end="27", frame_count=12)
    analyzer = SequenceAnalyzer(
        [
            {"decision": "complete", "findings": []},
            {"decision": "complete", "findings": []},
        ]
    )

    analyze_windows_iteratively([first, second], analyzer, MappingFrameProvider({}))

    first_context, second_context = analyzer.contexts
    assert first_context.primary_region_end == Decimal(12)
    assert first_context.has_successor is True
    assert first_context.remaining_image_budget == 4
    assert first_context.request_round == 0
    assert second_context.primary_region_end == Decimal(27)
    assert second_context.has_successor is False


def test_suspicious_fallback_skips_targets_that_decode_to_sampled_frames():
    window = make_window(frame_count=12)
    frames = list(window.frames)
    # Keep exactly 12 initially selected frames, with a sampled PTS 1 ms
    # after the +0.25s fallback target from the suspicious 1.6s frame.
    frames[5] = make_frame(99, "1.851")
    window = AnalysisWindow(
        index=window.index,
        time_range=window.time_range,
        frames=tuple(sorted(frames, key=lambda frame: frame.timestamp)),
    )
    analyzer = SequenceAnalyzer(
        [
            {
                "decision": "complete",
                "frame_assessments": frame_assessments(12, suspicious_index=3),
                "findings": [],
            },
            {
                "decision": "complete",
                "frame_assessments": frame_assessments(13),
                "findings": [],
            },
        ]
    )
    provider = MappingFrameProvider(
        {
            Decimal("1.35"): [make_frame(100, "1.4")],
        }
    )

    result = analyze_windows_iteratively([window], analyzer, provider)

    # The +0.25s target is 1.850s, just before sampled 1.851s. It is
    # skipped; the -0.25s target at 1.35s supplies genuinely new evidence.
    assert [request.timestamp for request in provider.calls] == [Decimal("1.35")]
    assert analyzer.frame_counts == [12, 13]
    assert result.windows[0].response.decision is AnalysisDecision.UNCERTAIN
    assert len(result.candidates) == 1


def test_timestamp_request_retries_at_a_new_offset_when_decoder_returns_duplicate():
    window = make_window(frame_count=12)
    frames = list(window.frames)
    frames[3] = make_frame(3, "1.851")
    window = AnalysisWindow(
        index=window.index,
        time_range=window.time_range,
        frames=tuple(sorted(frames, key=lambda frame: frame.timestamp)),
    )
    analyzer = SequenceAnalyzer(
        [
            {
                "decision": "request_more",
                "requests": [{"timestamp": 1.85, "reason": "Inspect the ambiguous exposure."}],
            },
            {"decision": "complete", "findings": []},
        ]
    )
    provider = MappingFrameProvider(
        {
            Decimal("1.85"): [make_frame(100, "1.851")],
            # The earlier retry target also resolves to the same sampled frame.
            Decimal("1.60"): [make_frame(102, "1.851")],
            Decimal("1.35"): [make_frame(103, "1.851")],
            Decimal("2.35"): [make_frame(101, "2.36")],
        }
    )

    result = analyze_windows_iteratively([window], analyzer, provider)

    assert [request.timestamp for request in provider.calls] == [
        Decimal("1.85"),
        Decimal("1.60"),
        Decimal("1.35"),
        Decimal("2.35"),
    ]
    assert analyzer.frame_counts == [12, 13]
    assert result.windows[0].response.decision is AnalysisDecision.COMPLETE


def test_deferred_response_can_preserve_primary_finding_and_handoff_observation():
    timestamps = (
        "0.1",
        "1.1",
        "2.1",
        "3.6",
        "5.1",
        "6.1",
        "7.1",
        "8.1",
        "9.1",
        "10.1",
        "12.6",
        "14.6",
    )
    first = AnalysisWindow(
        index=0,
        time_range=TimeRange(Decimal(0), Decimal(15)),
        frames=tuple(make_frame(i, timestamp) for i, timestamp in enumerate(timestamps)),
    )
    second = make_window(index=1, start="12", end="27", frame_count=12)
    analyzer = SequenceAnalyzer(
        [
            {
                "decision": "defer",
                "findings": [
                    {
                        "category": "gore",
                        "confidence": 0.95,
                        "description": "Graphic injury is visible in the primary region.",
                        "frame_indices": [3],
                    }
                ],
                "observations": [
                    {
                        "reason": "Possible continuation of the injury in the handoff frame.",
                        "category": "gore",
                        "frame_indices": [10],
                    }
                ],
            },
            {"decision": "complete", "findings": []},
        ]
    )

    result = analyze_windows_iteratively([first, second], analyzer, MappingFrameProvider({}))

    first_result = result.windows[0].response
    assert first_result.decision is AnalysisDecision.DEFER
    assert len(first_result.findings) == 1
    assert first_result.findings[0].evidence_frames[0].timestamp == Decimal("3.6")
    assert len(first_result.observations) == 1
    assert first_result.observations[0].evidence_frames[0].timestamp == Decimal("12.6")


@pytest.mark.parametrize("invalid_assessment", ["maybe", "gore"])
def test_invalid_assessment_value_reports_the_actual_value_and_allowed_values(invalid_assessment):
    window = make_window(frame_count=12)
    assessments = frame_assessments(12)
    assessments[7]["assessment"] = invalid_assessment
    analyzer = SequenceAnalyzer(
        [
            {
                "decision": "complete",
                "frame_assessments": assessments,
                "findings": [],
            }
        ]
    )

    with pytest.raises(
        AnalyzerResponseError,
        match=rf"Frame 7 has invalid assessment value '{invalid_assessment}'.*qualifying.*suspicious",
    ):
        analyze_windows_iteratively([window], analyzer, MappingFrameProvider({}))


def test_non_string_frame_assessment_is_reported_without_type_error():
    window = make_window(frame_count=12)
    assessments = frame_assessments(12)
    assessments[7]["assessment"] = ["clear"]
    analyzer = SequenceAnalyzer(
        [
            {
                "decision": "complete",
                "frame_assessments": assessments,
                "findings": [],
            }
        ]
    )

    with pytest.raises(
        AnalyzerResponseError,
        match=r"Frame 7 has invalid assessment value \['clear'\]",
    ):
        analyze_windows_iteratively([window], analyzer, MappingFrameProvider({}))


def test_complete_response_accepts_empty_observations_list():
    window = make_window(frame_count=12)

    response = parse_iterative_analyzer_response(
        {"decision": "complete", "findings": [], "observations": []},
        window,
        primary_region_end=Decimal(15),
        has_successor=False,
    )

    assert response.decision is AnalysisDecision.COMPLETE
    assert response.findings == ()
    assert response.observations == ()


def test_complete_response_rejects_nonempty_observations():
    window = make_window(frame_count=12)

    with pytest.raises(
        AnalyzerResponseError,
        match="observations.*omitted or an empty list",
    ):
        parse_iterative_analyzer_response(
            {
                "decision": "complete",
                "findings": [],
                "observations": [{"reason": "Unexpected handoff", "frame_indices": [11]}],
            },
            window,
            primary_region_end=Decimal(15),
            has_successor=False,
        )


def _alien_630s_window_pair():
    timestamps = (
        "630.100",
        "631.100",
        "632.100",
        "633.100",
        "634.100",
        "635.100",
        "636.100",
        "637.100",
        "638.100",
        "639.100",
        "640.500",
        "641.516",
    )
    first = AnalysisWindow(
        index=2036,
        time_range=TimeRange(Decimal(630), Decimal(642)),
        frames=tuple(make_frame(index, timestamp) for index, timestamp in enumerate(timestamps)),
    )
    second = make_window(index=2037, start="640", end="652", frame_count=12)
    return first, second


def test_defer_response_rejects_observation_frame_index_outside_submitted_images():
    first, _ = _alien_630s_window_pair()

    with pytest.raises(
        AnalyzerResponseError,
        match=r"Deferred observation 0 frame index 12 is outside the supplied window",
    ):
        parse_iterative_analyzer_response(
            {
                "decision": "defer",
                "observations": [
                    {
                        "reason": "A woman is visible in the hallway background.",
                        "frame_indices": [12],
                    }
                ],
            },
            first,
            primary_region_end=Decimal(640),
            has_successor=True,
        )


def test_alien_630s_complete_with_nonempty_observations_fails_without_recovery():
    first, second = _alien_630s_window_pair()
    response = {
        "decision": "complete",
        "frame_assessments": frame_assessments(12),
        "findings": [],
        "observations": [
            {
                "reason": (
                    "A woman is visible in the background of the hallway shot, "
                    "but no qualifying content is present."
                ),
                "frame_indices": [12],
            }
        ],
    }
    analyzer = SequenceAnalyzer([response])
    provider = MappingFrameProvider({})

    with pytest.raises(
        AnalyzerResponseError,
        match="observations.*omitted or an empty list",
    ):
        analyze_windows_iteratively([first, second], analyzer, provider)

    # All 12 supplied frames were assessed as clear, so the existing
    # suspicious-evidence fallback must not turn this malformed response
    # into a completion or trigger additional sampling.
    assert analyzer.frame_counts == [12]
    assert provider.calls == []


def test_defer_response_rejects_explicit_null_observation_category():
    first, _ = _alien_630s_window_pair()

    with pytest.raises(
        AnalyzerResponseError,
        match=r"Deferred observation 0 category must be a string",
    ):
        parse_iterative_analyzer_response(
            {
                "decision": "defer",
                "observations": [
                    {
                        "reason": "A woman is visible in the hallway background.",
                        "category": None,
                        "frame_indices": [11],
                    }
                ],
            },
            first,
            primary_region_end=Decimal(640),
            has_successor=True,
        )


class CorrectingSequenceAnalyzer(SequenceAnalyzer):
    def __init__(self, responses, corrected_response):
        super().__init__(responses)
        self.corrected_response = corrected_response
        self.correction_calls = []

    def correct_response(self, window, context, original_response, validation_error):
        self.correction_calls.append(
            (len(window.frames), context, original_response, str(validation_error))
        )
        return self.corrected_response


def test_invalid_uncertain_observations_get_one_correction_without_resampling():
    window = make_window()
    original = {
        "decision": "uncertain",
        "candidates": [
            {
                "category": "nudity",
                "reason": "Possible exposure is unclear.",
                "frame_indices": [0],
            }
        ],
        # Observations belong only to a defer response.
        "observations": [
            {
                "reason": "Possible content in the handoff region.",
                "frame_indices": [11],
            }
        ],
    }
    corrected = {
        "decision": "uncertain",
        "candidates": [
            {
                "category": "nudity",
                "reason": "Possible exposure is unclear.",
                "frame_indices": [0],
            }
        ],
    }
    analyzer = CorrectingSequenceAnalyzer(
        [original, {"decision": "complete", "findings": []}], corrected
    )
    provider = MappingFrameProvider({})

    result = analyze_windows_iteratively(
        [window, make_window(index=1, start="12", end="27", frame_count=12)],
        analyzer,
        provider,
    )

    assert len(analyzer.correction_calls) == 1
    frame_count, context, sent_original, error = analyzer.correction_calls[0]
    assert frame_count == 12
    assert context.primary_region_end == Decimal(12)
    assert sent_original == original
    assert "observations" in error
    assert analyzer.frame_counts == [12, 12]
    assert provider.calls == []
    assert result.windows[0].response.decision is AnalysisDecision.UNCERTAIN
    assert len(result.windows[0].response.candidates) == 1


def test_corrected_handoff_candidate_is_safely_normalized_to_deferred_observation():
    first = make_window(frame_count=12)
    second = make_window(index=1, start="5", end="20", frame_count=12)
    original = {
        "decision": "uncertain",
        "candidates": [
            {
                "category": "nudity",
                "reason": "Possible exposure is unclear.",
                "frame_indices": [0],
            }
        ],
        # This unsupported field triggers the correction path before ownership
        # normalization can run on the original response.
        "requests": [],
    }
    corrected = {
        "decision": "uncertain",
        "candidates": [
            {
                "category": "nudity",
                "reason": "Possible exposure is unclear.",
                "frame_indices": [10],
            }
        ],
    }
    analyzer = CorrectingSequenceAnalyzer(
        [original, {"decision": "complete", "findings": []}],
        corrected,
    )
    provider = MappingFrameProvider({})

    result = analyze_windows_iteratively([first, second], analyzer, provider)

    response = result.windows[0].response
    assert response.decision is AnalysisDecision.DEFER
    assert response.candidates == ()
    assert len(response.observations) == 1
    assert response.observations[0].category == "nudity"
    assert response.observations[0].evidence_frames[0].timestamp == Decimal("5.1")
    assert len(analyzer.correction_calls) == 1
    assert analyzer.frame_counts == [12, 12]
    assert provider.calls == []


def test_invalid_correction_fails_after_exactly_one_attempt():
    window = make_window()
    original = {"decision": "uncertain", "observations": []}
    corrected = {"decision": "uncertain"}  # Still missing required candidates.
    analyzer = CorrectingSequenceAnalyzer([original], corrected)

    with pytest.raises(
        AnalyzerResponseError,
        match="single response-correction attempt also failed strict validation",
    ):
        analyze_windows_iteratively([window], analyzer, MappingFrameProvider({}))

    assert len(analyzer.correction_calls) == 1
    assert analyzer.frame_counts == [12]


def test_invalid_json_response_can_be_corrected_without_resampling():
    analyzer = CorrectingSequenceAnalyzer(
        ["{not valid json"],
        {"decision": "complete", "findings": []},
    )

    result = analyze_windows_iteratively([make_window()], analyzer, MappingFrameProvider({}))

    assert len(analyzer.correction_calls) == 1
    assert "not valid JSON" in analyzer.correction_calls[0][3]
    assert analyzer.frame_counts == [12]
    assert result.windows[0].response.decision is AnalysisDecision.COMPLETE
