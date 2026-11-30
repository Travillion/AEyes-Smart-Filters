from __future__ import annotations

import json
from collections.abc import Mapping
from decimal import Decimal, InvalidOperation
from typing import Any

from aeyes.analysis.models import EvidenceFrame, Finding
from aeyes.analysis.windows import AnalysisWindow
from aeyes.video.timestamps import TimeRange


class AnalyzerResponseError(ValueError):
    """Raised when a model response does not match the analyzer contract."""


def parse_analyzer_response(
    response: str | Mapping[str, Any],
    window: AnalysisWindow,
) -> tuple[Finding, ...]:
    """
    Parse and validate structured analyzer output for one supplied window.

    The response uses absolute movie-timeline seconds. Evidence frame indices
    are zero-based positions in the exact frame sequence supplied to the model;
    they are converted to stable sampled-frame references here.
    """
    if isinstance(response, str):
        try:
            payload = json.loads(response)
        except json.JSONDecodeError as exc:
            raise AnalyzerResponseError(f"Analyzer response is not valid JSON: {exc.msg}.") from exc
    elif isinstance(response, Mapping):
        payload = response
    else:
        raise AnalyzerResponseError("Analyzer response must be a JSON string or object.")

    if not isinstance(payload, Mapping) or set(payload) != {"findings"}:
        raise AnalyzerResponseError("Analyzer response must contain only a 'findings' field.")

    raw_findings = payload["findings"]
    if not isinstance(raw_findings, list):
        raise AnalyzerResponseError("'findings' must be a list.")

    parsed: list[Finding] = []
    for finding_index, raw in enumerate(raw_findings):
        parsed.append(_parse_finding(raw, finding_index, window))

    return tuple(parsed)


def _parse_finding(
    raw: Any,
    finding_index: int,
    window: AnalysisWindow,
) -> Finding:
    prefix = f"Finding {finding_index}"
    required = {"category", "start", "end", "confidence", "description"}
    optional = {"subcategory", "evidence_frame_indices"}

    if not isinstance(raw, Mapping):
        raise AnalyzerResponseError(f"{prefix} must be an object.")

    keys = set(raw)
    missing = required - keys
    unknown = keys - required - optional
    if missing:
        raise AnalyzerResponseError(f"{prefix} is missing fields: {', '.join(sorted(missing))}.")
    if unknown:
        fields = ", ".join(sorted(unknown))
        raise AnalyzerResponseError(
            f"{prefix} contains unsupported fields: {fields}."
        )

    start = _decimal_number(raw["start"], f"{prefix} start")
    end = _decimal_number(raw["end"], f"{prefix} end")
    confidence = _decimal_number(raw["confidence"], f"{prefix} confidence")

    if start < window.start or end > window.end:
        raise AnalyzerResponseError(
            f"{prefix} time range must fit inside its analysis window "
            f"({window.start} to {window.end} seconds)."
        )
    if end <= start:
        raise AnalyzerResponseError(f"{prefix} end must be greater than start.")

    description = raw["description"]
    if not isinstance(description, str) or not description.strip():
        raise AnalyzerResponseError(f"{prefix} description must be a non-empty string.")

    category = raw["category"]
    if not isinstance(category, str):
        raise AnalyzerResponseError(f"{prefix} category must be a string.")

    subcategory = raw.get("subcategory")
    if subcategory is not None and not isinstance(subcategory, str):
        raise AnalyzerResponseError(f"{prefix} subcategory must be a string or null.")

    evidence_indices = raw.get("evidence_frame_indices", [])
    if not isinstance(evidence_indices, list):
        raise AnalyzerResponseError(f"{prefix} evidence_frame_indices must be a list.")

    evidence_frames: list[EvidenceFrame] = []
    seen_indices: set[int] = set()
    for frame_index in evidence_indices:
        if isinstance(frame_index, bool) or not isinstance(frame_index, int):
            raise AnalyzerResponseError(
                f"{prefix} evidence frame indices must be integers."
            )
        if frame_index < 0 or frame_index >= len(window.frames):
            raise AnalyzerResponseError(
                f"{prefix} evidence frame index {frame_index} is outside the supplied window."
            )
        if frame_index in seen_indices:
            raise AnalyzerResponseError(
                f"{prefix} contains duplicate evidence frame index {frame_index}."
            )
        seen_indices.add(frame_index)
        frame = window.frames[frame_index]
        evidence_frames.append(EvidenceFrame(frame.index, frame.timestamp))

    try:
        return Finding(
            category=category,
            subcategory=subcategory,
            time_range=TimeRange(start, end),
            confidence=confidence,
            description=description,
            evidence_frames=tuple(evidence_frames),
        )
    except (TypeError, ValueError) as exc:
        raise AnalyzerResponseError(f"{prefix} is invalid: {exc}") from exc


def _decimal_number(value: Any, field: str) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, (int, float, Decimal)):
        raise AnalyzerResponseError(f"{field} must be a JSON number.")
    try:
        result = Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise AnalyzerResponseError(f"{field} must be a finite number.") from exc
    if not result.is_finite():
        raise AnalyzerResponseError(f"{field} must be a finite number.")
    return result
