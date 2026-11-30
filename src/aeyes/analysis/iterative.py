from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum
from typing import Any

from aeyes.analysis.models import EvidenceFrame, Finding
from aeyes.analysis.response import (
    AnalyzerResponseError,
    _decimal_number,
    _parse_finding,
)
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
        if isinstance(self.frame_count, bool) or not isinstance(self.frame_count, int) or self.frame_count < 1:
            raise ValueError("Frame request count must be a positive integer.")


@dataclass(frozen=True)
class UncertainCandidate:
    """A suspicious interval requiring human review, not an automatic cut."""

    category: FindingCategory
    subcategory: FindingSubcategory | None
    time_range: TimeRange
    reason: str
    evidence_frames: tuple[EvidenceFrame, ...] = ()


@dataclass(frozen=True)
class DeferredObservation:
    """A possible event in the handoff region, owned by the next window."""

    time_range: TimeRange
    reason: str
    category: FindingCategory | None = None
    subcategory: FindingSubcategory | None = None
    evidence_frames: tuple[EvidenceFrame, ...] = ()


@dataclass(frozen=True)
class IterativeAnalysisResponse:
    """One validated outcome from a v2 iterative analysis turn."""

    decision: AnalysisDecision
    findings: tuple[Finding, ...] = ()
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
    """Parse one strict v2 response and enforce its window and resource limits.

    primary_region_end marks the beginning of the trailing overlap. For the
    final window, pass has_successor=False; its entire duration is primary.
    """
    payload = _load_payload(response)
    if not isinstance(payload, Mapping):
        raise AnalyzerResponseError("Analyzer response must be a JSON object.")
    if "decision" not in payload or not isinstance(payload["decision"], str):
        raise AnalyzerResponseError("Analyzer response must contain a string 'decision'.")

    try:
        decision = AnalysisDecision(payload["decision"])
    except ValueError:
        raise AnalyzerResponseError(f"Unknown analyzer decision: {payload['decision']!r}.") from None

    if isinstance(remaining_image_budget, bool) or not isinstance(remaining_image_budget, int) or not 0 <= remaining_image_budget <= ADDITIONAL_IMAGE_BUDGET:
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
        raise AnalyzerResponseError("Primary-region end must be finite and inside the analysis window.")

    if decision is AnalysisDecision.COMPLETE:
        _require_keys(payload, {"decision", "findings"})
        raw_findings = payload["findings"]
        if not isinstance(raw_findings, list):
            raise AnalyzerResponseError("'findings' must be a list.")
        findings = tuple(_parse_finding(item, index, window) for index, item in enumerate(raw_findings))
        for index, finding in enumerate(findings):
            if finding.time_range.start >= primary_end:
                raise AnalyzerResponseError(
                    f"Finding {index} begins in the handoff region and must be deferred."
                )
        return IterativeAnalysisResponse(decision=decision, findings=findings)

    if decision is AnalysisDecision.REQUEST_MORE:
        _require_keys(payload, {"decision", "requests"})
        if request_round >= MAX_ADDITIONAL_ROUNDS:
            raise AnalyzerResponseError("Maximum additional request rounds have been reached.")
        if remaining_image_budget == 0:
            raise AnalyzerResponseError("No additional image budget remains.")
        raw_requests = payload["requests"]
        if not isinstance(raw_requests, list) or not raw_requests:
            raise AnalyzerResponseError("'requests' must be a non-empty list.")
        requests = tuple(
            _parse_frame_request(item, index, window, already_sampled_timestamps)
            for index, item in enumerate(raw_requests)
        )
        requested_count = sum(item.frame_count for item in requests)
        if requested_count > remaining_image_budget:
            raise AnalyzerResponseError(
                f"Frame requests require {requested_count} images but only "
                f"{remaining_image_budget} remain."
            )
        _reject_overlapping_requests(requests)
        return IterativeAnalysisResponse(decision=decision, requests=requests)

    if decision is AnalysisDecision.UNCERTAIN:
        _require_keys(payload, {"decision", "candidates"})
        raw_candidates = payload["candidates"]
        if not isinstance(raw_candidates, list):
            raise AnalyzerResponseError("'candidates' must be a list.")
        candidates = tuple(
            _parse_candidate(item, index, window, primary_end)
            for index, item in enumerate(raw_candidates)
        )
        return IterativeAnalysisResponse(decision=decision, candidates=candidates)

    _require_keys(payload, {"decision", "observations"})
    if not has_successor:
        raise AnalyzerResponseError("The final movie window cannot defer observations.")
    raw_observations = payload["observations"]
    if not isinstance(raw_observations, list) or not raw_observations:
        raise AnalyzerResponseError("'observations' must be a non-empty list.")
    observations = tuple(
        _parse_observation(item, index, window, primary_end)
        for index, item in enumerate(raw_observations)
    )
    return IterativeAnalysisResponse(decision=decision, observations=observations)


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
    actual = set(payload)
    missing = expected - actual
    unknown = actual - expected
    if missing:
        raise AnalyzerResponseError(f"Analyzer response is missing fields: {', '.join(sorted(missing))}.")
    if unknown:
        raise AnalyzerResponseError(f"Analyzer response contains unsupported fields: {', '.join(sorted(unknown))}.")


def _parse_frame_request(
    raw: Any,
    index: int,
    window: AnalysisWindow,
    already_sampled: Sequence[Decimal],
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
        raise AnalyzerResponseError(f"{prefix} range must be ordered and fit inside the analysis window.")
    if any(start <= timestamp < end for timestamp in already_sampled):
        raise AnalyzerResponseError(f"{prefix} range includes an already-sampled timestamp.")
    return FrameRequest(reason=reason, time_range=TimeRange(start, end), frame_count=count)


def _require_item_keys(raw: Mapping[str, Any], expected: set[str], prefix: str) -> None:
    actual = set(raw)
    if actual != expected:
        missing = expected - actual
        unknown = actual - expected
        details = []
        if missing:
            details.append(f"missing {', '.join(sorted(missing))}")
        if unknown:
            details.append(f"unsupported {', '.join(sorted(unknown))}")
        raise AnalyzerResponseError(f"{prefix} has invalid fields: {'; '.join(details)}.")


def _reject_overlapping_requests(requests: tuple[FrameRequest, ...]) -> None:
    ranges: list[tuple[Decimal, Decimal]] = []
    timestamps: set[Decimal] = set()
    for request in requests:
        if request.timestamp is not None:
            if request.timestamp in timestamps:
                raise AnalyzerResponseError("Frame requests contain a duplicate timestamp.")
            if any(start <= request.timestamp < end for start, end in ranges):
                raise AnalyzerResponseError("Frame requests contain overlapping timestamps or ranges.")
            timestamps.add(request.timestamp)
            continue

        assert request.time_range is not None
        start, end = request.time_range.start, request.time_range.end
        if any(start <= timestamp < end for timestamp in timestamps):
            raise AnalyzerResponseError("Frame requests contain overlapping timestamps or ranges.")
        if any(start < other_end and end > other_start for other_start, other_end in ranges):
            raise AnalyzerResponseError("Frame requests contain overlapping timestamps or ranges.")
        ranges.append((start, end))




def _parse_candidate(
    raw: Any,
    index: int,
    window: AnalysisWindow,
    primary_end: Decimal,
) -> UncertainCandidate:
    prefix = f"Uncertain candidate {index}"
    required = {"category", "start", "end", "reason"}
    optional = {"subcategory", "evidence_frame_indices"}
    if not isinstance(raw, Mapping):
        raise AnalyzerResponseError(f"{prefix} must be an object.")
    _validate_fields(raw, required, optional, prefix)
    start, end = _parse_observation_range(raw, prefix, window)
    if start >= primary_end:
        raise AnalyzerResponseError(
            f"{prefix} begins in the handoff region and must be deferred."
        )
    reason = _parse_reason(raw["reason"], prefix)
    category, subcategory = _parse_taxonomy(raw["category"], raw.get("subcategory"), prefix)
    evidence = _parse_evidence_frames(raw.get("evidence_frame_indices", []), prefix, window)
    return UncertainCandidate(
        category=category,
        subcategory=subcategory,
        time_range=TimeRange(start, end),
        reason=reason,
        evidence_frames=evidence,
    )


def _parse_observation(
    raw: Any,
    index: int,
    window: AnalysisWindow,
    primary_end: Decimal,
) -> DeferredObservation:
    prefix = f"Deferred observation {index}"
    required = {"start", "end", "reason"}
    optional = {"category", "subcategory", "evidence_frame_indices"}
    if not isinstance(raw, Mapping):
        raise AnalyzerResponseError(f"{prefix} must be an object.")
    _validate_fields(raw, required, optional, prefix)
    start, end = _parse_observation_range(raw, prefix, window)
    if start < primary_end:
        raise AnalyzerResponseError(
            f"{prefix} must begin in the handoff region."
        )
    reason = _parse_reason(raw["reason"], prefix)
    if "subcategory" in raw and "category" not in raw:
        raise AnalyzerResponseError(f"{prefix} cannot specify a subcategory without a category.")
    category = subcategory = None
    if "category" in raw:
        category, subcategory = _parse_taxonomy(
            raw["category"], raw.get("subcategory"), prefix
        )
    evidence = _parse_evidence_frames(raw.get("evidence_frame_indices", []), prefix, window)
    return DeferredObservation(
        time_range=TimeRange(start, end),
        reason=reason,
        category=category,
        subcategory=subcategory,
        evidence_frames=evidence,
    )


def _validate_fields(
    raw: Mapping[str, Any],
    required: set[str],
    optional: set[str],
    prefix: str,
) -> None:
    missing = required - set(raw)
    unknown = set(raw) - required - optional
    if missing or unknown:
        details = []
        if missing:
            details.append(f"missing {', '.join(sorted(missing))}")
        if unknown:
            details.append(f"unsupported {', '.join(sorted(unknown))}")
        raise AnalyzerResponseError(f"{prefix} has invalid fields: {'; '.join(details)}.")


def _parse_observation_range(
    raw: Mapping[str, Any],
    prefix: str,
    window: AnalysisWindow,
) -> tuple[Decimal, Decimal]:
    start = _decimal_number(raw["start"], f"{prefix} start")
    end = _decimal_number(raw["end"], f"{prefix} end")
    if start < window.start or end > window.end or end <= start:
        raise AnalyzerResponseError(
            f"{prefix} time range must be ordered and fit inside its analysis window."
        )
    return start, end


def _parse_reason(value: Any, prefix: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise AnalyzerResponseError(f"{prefix} reason must be a non-empty string.")
    return value


def _parse_taxonomy(
    raw_category: Any,
    raw_subcategory: Any,
    prefix: str,
) -> tuple[FindingCategory, FindingSubcategory | None]:
    if not isinstance(raw_category, str):
        raise AnalyzerResponseError(f"{prefix} category must be a string.")
    if raw_subcategory is not None and not isinstance(raw_subcategory, str):
        raise AnalyzerResponseError(f"{prefix} subcategory must be a string or null.")
    try:
        category = normalize_category(raw_category)
        subcategory = normalize_subcategory(category, raw_subcategory)
    except (TypeError, ValueError) as exc:
        raise AnalyzerResponseError(f"{prefix} has invalid taxonomy: {exc}") from exc
    return category, subcategory


def _parse_evidence_frames(
    raw_indices: Any,
    prefix: str,
    window: AnalysisWindow,
) -> tuple[EvidenceFrame, ...]:
    if not isinstance(raw_indices, list):
        raise AnalyzerResponseError(f"{prefix} evidence_frame_indices must be a list.")
    evidence: list[EvidenceFrame] = []
    seen: set[int] = set()
    for frame_index in raw_indices:
        if isinstance(frame_index, bool) or not isinstance(frame_index, int):
            raise AnalyzerResponseError(f"{prefix} evidence frame indices must be integers.")
        if frame_index < 0 or frame_index >= len(window.frames):
            raise AnalyzerResponseError(
                f"{prefix} evidence frame index {frame_index} is outside the supplied window."
            )
        if frame_index in seen:
            raise AnalyzerResponseError(
                f"{prefix} contains duplicate evidence frame index {frame_index}."
            )
        seen.add(frame_index)
        frame = window.frames[frame_index]
        evidence.append(EvidenceFrame(frame.index, frame.timestamp))
    return tuple(evidence)
