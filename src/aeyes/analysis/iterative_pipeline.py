from __future__ import annotations

import json
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, replace
from decimal import Decimal

from aeyes.analysis.iterative import (
    ADDITIONAL_IMAGE_BUDGET,
    INITIAL_IMAGE_BUDGET,
    MAX_ADDITIONAL_ROUNDS,
    AnalysisDecision,
    DeferredObservation,
    FrameFinding,
    FrameRequest,
    IterativeAnalysisResponse,
    UncertainCandidate,
    parse_iterative_analyzer_response,
)
from aeyes.analysis.iterative_protocol import (
    AdditionalFrameProvider,
    IterativeAnalysisContext,
    IterativeAnalyzer,
)
from aeyes.analysis.models import EvidenceFrame
from aeyes.analysis.response import AnalyzerResponseError
from aeyes.analysis.sampling_plan import select_evenly_spaced_indices
from aeyes.analysis.taxonomy import normalize_category, normalize_subcategory
from aeyes.analysis.windows import AnalysisWindow
from aeyes.video.sampler import SampledFrame

# Additional extraction selects the first decoded frame at or after its target.
# Keep fallback targets at least 50 ms before an already-sampled frame so a
# target just before that frame does not decode to the same presentation frame.
FRAME_DEDUPLICATION_WINDOW_SECONDS = Decimal("0.05")


@dataclass(frozen=True)
class WindowAnalysisResult:
    """Final validated v2 outcome for one analysis window."""

    window_index: int
    response: IterativeAnalysisResponse


@dataclass(frozen=True)
class IterativePipelineResult:
    """All per-window outcomes, retaining findings, review candidates, and handoffs."""

    windows: tuple[WindowAnalysisResult, ...]

    @property
    def findings(self) -> tuple[FrameFinding, ...]:
        return tuple(finding for result in self.windows for finding in result.response.findings)

    @property
    def candidates(self) -> tuple[UncertainCandidate, ...]:
        return tuple(
            candidate for result in self.windows for candidate in result.response.candidates
        )

    @property
    def observations(self) -> tuple[DeferredObservation, ...]:
        return tuple(
            observation for result in self.windows for observation in result.response.observations
        )


def analyze_windows_iteratively(
    windows: Iterable[AnalysisWindow],
    analyzer: IterativeAnalyzer,
    frame_provider: AdditionalFrameProvider,
    *,
    on_window_complete: Callable[[WindowAnalysisResult], None] | None = None,
) -> IterativePipelineResult:
    """Run the v2 request/response loop, retaining every supplied evidence frame.

    One-window lookahead determines ownership: the next window's start is the
    current window's handoff boundary. The legacy one-shot pipeline is separate
    and remains unchanged.
    """
    results: list[WindowAnalysisResult] = []
    for window, next_window in _with_successor(windows):
        if not window.frames:
            raise ValueError(f"Analysis window {window.index} has no sampled frames to analyze.")
        has_successor = next_window is not None
        primary_end = window.end
        if next_window is not None and next_window.start < window.end:
            if next_window.start <= window.start:
                raise ValueError("Successive analysis windows must advance in time.")
            primary_end = next_window.start

        ordered_frames = tuple(sorted(window.frames, key=lambda frame: frame.timestamp))
        frames = _reindex_frames(_select_initial_frames(ordered_frames))
        remaining_budget = ADDITIONAL_IMAGE_BUDGET
        request_round = 0
        unresolved_suspicious = []

        while True:
            submitted_window = replace(window, frames=frames)
            context = IterativeAnalysisContext(
                primary_region_end=primary_end,
                has_successor=has_successor,
                remaining_image_budget=remaining_budget,
                request_round=request_round,
            )
            raw_response = analyzer.analyze(submitted_window, context)
            preliminary_error = None
            try:
                suspicious = _suspicious_assessments(raw_response, submitted_window, primary_end)
            except AnalyzerResponseError as exc:
                # Frame-assessment and JSON validation are part of the same
                # correctable model-response contract as the decision payload.
                preliminary_error = exc
                suspicious = ()
            for item in suspicious:
                key = (item[1], item[2], item[4].timestamp)
                if all((old[1], old[2], old[4].timestamp) != key for old in unresolved_suspicious):
                    unresolved_suspicious.append(item)

            # Some vision-model responses omit the required empty findings list
            # even after explicitly assessing every supplied frame. Normalize
            # only an unambiguous clean completion: full frame-assessment
            # validation has already run above, and every assessment must be
            # clear/context_only (never qualifying or suspicious).
            try:
                payload = (
                    json.loads(raw_response) if isinstance(raw_response, str) else raw_response
                )
            except json.JSONDecodeError:
                # The strict parser below will report the malformed JSON and
                # give a response corrector one bounded opportunity to repair it.
                payload = raw_response
            if (
                isinstance(payload, Mapping)
                and payload.get("decision") == AnalysisDecision.COMPLETE.value
                and "findings" not in payload
                and not suspicious
                and isinstance(payload.get("frame_assessments"), list)
                and all(
                    isinstance(item, Mapping)
                    and item.get("assessment") in {"clear", "context_only"}
                    for item in payload["frame_assessments"]
                )
            ):
                payload = {**payload, "findings": []}

            try:
                if preliminary_error is not None:
                    raise preliminary_error
                parsed = parse_iterative_analyzer_response(
                    payload,
                    submitted_window,
                    primary_region_end=primary_end,
                    has_successor=has_successor,
                    remaining_image_budget=remaining_budget,
                    request_round=request_round,
                    already_sampled_timestamps=tuple(frame.timestamp for frame in frames),
                )
            except AnalyzerResponseError as validation_error:
                # Repair frame ownership from the submitted timestamps, not by
                # asking the vision model to reinterpret its own evidence. The
                # strict parser validates every transformed response afterward.
                ownership_error = "outside the primary region" in str(
                    validation_error
                ) or "outside the handoff region" in str(validation_error)
                normalized = (
                    _normalize_evidence_ownership(
                        payload, submitted_window, primary_end, has_successor
                    )
                    if ownership_error
                    else None
                )
                if normalized is not None:
                    try:
                        parsed = parse_iterative_analyzer_response(
                            normalized,
                            submitted_window,
                            primary_region_end=primary_end,
                            has_successor=has_successor,
                            remaining_image_budget=remaining_budget,
                            request_round=request_round,
                            already_sampled_timestamps=tuple(frame.timestamp for frame in frames),
                        )
                    except AnalyzerResponseError as normalization_error:
                        # Deterministic ownership repair can expose a second
                        # contract violation; that still gets the same bounded
                        # model-correction opportunity using the original reply.
                        validation_error = normalization_error
                        normalized = None
                if normalized is None:
                    corrector = getattr(analyzer, "correct_response", None)
                    corrected_response = (
                        corrector(
                            submitted_window,
                            context,
                            raw_response,
                            validation_error,
                        )
                        if callable(corrector)
                        else None
                    )
                    if corrected_response is not None:
                        corrected_payload = corrected_response
                        if isinstance(corrected_response, str):
                            try:
                                corrected_payload = json.loads(corrected_response)
                            except json.JSONDecodeError:
                                # Let the strict response validator report malformed
                                # corrected JSON through the normal bounded-failure path.
                                pass
                        try:
                            corrected_suspicious = _suspicious_assessments(
                                corrected_response, submitted_window, primary_end
                            )
                            parsed = parse_iterative_analyzer_response(
                                corrected_payload,
                                submitted_window,
                                primary_region_end=primary_end,
                                has_successor=has_successor,
                                remaining_image_budget=remaining_budget,
                                request_round=request_round,
                                already_sampled_timestamps=tuple(
                                    frame.timestamp for frame in frames
                                ),
                            )
                        except AnalyzerResponseError as correction_error:
                            # The correction itself can expose an ownership-only
                            # violation. Apply the existing timestamp-based split
                            # to that corrected payload, then run the same strict
                            # parser again. This preserves evidence without asking
                            # the model for another correction or changing the
                            # parser's contract.
                            correction_ownership_error = "outside the primary region" in str(
                                correction_error
                            ) or "outside the handoff region" in str(correction_error)
                            normalized_correction = (
                                _normalize_evidence_ownership(
                                    corrected_payload,
                                    submitted_window,
                                    primary_end,
                                    has_successor,
                                )
                                if correction_ownership_error
                                else None
                            )
                            if normalized_correction is None:
                                raise AnalyzerResponseError(
                                    "The single response-correction attempt also failed "
                                    f"strict validation: {correction_error}"
                                ) from correction_error
                            try:
                                parsed = parse_iterative_analyzer_response(
                                    normalized_correction,
                                    submitted_window,
                                    primary_region_end=primary_end,
                                    has_successor=has_successor,
                                    remaining_image_budget=remaining_budget,
                                    request_round=request_round,
                                    already_sampled_timestamps=tuple(
                                        frame.timestamp for frame in frames
                                    ),
                                )
                            except AnalyzerResponseError as normalization_error:
                                raise AnalyzerResponseError(
                                    "The single response-correction attempt also failed "
                                    "strict validation after evidence-ownership "
                                    f"normalization: {normalization_error}"
                                ) from normalization_error
                            corrected_payload = normalized_correction
                        payload = corrected_payload
                        suspicious = corrected_suspicious
                        for item in corrected_suspicious:
                            key = (item[1], item[2], item[4].timestamp)
                            if all(
                                (old[1], old[2], old[4].timestamp) != key
                                for old in unresolved_suspicious
                            ):
                                unresolved_suspicious.append(item)
                    else:
                        # A bad model-generated request must not discard valid suspicious
                        # frame evidence. Re-parse the non-request outcome, then let AEyes
                        # generate bounded, unsampled follow-up timestamps deterministically.
                        if (
                            not suspicious
                            or not isinstance(payload, Mapping)
                            or payload.get("decision")
                            not in {
                                AnalysisDecision.COMPLETE.value,
                                AnalysisDecision.REQUEST_MORE.value,
                            }
                        ):
                            raise
                        parsed = parse_iterative_analyzer_response(
                            {"decision": AnalysisDecision.COMPLETE.value, "findings": []},
                            submitted_window,
                            primary_region_end=primary_end,
                            has_successor=has_successor,
                            remaining_image_budget=remaining_budget,
                            request_round=request_round,
                            already_sampled_timestamps=tuple(frame.timestamp for frame in frames),
                        )
            if unresolved_suspicious and parsed.decision is not AnalysisDecision.REQUEST_MORE:
                if suspicious and remaining_budget > 0 and request_round < MAX_ADDITIONAL_ROUNDS:
                    requests = _requests_for_suspicious_frames(
                        suspicious, frames, window, remaining_budget
                    )
                    if requests:
                        parsed = replace(
                            parsed, decision=AnalysisDecision.REQUEST_MORE, requests=requests
                        )
                if parsed.decision is not AnalysisDecision.REQUEST_MORE:
                    parsed = _preserve_suspicious_candidates(parsed, unresolved_suspicious, frames)
            if parsed.decision is not AnalysisDecision.REQUEST_MORE:
                completed = WindowAnalysisResult(window.index, parsed)
                results.append(completed)
                if on_window_complete is not None:
                    on_window_complete(completed)
                break

            if request_round >= MAX_ADDITIONAL_ROUNDS:
                raise AnalyzerResponseError("Maximum additional request rounds have been reached.")

            new_frames: list[SampledFrame] = []
            for request in parsed.requests:
                already_sampled = tuple(frame.timestamp for frame in frames) + tuple(
                    frame.timestamp for frame in new_frames
                )
                extracted = _extract_request_with_duplicate_recovery(
                    frame_provider, window, request, already_sampled
                )
                new_frames.extend(extracted)

            if len(new_frames) > remaining_budget:
                raise AnalyzerResponseError(
                    "Frame provider returned more images than the remaining evidence budget."
                )
            if not new_frames:
                raise AnalyzerResponseError(
                    "Frame provider returned no frames for a non-empty request."
                )

            frames = _reindex_frames(
                tuple(
                    sorted(
                        (*frames, *new_frames),
                        key=lambda frame: frame.timestamp,
                    )
                )
            )
            remaining_budget -= len(new_frames)
            request_round += 1

    return IterativePipelineResult(tuple(results))


def _normalize_evidence_ownership(payload, window, primary_end, has_successor):
    """Split structurally valid evidence by timestamp ownership without inventing evidence.

    Returns a copied response only when an ownership violation can be repaired
    without discarding or reclassifying evidence. Malformed records are left to
    the strict parser and are never normalized.
    """
    if not isinstance(payload, Mapping) or not has_successor:
        return None
    decision = payload.get("decision")
    if decision not in {
        AnalysisDecision.COMPLETE.value,
        AnalysisDecision.UNCERTAIN.value,
        AnalysisDecision.DEFER.value,
    }:
        return None
    allowed_top = {"decision", "frame_assessments", "findings", "candidates", "observations"}
    if set(payload) - allowed_top:
        return None

    def split_record(record, required, optional=()):
        if not isinstance(record, Mapping) or not required.issubset(record):
            return None
        if set(record) - required - set(optional):
            return None
        indices = record.get("frame_indices")
        if not isinstance(indices, list) or not indices:
            return None
        if any(
            isinstance(index, bool)
            or not isinstance(index, int)
            or index < 0
            or index >= len(window.frames)
            for index in indices
        ) or len(set(indices)) != len(indices):
            return None
        primary = [index for index in indices if window.frames[index].timestamp < primary_end]
        handoff = [index for index in indices if index not in primary]
        return dict(record), primary, handoff

    findings_out = []
    candidates_out = []
    observations_out = []
    changed = False

    raw_findings = payload.get("findings", [])
    raw_candidates = payload.get("candidates", [])
    raw_observations = payload.get("observations", [])
    if not all(
        isinstance(items, list) for items in (raw_findings, raw_candidates, raw_observations)
    ):
        return None

    for record in raw_findings:
        split = split_record(
            record, {"category", "confidence", "description", "frame_indices"}, {"subcategory"}
        )
        if split is None:
            return None
        item, primary, handoff = split
        if handoff:
            changed = True
            observations_out.append(
                {
                    "reason": item["description"],
                    "category": item["category"],
                    **({"subcategory": item["subcategory"]} if "subcategory" in item else {}),
                    "frame_indices": handoff,
                }
            )
        if primary:
            item["frame_indices"] = primary
            findings_out.append(item)

    for record in raw_candidates:
        split = split_record(record, {"category", "reason", "frame_indices"}, {"subcategory"})
        if split is None:
            return None
        item, primary, handoff = split
        if handoff:
            changed = True
            observations_out.append(
                {
                    "reason": item["reason"],
                    "category": item["category"],
                    **({"subcategory": item["subcategory"]} if "subcategory" in item else {}),
                    "frame_indices": handoff,
                }
            )
        if primary:
            item["frame_indices"] = primary
            candidates_out.append(item)

    for record in raw_observations:
        split = split_record(record, {"reason", "frame_indices"}, {"category", "subcategory"})
        if split is None:
            return None
        item, primary, handoff = split
        if primary:
            # An observation is not a confirmed finding. It can only become an
            # uncertain candidate when the model supplied a category.
            if not isinstance(item.get("category"), str):
                return None
            changed = True
            candidates_out.append(
                {
                    "category": item["category"],
                    "reason": item["reason"],
                    **({"subcategory": item["subcategory"]} if "subcategory" in item else {}),
                    "frame_indices": primary,
                }
            )
        if handoff:
            item["frame_indices"] = handoff
            observations_out.append(item)

    if not changed:
        return None
    if observations_out:
        if findings_out or candidates_out:
            normalized_decision = AnalysisDecision.DEFER.value
        else:
            normalized_decision = AnalysisDecision.DEFER.value
    elif candidates_out and not findings_out:
        normalized_decision = AnalysisDecision.UNCERTAIN.value
    elif candidates_out and findings_out:
        # The current response schema has no complete-with-candidates variant.
        return None
    elif findings_out:
        normalized_decision = AnalysisDecision.COMPLETE.value
    else:
        return None

    normalized = {
        "decision": normalized_decision,
        "findings": findings_out,
    }
    if normalized_decision == AnalysisDecision.UNCERTAIN.value:
        normalized = {"decision": normalized_decision, "candidates": candidates_out}
    elif normalized_decision == AnalysisDecision.DEFER.value:
        normalized["observations"] = observations_out
        if candidates_out:
            normalized["candidates"] = candidates_out
    if "frame_assessments" in payload:
        normalized["frame_assessments"] = payload["frame_assessments"]
    return normalized


def _extract_request_with_duplicate_recovery(
    frame_provider: AdditionalFrameProvider,
    window: AnalysisWindow,
    request: FrameRequest,
    already_sampled: tuple[Decimal, ...],
) -> tuple[SampledFrame, ...]:
    """Retry a timestamp request at a nearby useful offset if decoding duplicates evidence.

    The decoder selects the first presentation frame at or after a target, so
    two distinct targets can resolve to the same actual frame. Only this
    recoverable duplicate condition triggers retries; malformed provider
    results and range requests retain their strict validation behavior.
    """
    extracted = tuple(frame_provider.extract(window, request))
    try:
        _validate_extracted_frames(extracted, request, window, already_sampled)
        return extracted
    except AnalyzerResponseError as exc:
        if request.timestamp is None or "duplicates an already-sampled timestamp" not in str(exc):
            raise

    sampled = set(already_sampled)
    offsets = (Decimal("-0.25"), Decimal("0.25"), Decimal("-0.5"), Decimal("0.5"))
    for offset in offsets:
        target = request.timestamp + offset
        if not window.start <= target < window.end or target in sampled:
            continue
        # Avoid retry targets that the first-at-or-after decoder is likely to
        # resolve to an already-sampled presentation timestamp.
        if any(
            Decimal(0) <= timestamp - target <= FRAME_DEDUPLICATION_WINDOW_SECONDS
            for timestamp in sampled
        ):
            continue
        retry = replace(request, timestamp=target)
        extracted = tuple(frame_provider.extract(window, retry))
        try:
            _validate_extracted_frames(extracted, retry, window, already_sampled)
            return extracted
        except AnalyzerResponseError as exc:
            if "duplicates an already-sampled timestamp" not in str(exc):
                raise
    raise AnalyzerResponseError(
        "Additional frame request decoded to an already-sampled frame, and nearby retries "
        "did not produce unique evidence."
    )


def _suspicious_assessments(raw_response, window, primary_end):
    try:
        payload = json.loads(raw_response) if isinstance(raw_response, str) else raw_response
    except json.JSONDecodeError as exc:
        raise AnalyzerResponseError("Model response is not valid JSON.") from exc
    if not isinstance(payload, Mapping):
        return ()
    if "frame_assessments" not in payload:
        return ()
    assessments = payload["frame_assessments"]
    if not isinstance(assessments, list):
        raise AnalyzerResponseError("'frame_assessments' must be a list.")
    found = []
    allowed = {"qualifying", "suspicious", "context_only", "clear"}
    expected_indices = set(range(len(window.frames)))
    seen_indices = set()
    for item in assessments:
        if not isinstance(item, Mapping):
            raise AnalyzerResponseError("Every frame assessment must be an object.")
        index = item.get("frame_index")
        if isinstance(index, bool) or not isinstance(index, int) or index < 0:
            raise AnalyzerResponseError(
                "Every frame assessment must have a non-negative integer frame_index."
            )
        # Vision models occasionally invent an extra numbered frame after
        # correctly assessing every supplied image. Ignore only those
        # out-of-range entries; never let them shift or replace real evidence.
        if index >= len(window.frames):
            continue
        if index in seen_indices:
            raise AnalyzerResponseError(
                f"Frame assessments contain duplicate supplied frame_index {index}."
            )
        seen_indices.add(index)
        assessment = item.get("assessment")
        reason, category_raw = item.get("reason"), item.get("category")
        if assessment == "clear" and _reason_indicates_unresolved_exposure(reason):
            assessment = "suspicious"
            if category_raw is None:
                category_raw = "nudity"
        if not isinstance(assessment, str) or assessment not in allowed:
            expected = ", ".join(sorted(allowed))
            raise AnalyzerResponseError(
                f"Frame {index} has invalid assessment value {assessment!r}; "
                f"expected one of: {expected}."
            )
        if not isinstance(reason, str) or not reason.strip():
            raise AnalyzerResponseError(f"Frame {index} assessment requires a non-empty reason.")
        if category_raw is not None and not isinstance(category_raw, str):
            raise AnalyzerResponseError(f"Frame {index} category must be a string or null.")
        if assessment == "suspicious":
            if not isinstance(category_raw, str):
                raise AnalyzerResponseError("Suspicious assessment requires a non-null category.")
            try:
                category = normalize_category(category_raw)
                subcategory = normalize_subcategory(category, item.get("subcategory"))
            except (TypeError, ValueError) as exc:
                raise AnalyzerResponseError(
                    f"Invalid suspicious assessment taxonomy: {exc}"
                ) from exc
            frame = window.frames[index]
            if frame.timestamp < primary_end:
                found.append(
                    (
                        index,
                        category,
                        subcategory,
                        reason,
                        EvidenceFrame(frame.index, frame.timestamp),
                    )
                )
    if seen_indices != expected_indices:
        missing = sorted(expected_indices - seen_indices)
        raise AnalyzerResponseError(
            "Frame assessments must cover every supplied frame_index exactly once; "
            f"missing {missing}."
        )
    return tuple(found)


def _reason_indicates_unresolved_exposure(reason):
    if not isinstance(reason, str):
        return False
    text = " ".join(reason.casefold().split())
    anatomy = (
        "topless",
        "bare chest",
        "bare breast",
        "breast visibility",
        "visible breast",
        "exposed breast",
        "chest appears bare",
        "genital",
        "buttock",
    )
    uncertainty = (
        "difficult to confirm",
        "hard to confirm",
        "cannot confirm",
        "can't confirm",
        "unclear",
        "blurry",
        "blurred",
        "obscured",
        "appears to be",
        "appears bare",
        "possibly",
        "possible",
    )
    return any(term in text for term in anatomy) and any(term in text for term in uncertainty)


def _requests_for_suspicious_frames(suspicious, frames, window, remaining_budget):
    sampled = {frame.timestamp for frame in frames}
    offsets = (Decimal("-0.25"), Decimal("0.25"), Decimal("-0.5"), Decimal("0.5"))
    # Build viable targets per suspicious timestamp first. Then use farthest-
    # point selection so a cluster of adjacent suspicious frames cannot consume
    # the entire budget around one instant.
    by_center = {}
    for _, category, _, reason, evidence in suspicious:
        center = evidence.timestamp
        targets = []
        for offset in offsets:
            target = center + offset
            if not window.start <= target < window.end or target in sampled:
                continue
            if any(
                Decimal(0) <= timestamp - target <= FRAME_DEDUPLICATION_WINDOW_SECONDS
                for timestamp in sampled
            ):
                continue
            targets.append(
                FrameRequest(
                    reason=f"Investigate suspicious {category.value} frame at {center}s: {reason}",
                    timestamp=target,
                )
            )
        if targets:
            by_center.setdefault(center, targets)

    selected = []
    centers = sorted(by_center)
    while centers and len(selected) < remaining_budget:
        if not selected:
            # Start near the middle of the suspicious timeline, not at its first
            # frame, to avoid systematically spending the budget at one edge.
            center = centers[len(centers) // 2]
        else:
            center = max(
                centers,
                key=lambda value: min(abs(value - request.timestamp) for request in selected),
            )
        request = by_center[center][0]
        selected.append(request)
        centers.remove(center)
        sampled.add(request.timestamp)
    return tuple(sorted(selected, key=lambda request: request.timestamp))


def _preserve_suspicious_candidates(response, suspicious, frames):
    candidates = list(response.candidates)
    existing = {
        (candidate.category, candidate.subcategory, frame.timestamp)
        for candidate in candidates
        for frame in candidate.evidence_frames
    }
    timestamp_to_index = {frame.timestamp: frame.index for frame in frames}
    confirmed = {
        (finding.category, finding.subcategory, frame.timestamp)
        for finding in response.findings
        for frame in finding.evidence_frames
    }
    for _, category, subcategory, reason, evidence in suspicious:
        key = (category, subcategory, evidence.timestamp)
        if key in existing or key in confirmed or evidence.timestamp not in timestamp_to_index:
            continue
        candidates.append(
            UncertainCandidate(
                category=category,
                subcategory=subcategory,
                reason=f"Unresolved suspicious frame: {reason}",
                evidence_frames=(
                    EvidenceFrame(timestamp_to_index[evidence.timestamp], evidence.timestamp),
                ),
            )
        )
        existing.add(key)
    return replace(
        response,
        decision=AnalysisDecision.UNCERTAIN if candidates else response.decision,
        candidates=tuple(candidates),
        requests=(),
    )


def _with_successor(
    windows: Iterable[AnalysisWindow],
) -> Iterator[tuple[AnalysisWindow, AnalysisWindow | None]]:
    iterator = iter(windows)
    current = next(iterator, None)
    while current is not None:
        following = next(iterator, None)
        yield current, following
        current = following


def _select_initial_frames(frames: tuple[SampledFrame, ...]) -> tuple[SampledFrame, ...]:
    """Evenly select at most the initial 12 frames, preserving both endpoints."""
    indices = select_evenly_spaced_indices(len(frames), INITIAL_IMAGE_BUDGET)
    return tuple(frames[index] for index in indices)


def _reindex_frames(frames: tuple[SampledFrame, ...]) -> tuple[SampledFrame, ...]:
    """Give the submitted frame sequence unique stable evidence indices."""
    return tuple(replace(frame, index=index) for index, frame in enumerate(frames))


def _validate_extracted_frames(
    frames: tuple[SampledFrame, ...],
    request: FrameRequest,
    window: AnalysisWindow,
    already_sampled: tuple[Decimal, ...],
) -> None:
    if len(frames) != request.frame_count:
        raise AnalyzerResponseError(
            f"Frame provider returned {len(frames)} images for a request of {request.frame_count}."
        )

    seen = set(already_sampled)
    for index, frame in enumerate(frames):
        if not isinstance(frame, SampledFrame):
            raise AnalyzerResponseError("Frame provider must return SampledFrame objects.")
        timestamp = frame.timestamp
        if (
            not isinstance(timestamp, Decimal)
            or not timestamp.is_finite()
            or timestamp < window.start
            or timestamp >= window.end
        ):
            raise AnalyzerResponseError(
                f"Additional frame {index} timestamp is outside the analysis window."
            )
        if timestamp in seen:
            raise AnalyzerResponseError(
                f"Additional frame {index} duplicates an already-sampled timestamp."
            )
        seen.add(timestamp)

        if request.timestamp is not None:
            if timestamp < request.timestamp:
                raise AnalyzerResponseError(
                    f"Additional frame {index} precedes its requested timestamp."
                )
        else:
            assert request.time_range is not None
            if not request.time_range.start <= timestamp < request.time_range.end:
                raise AnalyzerResponseError(
                    f"Additional frame {index} is outside its requested time range."
                )
