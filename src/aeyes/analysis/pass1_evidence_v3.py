from __future__ import annotations

from dataclasses import dataclass

from aeyes.analysis.models import EvidenceFrame
from aeyes.analysis.ollama_pass1_v3 import Pass1V3AnalyzerResult
from aeyes.analysis.pass1_assessment_v3 import (
    CategoryAssessment,
    parse_pass1_assessment_response,
)
from aeyes.analysis.pass1_manifest_v3 import Pass1InputManifest



@dataclass(frozen=True)
class Pass1V3FrameAssessmentEvidence:
    """Validated category assessments linked to one Python-owned sampled frame."""

    frame_id: str
    evidence_frame: EvidenceFrame
    category_assessments: tuple[CategoryAssessment, ...]


@dataclass(frozen=True)
class Pass1V3AssessmentEvidence:
    """Resolved v3 response and request manifest, with every target frame retained."""

    manifest: Pass1InputManifest
    frame_assessments: tuple[Pass1V3FrameAssessmentEvidence, ...]


def parse_pass1_v3_analyzer_result(
    result: Pass1V3AnalyzerResult,
) -> Pass1V3AssessmentEvidence:
    """Validate model output and resolve opaque IDs against its exact request manifest.

    Context-only images are never emitted as assessment evidence. Empty category
    sets are retained because they represent the model's complete assessment of
    that target frame, not a missing response.
    """
    if not isinstance(result, Pass1V3AnalyzerResult):
        raise TypeError("result must be a Pass1V3AnalyzerResult.")

    parsed = parse_pass1_assessment_response(
        result.raw_response,
        result.manifest.target_frame_ids,
    )

    resolved = []
    for frame_assessment in parsed.frame_assessments:
        frame = result.manifest.frame_for_id(frame_assessment.frame_id)
        resolved.append(
            Pass1V3FrameAssessmentEvidence(
                frame_id=frame_assessment.frame_id,
                evidence_frame=EvidenceFrame(
                    sample_index=frame.index,
                    timestamp=frame.timestamp,
                ),
                category_assessments=frame_assessment.category_assessments,
            )
        )

    return Pass1V3AssessmentEvidence(
        manifest=result.manifest,
        frame_assessments=tuple(resolved),
    )
