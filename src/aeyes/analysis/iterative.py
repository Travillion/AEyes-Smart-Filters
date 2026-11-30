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
        if not self.reason.strip():
            raise ValueError("Frame request reason cannot be empty.")
        if (self.timestamp is None) == (self.time_range is None):
            raise ValueError("A frame request must specify either a timestamp or a range.")
        if self.timestamp is not None and self.frame_count != 1:
            raise ValueError("A timestamp request must request exactly one frame.")
        if isinstance(self.frame_count, bool) or self.frame_count < 1:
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

    primary_end = window.end if not has_successor or primary_region_end is None else primary_region_end
    if primary_end <= window.start or primary_end > window.end:
        raise AnalyzerResponseError("Primary-region end must be inside the analysis window.")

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
    intervals: list[tuple[Decimal, Decimal]] = []
    timestamps: set[Decimal] = set()
    for request in requests:
        if request.timestamp is not None:
            if request.timestamp in timestamps:
                raise AnalyzerResponseError("Frame requests contain a duplicate timestamp.")
            timestamps.add(request.timestamp)
            intervals.append((request.timestamp, request.timestamp))
        else:
            assert request.time_range is not None
            interval = (request.time_range.start, request.time_range.end)
            if any(interval[0] < other_end and interval[1] > other_start for other_start, other_end in intervals):
                raise AnalyzerResponseError("Frame requests contain overlapping timestamps or ranges.")
            intervals.append(interval)


def _parse_candidate(raw: Any, index: int, window: AnalysisWindow, primary_end: Decimal) -> UncertainCandidate:
    prefix = f"Uncertain candidate {index}"
    required = {"category", "start", "end", "reason"}
    optional = {"subcategory", "evidence_frame_indices"}
    category, subcategory, time_range, reason, evidence = _parse_observation_fields(
        raw, prefix, window, required, optional
    )
    if time_range.start >= primary_end:
        raise AnalyzerResponseError(f"{prefix} begins in the handoff region and must be deferred.")
    assert category is not None
    return UncertainCandidate(category, subcategory, time_range, reason, evidence)


def _parse_observation(raw: Any, index: int, window: AnalysisWindow, primary_end: Decimal) -> DeferredObservation:
    prefix = f"Deferred observation {index}"
    required = {"start", "end", "reason"}
    optional = {"category", "subcategory", "evidence_frame_indices"}
    category, subcategory, time_range, reason, evidence = _parse_observation_fields(
        raw, prefix, window, required, optional
    )
    if time_range.start < primary_end:
        raise AnalyzerResponseError(f"{prefix} must begin in the handoff region.")
    return DeferredObservation(time_range, reason, category, subcategory, evidence)


def _parse_observation_fields(raw: Any, prefix: str, window: AnalysisWindow, required: set[str], optional: set[str]):
    if not isinstance(raw, Mapping):
        raise AnalyzerResponseError(f"{prefix} must be an object.")
    keys = set(raw)
    if required - keys or keys - required - optional:
        details = []
        if required - keys:
            details.append(f"missing {', '.join(sorted(required - keys))}")
        if keys - required - optional:
            details.append(f"unsupported {', '.join(sorted(keys - required - optional))}")
        raise AnalyzerResponseError(f"{prefix} has invalid fields: {'; '.join(details)}.")

    start = _decimal_number(raw["start"], f"{prefix} start")
    end = _decimal_number(raw["end"], f"{prefix} end")
    if start < window.start or end > window.end or end <= start:
        raise AnalyzerResponseError(f"{prefix} range must be ordered and fit inside the analysis window.")
    reason = raw["reason"]
    if not isinstance(reason, str) or not reason.strip():
        raise AnalyzerResponseError(f"{prefix} reason must be a non-empty string.")

    category_raw = raw.get("category")
    subcategory_raw = raw.get("subcategory")
    if category_raw is None:
        if subcategory_raw is not None:
            raise AnalyzerResponseError(f"{prefix} cannot specify a subcategory without a category.")
        category = subcategory = None
    else:
        if not isinstance(category_raw, str):
            raise AnalyzerResponseError(f"{prefix} category must be a string.")
        if subcategory_raw is not None and not isinstance(subcategory_raw, str):
            raise AnalyzerResponseError(f"{prefix} subcategory must be a string or null.")
        try:
            category = normalize_category(category_raw)
            subcategory = normalize_subcategory(category, subcategory_raw)
        except (TypeError, ValueError) as exc:
            raise AnalyzerResponseError(f"{prefix} has an invalid taxonomy label: {exc}") from exc

    evidence_indices = raw.get("evidence_frame_indices", [])
    if not isinstance(evidence_indices, list):
        raise AnalyzerResponseError(f"{prefix} evidence_frame_indices must be a list.")
    evidence: list[EvidenceFrame] = []
    seen: set[int] = set()
    for frame_index in evidence_indices:
        if isinstance(frame_index, bool) or not isinstance(frame_index, int):
            raise AnalyzerResponseError(f"{prefix} evidence indices must be integers.")
        if frame_index < 0 or frame_index >= len(window.frames):
            raise AnalyzerResponseError(f"{prefix} evidence frame index {frame_index} is outside supplied frames.")
        if frame_index in seen:
            raise AnalyzerResponseError(f"{prefix} contains duplicate evidence frame index {frame_index}.")
        seen.add(frame_index)
        frame = window.frames[frame_index]
        evidence.append(EvidenceFrame(frame.index, frame.timestamp))
    return category, subcategory, TimeRange(start, end), reason, tuple(evidence)
