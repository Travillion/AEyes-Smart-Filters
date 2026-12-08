from decimal import Decimal
from fractions import Fraction

import numpy as np
import pytest

from aeyes.analysis.models import EvidenceFrame
from aeyes.analysis.ollama_pass1_v3 import Pass1V3AnalyzerResult
from aeyes.analysis.pass1_assessment_v3 import (
    AssessmentContractError,
    AssessmentValue,
    CategoryAssessment,
)
from aeyes.analysis.pass1_evidence_v3 import (
    Pass1V3AssessmentEvidence,
    Pass1V3FrameAssessmentEvidence,
    parse_pass1_v3_analyzer_result,
)
from aeyes.analysis.pass1_manifest_v3 import build_pass1_input_manifest
from aeyes.analysis.taxonomy import FindingCategory
from aeyes.analysis.windows import AnalysisWindow
from aeyes.video.sampler import SampledFrame
from aeyes.video.timestamps import TimeRange


def make_frame(index: int, timestamp: str) -> SampledFrame:
    return SampledFrame(
        index=index,
        requested_timestamp=Decimal(timestamp),
        timestamp=Decimal(timestamp),
        pts=index,
        time_base=Fraction(1, 1000),
        width=2,
        height=2,
        image=np.full((2, 2, 3), index, dtype=np.uint8),
    )


def make_result(raw_response: str) -> Pass1V3AnalyzerResult:
    frames = (
        make_frame(17, "1.25"),
        make_frame(23, "4.5"),
        make_frame(31, "8.75"),
    )
    window = AnalysisWindow(
        index=2,
        time_range=TimeRange(Decimal(0), Decimal(12)),
        frames=frames,
    )
    manifest = build_pass1_input_manifest(
        window,
        primary_region_end=Decimal(6),
    )
    return Pass1V3AnalyzerResult(raw_response=raw_response, manifest=manifest)


def test_resolver_maps_target_ids_to_exact_sampled_frame_evidence_and_ignores_context():
    result = make_result(
        """
        {
          "frame_assessments": [
            {"frame_id": "F001", "category_assessments": []},
            {
              "frame_id": "F002",
              "category_assessments": [
                {
                  "category": "nudity",
                  "assessment": "suspicious",
                  "reason": "Possible exposure is partly obscured."
                },
                {
                  "category": "gore",
                  "assessment": "qualifying",
                  "reason": "Blood is visibly spraying from an injury."
                }
              ]
            }
          ]
        }
        """
    )

    resolved = parse_pass1_v3_analyzer_result(result)

    assert isinstance(resolved, Pass1V3AssessmentEvidence)
    assert resolved.manifest is result.manifest
    assert resolved.frame_assessments == (
        Pass1V3FrameAssessmentEvidence(
            frame_id="F001",
            evidence_frame=EvidenceFrame(17, Decimal("1.25")),
            category_assessments=(),
        ),
        Pass1V3FrameAssessmentEvidence(
            frame_id="F002",
            evidence_frame=EvidenceFrame(23, Decimal("4.5")),
            category_assessments=(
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
    assert all(
        item.evidence_frame.sample_index != 31
        for item in resolved.frame_assessments
    )


def test_resolver_preserves_all_empty_target_assessments():
    result = make_result(
        """
        {
          "frame_assessments": [
            {"frame_id": "F001", "category_assessments": []},
            {"frame_id": "F002", "category_assessments": []}
          ]
        }
        """
    )

    resolved = parse_pass1_v3_analyzer_result(result)

    assert len(resolved.frame_assessments) == 2
    assert all(not item.category_assessments for item in resolved.frame_assessments)


def test_resolver_propagates_strict_contract_errors():
    result = make_result(
        """
        {
          "frame_assessments": [
            {"frame_id": "F002", "category_assessments": []},
            {"frame_id": "F001", "category_assessments": []}
          ]
        }
        """
    )

    with pytest.raises(AssessmentContractError) as exc_info:
        parse_pass1_v3_analyzer_result(result)

    assert exc_info.value.error_class == "frame_coverage"


def test_resolver_rejects_non_analyzer_result():
    with pytest.raises(TypeError, match="Pass1V3AnalyzerResult"):
        parse_pass1_v3_analyzer_result("not an analyzer result")
