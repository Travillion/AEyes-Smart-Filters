from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum
from typing import Any

from aeyes.analysis.models import EvidenceFrame
from aeyes.analysis.response import AnalyzerResponseError, _decimal_number
from aeyes.analysis.taxonomy import (
    FindingCategory,
    FindingSubcategory,
    normalize_category,
    normalize_subcategory,
)
from aeyes.analysis.windows import AnalysisWindow
from aeyes.video.timestamps import TimeRange

INITIAL_IMAGE_BUDGET = 12
ADDITIONAL_IMAGE_BUDGET = 4
MAX_ADDITIONAL_ROUNDS = 2


class AnalysisDecision(StrEnum):
    COMPLETE = "complete"
    REQUEST_MORE = "request_more"
    UNCERTAIN = "uncertain"
    DEFER = "defer"


@dataclass(frozen=True)
class FrameRequest:
    """A bounded request for AEyes to extract additional movie frames."""

    reason: str
    timestamp: Decimal | None = None
    time_range: TimeRange | None = None
    frame_count: int = 1

    def __post_init__(self) -> None:
        if not isinstance(self.reason, str) or not self.reason.strip():
            raise ValueError("Frame request reason cannot be empty.")
        if (self.timestamp is None) == (self.time_range is None):
            raise ValueError("A frame request must specify either a timestamp or a range.")
        if self.timestamp is not None:
            if not self.timestamp.is_finite() or self.timestamp < 0:
                raise ValueError("Frame request timestamp must be finite and non-negative.")
            if self.frame_count != 1:
                raise ValueError("A timestamp request must request exactly one frame.")
        if (
            isinstance(self.frame_count, bool)
            or not isinstance(self.frame_count, int)
            or self.frame_count < 1
        ):
            raise ValueError("Frame request count must be a positive integer.")


@dataclass(frozen=True)
class FrameFinding:
    """Confirmed objectionable content visible in one or more specific sampled frames."""

    category: FindingCategory
    subcategory: FindingSubcategory | None
    confidence: Decimal
    description: str
    evidence_frames: tuple[EvidenceFrame, ...]


@dataclass(frozen=True)
class UncertainCandidate:
    """A suspicious frame-level candidate requiring human review."""

    category: FindingCategory
    subcategory: FindingSubcategory | None
    reason: str
    evidence_frames: tuple[EvidenceFrame, ...]


@dataclass(frozen=True)
class DeferredObservation:
    """A possible frame-level event in the handoff region, owned by the next window."""

    reason: str
    category: FindingCategory | None = None
    subcategory: FindingSubcategory | None = None
    evidence_frames: tuple[EvidenceFrame, ...] = ()


@dataclass(frozen=True)
class IterativeAnalysisResponse:
    """One validated outcome from a v2 frame-level iterative analysis turn."""

    decision: AnalysisDecision
    findings: tuple[FrameFinding, ...] = ()
    requests: tuple[FrameRequest, ...] = ()
    candidates: tuple[UncertainCandidate, ...] = ()
    observations: tuple[DeferredObservation, ...] = ()


def parse_iterative_analyzer_response(
    response: str | Mapping[str, Any],
    window: AnalysisWindow,
    *,
    primary_region_end: Decimal | None = None,
    has_successor: bool = True,
    remaining_image_budget: int = ADDITIONAL_IMAGE_BUDGET,
    request_round: int = 0,
    already_sampled_timestamps: Sequence[Decimal] = (),
) -> IterativeAnalysisResponse:
    """Parse a strict frame-level response and enforce window/resource ownership."""
    payload = _load_payload(response)
    if not isinstance(payload, Mapping):
        raise AnalyzerResponseError("Analyzer response must be a JSON object.")
    if not isinstance(payload.get("decision"), str):
        raise AnalyzerResponseError("Analyzer response must contain a string 'decision'.")
    try:
        decision = AnalysisDecision(payload["decision"])
    except ValueError:
        raise AnalyzerResponseError(
            f"Unknown analyzer decision: {payload['decision']!r}."
        ) from None

    if (
        isinstance(remaining_image_budget, bool)
        or not isinstance(remaining_image_budget, int)
        or not 0 <= remaining_image_budget <= ADDITIONAL_IMAGE_BUDGET
    ):
        raise AnalyzerResponseError("Remaining image budget must be an integer from 0 through 4.")
    if isinstance(request_round, bool) or not isinstance(request_round, int) or request_round < 0:
        raise AnalyzerResponseError("Request round must be a non-negative integer.")
    if not isinstance(has_successor, bool):
        raise AnalyzerResponseError("has_successor must be a boolean.")
    if has_successor and primary_region_end is None:
        raise AnalyzerResponseError(
            "primary_region_end is required when the window has a successor."
        )
    primary_end = window.end if not has_successor else primary_region_end
    assert primary_end is not None
    if not primary_end.is_finite() or primary_end <= window.start or primary_end > window.end:
        raise AnalyzerResponseError(
            "Primary-region end must be finite and inside the analysis window."
        )

    if decision is AnalysisDecision.COMPLETE:
        expected = {"decision", "findings"}
        if "observations" in payload:
            if payload["observations"] != []:
                raise AnalyzerResponseError(
                    "'observations' must be omitted or an empty list for a complete response."
                )
            expected.add("observations")
        _require_keys(payload, expected)
        if not isinstance(payload["findings"], list):
            raise AnalyzerResponseError("'findings' must be a list.")
        findings = tuple(
            _parse_finding(item, i, window, primary_end)
            for i, item in enumerate(payload["findings"])
        )
        return IterativeAnalysisResponse(decision=decision, findings=findings)

    if decision is AnalysisDecision.REQUEST_MORE:
        _require_keys(payload, {"decision", "requests"})
        if request_round >= MAX_ADDITIONAL_ROUNDS:
            raise AnalyzerResponseError("Maximum additional request rounds have been reached.")
        if remaining_image_budget == 0:
            raise AnalyzerResponseError("No additional image budget remains.")
        raw = payload["requests"]
        if not isinstance(raw, list) or not raw:
            raise AnalyzerResponseError("'requests' must be a non-empty list.")
        requests = tuple(
            _parse_frame_request(x, i, window, already_sampled_timestamps)
            for i, x in enumerate(raw)
        )
        if sum(x.frame_count for x in requests) > remaining_image_budget:
            raise AnalyzerResponseError("Frame requests exceed the remaining image budget.")
        _reject_overlapping_requests(requests)
        return IterativeAnalysisResponse(decision=decision, requests=requests)

    if decision is AnalysisDecision.UNCERTAIN:
        _require_keys(payload, {"decision", "candidates"})
        if not isinstance(payload["candidates"], list):
            raise AnalyzerResponseError("'candidates' must be a list.")
        candidates = tuple(
            _parse_candidate(x, i, window, primary_end) for i, x in enumerate(payload["candidates"])
        )
        return IterativeAnalysisResponse(decision=decision, candidates=candidates)

    expected = {"decision", "observations"}
    if "findings" in payload:
        expected.add("findings")
    if "candidates" in payload:
        expected.add("candidates")
    _require_keys(payload, expected)
    if not has_successor:
        raise AnalyzerResponseError("The final movie window cannot defer observations.")
    raw = payload["observations"]
    if not isinstance(raw, list) or not raw:
        raise AnalyzerResponseError("'observations' must be a non-empty list.")
    observations = tuple(_parse_observation(x, i, window, primary_end) for i, x in enumerate(raw))
    raw_findings = payload.get("findings", [])
    if not isinstance(raw_findings, list):
        raise AnalyzerResponseError(
            "'findings' must be a list when supplied with deferred observations."
        )
    findings = tuple(_parse_finding(x, i, window, primary_end) for i, x in enumerate(raw_findings))
    raw_candidates = payload.get("candidates", [])
    if not isinstance(raw_candidates, list):
        raise AnalyzerResponseError(
            "'candidates' must be a list when supplied with deferred observations."
        )
    candidates = tuple(
        _parse_candidate(x, i, window, primary_end) for i, x in enumerate(raw_candidates)
    )
    return IterativeAnalysisResponse(
        decision=decision,
        findings=findings,
        candidates=candidates,
        observations=observations,
    )


def _load_payload(response: str | Mapping[str, Any]) -> Any:
    if isinstance(response, str):
        try:
            return json.loads(response)
        except json.JSONDecodeError as exc:
            raise AnalyzerResponseError(f"Analyzer response is not valid JSON: {exc.msg}.") from exc
    if isinstance(response, Mapping):
        return response
    raise AnalyzerResponseError("Analyzer response must be a JSON string or object.")


def _require_keys(payload: Mapping[str, Any], expected: set[str]) -> None:
    missing, unknown = expected - set(payload), set(payload) - expected - {"frame_assessments"}
    if missing:
        raise AnalyzerResponseError(
            f"Analyzer response is missing fields: {', '.join(sorted(missing))}."
        )
    if unknown:
        raise AnalyzerResponseError(
            f"Analyzer response contains unsupported fields: {', '.join(sorted(unknown))}."
        )


def _require_item_keys(raw: Mapping[str, Any], expected: set[str], prefix: str) -> None:
    missing, unknown = expected - set(raw), set(raw) - expected
    if missing or unknown:
        details = []
        if missing:
            details.append(f"missing {', '.join(sorted(missing))}")
        if unknown:
            details.append(f"unsupported {', '.join(sorted(unknown))}")
        raise AnalyzerResponseError(f"{prefix} has invalid fields: {'; '.join(details)}.")


def _parse_frame_request(
    raw: Any, index: int, window: AnalysisWindow, already_sampled: Sequence[Decimal]
) -> FrameRequest:
    prefix = f"Frame request {index}"
    if not isinstance(raw, Mapping):
        raise AnalyzerResponseError(f"{prefix} must be an object.")
    reason = raw.get("reason")
    if not isinstance(reason, str) or not reason.strip():
        raise AnalyzerResponseError(f"{prefix} reason must be a non-empty string.")
    if "timestamp" in raw:
        _require_item_keys(raw, {"timestamp", "reason"}, prefix)
        timestamp = _decimal_number(raw["timestamp"], f"{prefix} timestamp")
        if timestamp < window.start or timestamp >= window.end:
            raise AnalyzerResponseError(f"{prefix} timestamp must be inside the analysis window.")
        if timestamp in already_sampled:
            raise AnalyzerResponseError(f"{prefix} timestamp has already been sampled.")
        return FrameRequest(reason=reason, timestamp=timestamp)
    _require_item_keys(raw, {"start", "end", "frame_count", "reason"}, prefix)
    start = _decimal_number(raw["start"], f"{prefix} start")
    end = _decimal_number(raw["end"], f"{prefix} end")
    count = raw["frame_count"]
    if isinstance(count, bool) or not isinstance(count, int) or count < 1:
        raise AnalyzerResponseError(f"{prefix} frame_count must be a positive integer.")
    if start < window.start or end > window.end or end <= start:
        raise AnalyzerResponseError(
            f"{prefix} range must be ordered and fit inside the analysis window."
        )
    if any(start <= t < end for t in already_sampled):
        raise AnalyzerResponseError(f"{prefix} range includes an already-sampled timestamp.")
    return FrameRequest(reason=reason, time_range=TimeRange(start, end), frame_count=count)


def _reject_overlapping_requests(requests: tuple[FrameRequest, ...]) -> None:
    ranges: list[tuple[Decimal, Decimal]] = []
    timestamps: set[Decimal] = set()
    for request in requests:
        if request.timestamp is not None:
            if request.timestamp in timestamps or any(
                a <= request.timestamp < b for a, b in ranges
            ):
                raise AnalyzerResponseError(
                    "Frame requests contain overlapping timestamps or ranges."
                )
            timestamps.add(request.timestamp)
            continue
        assert request.time_range is not None
        a, b = request.time_range.start, request.time_range.end
        if any(a <= t < b for t in timestamps) or any(
            a < other_b and b > other_a for other_a, other_b in ranges
        ):
            raise AnalyzerResponseError("Frame requests contain overlapping timestamps or ranges.")
        ranges.append((a, b))


def _parse_reason(value: Any, prefix: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise AnalyzerResponseError(f"{prefix} reason must be a non-empty string.")
    return value


def _parse_taxonomy(
    category_raw: Any, subcategory_raw: Any, prefix: str
) -> tuple[FindingCategory, FindingSubcategory | None]:
    if not isinstance(category_raw, str):
        raise AnalyzerResponseError(f"{prefix} category must be a string.")
    if subcategory_raw is not None and not isinstance(subcategory_raw, str):
        raise AnalyzerResponseError(f"{prefix} subcategory must be a string or null.")
    try:
        category = normalize_category(category_raw)
        subcategory = normalize_subcategory(category, subcategory_raw)
    except (TypeError, ValueError) as exc:
        raise AnalyzerResponseError(f"{prefix} has invalid taxonomy: {exc}") from exc
    return category, subcategory


def _parse_evidence_frames(
    raw_indices: Any,
    prefix: str,
    window: AnalysisWindow,
    primary_end: Decimal,
    *,
    handoff: bool = False,
) -> tuple[EvidenceFrame, ...]:
    if not isinstance(raw_indices, list) or not raw_indices:
        raise AnalyzerResponseError(f"{prefix} frame_indices must be a non-empty list.")
    evidence: list[EvidenceFrame] = []
    seen: set[int] = set()
    for frame_index in raw_indices:
        if isinstance(frame_index, bool) or not isinstance(frame_index, int):
            raise AnalyzerResponseError(f"{prefix} frame_indices must contain integers.")
        if frame_index < 0 or frame_index >= len(window.frames):
            raise AnalyzerResponseError(
                f"{prefix} frame index {frame_index} is outside the supplied window."
            )
        if frame_index in seen:
            raise AnalyzerResponseError(f"{prefix} contains duplicate frame index {frame_index}.")
        seen.add(frame_index)
        frame = window.frames[frame_index]
        in_handoff = frame.timestamp >= primary_end
        if handoff != in_handoff:
            expected = "handoff" if handoff else "primary"
            raise AnalyzerResponseError(
                f"{prefix} references a frame outside the {expected} region."
            )
        evidence.append(EvidenceFrame(frame.index, frame.timestamp))
    return tuple(evidence)


def _parse_finding(
    raw: Any, index: int, window: AnalysisWindow, primary_end: Decimal
) -> FrameFinding:
    prefix = f"Finding {index}"
    required = {"category", "confidence", "description", "frame_indices"}
    optional = {"subcategory"}
    if not isinstance(raw, Mapping):
        raise AnalyzerResponseError(f"{prefix} must be an object.")
    _validate_fields(raw, required, optional, prefix)
    category, subcategory = _parse_taxonomy(raw["category"], raw.get("subcategory"), prefix)
    confidence = _decimal_number(raw["confidence"], f"{prefix} confidence")
    if confidence < 0 or confidence > 1:
        raise AnalyzerResponseError(f"{prefix} confidence must be between 0 and 1.")
    description = _parse_reason(raw["description"], prefix)
    evidence = _parse_evidence_frames(raw["frame_indices"], prefix, window, primary_end)
    return FrameFinding(category, subcategory, confidence, description, evidence)


def _parse_candidate(
    raw: Any, index: int, window: AnalysisWindow, primary_end: Decimal
) -> UncertainCandidate:
    prefix = f"Uncertain candidate {index}"
    required = {"category", "reason", "frame_indices"}
    optional = {"subcategory"}
    if not isinstance(raw, Mapping):
        raise AnalyzerResponseError(f"{prefix} must be an object.")
    _validate_fields(raw, required, optional, prefix)
    category, subcategory = _parse_taxonomy(raw["category"], raw.get("subcategory"), prefix)
    reason = _parse_reason(raw["reason"], prefix)
    evidence = _parse_evidence_frames(raw["frame_indices"], prefix, window, primary_end)
    return UncertainCandidate(category, subcategory, reason, evidence)


def _parse_observation(
    raw: Any, index: int, window: AnalysisWindow, primary_end: Decimal
) -> DeferredObservation:
    prefix = f"Deferred observation {index}"
    required = {"reason", "frame_indices"}
    optional = {"category", "subcategory"}
    if not isinstance(raw, Mapping):
        raise AnalyzerResponseError(f"{prefix} must be an object.")
    _validate_fields(raw, required, optional, prefix)
    if "subcategory" in raw and "category" not in raw:
        raise AnalyzerResponseError(f"{prefix} cannot specify a subcategory without a category.")
    category = subcategory = None
    if "category" in raw:
        category, subcategory = _parse_taxonomy(raw["category"], raw.get("subcategory"), prefix)
    reason = _parse_reason(raw["reason"], prefix)
    evidence = _parse_evidence_frames(
        raw["frame_indices"], prefix, window, primary_end, handoff=True
    )
    return DeferredObservation(reason, category, subcategory, evidence)


def _validate_fields(
    raw: Mapping[str, Any], required: set[str], optional: set[str], prefix: str
) -> None:
    missing, unknown = required - set(raw), set(raw) - required - optional
    if missing or unknown:
        details = []
        if missing:
            details.append(f"missing {', '.join(sorted(missing))}")
        if unknown:
            details.append(f"unsupported {', '.join(sorted(unknown))}")
        raise AnalyzerResponseError(f"{prefix} has invalid fields: {'; '.join(details)}.")
