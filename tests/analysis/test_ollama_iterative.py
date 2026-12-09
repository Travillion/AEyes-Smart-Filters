from __future__ import annotations

import json
from decimal import Decimal
from fractions import Fraction

import numpy as np
import pytest

from aeyes.analysis.iterative_protocol import IterativeAnalysisContext
from aeyes.analysis.ollama import LocalOllamaError
from aeyes.analysis.ollama_iterative import (
    CORRECTION_RESPONSE_CONTRACT,
    MAX_ITERATIVE_IMAGES,
    LocalOllamaIterativeAnalyzer,
)
from aeyes.analysis.windows import AnalysisWindow
from aeyes.video.sampler import SampledFrame
from aeyes.video.timestamps import TimeRange


def make_window(frame_count: int = 16) -> AnalysisWindow:
    frames = tuple(
        SampledFrame(
            index=index,
            requested_timestamp=Decimal(index) / 2,
            timestamp=Decimal(index) / 2,
            pts=index,
            time_base=Fraction(1, 24),
            width=4,
            height=4,
            image=np.full((4, 4, 3), index, dtype=np.uint8),
        )
        for index in range(frame_count)
    )
    return AnalysisWindow(0, TimeRange(Decimal(0), Decimal(15)), frames)


def make_context(frame_count: int = 16) -> IterativeAnalysisContext:
    return IterativeAnalysisContext(
        primary_region_end=Decimal(12),
        has_successor=True,
        remaining_image_budget=MAX_ITERATIVE_IMAGES - frame_count,
        request_round=1,
    )


def test_iterative_analyzer_sends_all_accumulated_frames_in_exact_order(monkeypatch):
    analyzer = LocalOllamaIterativeAnalyzer()
    captured = {}
    monkeypatch.setattr(
        "aeyes.analysis.ollama_iterative._encode_image",
        lambda image, max_side, quality: f"encoded-{int(image[0, 0, 0])}",
    )
    raw = json.dumps({"decision": "complete", "findings": []})

    def fake_request(method, path, payload=None):
        captured["payload"] = payload
        return {"message": {"content": raw}}

    monkeypatch.setattr(analyzer, "_request_json", fake_request)
    result = analyzer.analyze(make_window(), make_context())

    payload = captured["payload"]
    assert result == raw
    assert payload["model"] == analyzer.model
    assert payload["format"] == "json"
    assert payload["think"] is False
    assert payload["options"] == {"temperature": 0}
    assert payload["messages"][1]["images"] == [f"encoded-{index}" for index in range(16)]
    prompt = payload["messages"][1]["content"]
    assert "Primary region ends at: 12 seconds" in prompt
    assert "Additional-image budget remaining: 0" in prompt
    assert "Frame 15: timestamp 7.5 seconds" in prompt
    assert "VALID FRAME INDEX RANGE: 0 through 15, inclusive." in prompt
    assert (
        "Total image count: 16. That number is the image count, NOT a valid frame index." in prompt
    )
    assert "Assess all accumulated images together" in " ".join(prompt.split())
    from aeyes.analysis.ollama_iterative import ITERATIVE_SYSTEM_PROMPT

    assert "Never infer a start time, end time, duration" in ITERATIVE_SYSTEM_PROMPT
    assert "Interpret the complete ordered sequence" in ITERATIVE_SYSTEM_PROMPT
    assert "Do not require each frame to be understandable in isolation" in ITERATIVE_SYSTEM_PROMPT
    assert "narrative scene continuity does not prove" in ITERATIVE_SYSTEM_PROMPT
    assert "A later cutaway, empty shot" in ITERATIVE_SYSTEM_PROMPT
    assert "CURRENT-FRAME VISUAL RE-IDENTIFICATION" in ITERATIVE_SYSTEM_PROMPT
    assert "reset the visual description" in ITERATIVE_SYSTEM_PROMPT
    assert (
        "do not let sequence context substitute for looking at the current frame"
        in ITERATIVE_SYSTEM_PROMPT
    )
    normalized_prompt = " ".join(ITERATIVE_SYSTEM_PROMPT.split())
    assert "Do not copy a previous frame's subject description forward." in normalized_prompt
    assert (
        "If a person or object is no longer visible, do not describe it as still present."
        in normalized_prompt
    )
    assert "A shot change is not automatically clear or context_only" in normalized_prompt
    assert (
        "Use suspicious when the frame merits closer inspection but is inconclusive."
        in normalized_prompt
    )
    assert (
        'Every frame_assessment with assessment="suspicious" MUST have category set to'
        in normalized_prompt
    )
    assert 'uncertainty about whether anatomy is exposed is category="nudity"' in normalized_prompt
    assert (
        "A suspicious assessment in the primary region means the response MUST NOT use"
        in normalized_prompt
    )
    assert "Use suspicious when the frame contains a plausible indication" not in normalized_prompt
    assert "ASSESSMENT PRIORITY (REQUIRED)" not in ITERATIVE_SYSTEM_PROMPT
    assert "suspicious takes precedence over context_only" not in normalized_prompt
    assert (
        "Content shown on a screen, monitor, photograph, or other in-frame display"
        in normalized_prompt
    )
    assert "Its presence on a display does not make it context_only." in normalized_prompt
    assert "total frame_count across" in ITERATIVE_SYSTEM_PROMPT
    assert "Already-sampled timestamps (do not request these again)" in prompt
    assert "roughly 250–500 ms" in " ".join(ITERATIVE_SYSTEM_PROMPT.split())
    assert "This is a preference, not a hard minimum" in " ".join(ITERATIVE_SYSTEM_PROMPT.split())
    assert "1–50 ms away" in " ".join(ITERATIVE_SYSTEM_PROMPT.split())
    assert "Evaluate every later frame independently" not in ITERATIVE_SYSTEM_PROMPT
    assert "frame_indices" in ITERATIVE_SYSTEM_PROMPT
    assert "evidence_frame_indices" not in ITERATIVE_SYSTEM_PROMPT
    assert 'Use decision="uncertain" only for unresolved candidates' in normalized_prompt
    assert "Never put observations in an uncertain response." in normalized_prompt
    assert "A defer response may also include primary-region findings" in normalized_prompt
    assert (
        "Do NOT create observations for clear or context_only frames"
        in CORRECTION_RESPONSE_CONTRACT
    )
    normalized_contract = " ".join(CORRECTION_RESPONSE_CONTRACT.split())
    assert "ordinary people or background activity" in normalized_contract
    assert 'never write "category": null' in CORRECTION_RESPONSE_CONTRACT
    assert "If no handoff frame contains potentially relevant content" in normalized_prompt


def test_iterative_analyzer_prompt_uses_only_index_zero_for_one_image(monkeypatch):
    analyzer = LocalOllamaIterativeAnalyzer()
    captured = {}
    monkeypatch.setattr(
        "aeyes.analysis.ollama_iterative._encode_image",
        lambda image, max_side, quality: "encoded",
    )

    def fake_request(method, path, payload=None):
        captured["payload"] = payload
        return {"message": {"content": json.dumps({"decision": "complete", "findings": []})}}

    monkeypatch.setattr(analyzer, "_request_json", fake_request)
    analyzer.analyze(make_window(1), make_context(1))

    prompt = captured["payload"]["messages"][1]["content"]
    assert "VALID FRAME INDEX RANGE: 0 through 0, inclusive." in prompt
    assert "Frame 0 is the first image; frame 0 is the final image." in prompt
    assert (
        "Total image count: 1. That number is the image count, NOT a valid frame index." in prompt
    )
    assert "Frame 1: timestamp" not in prompt


def test_iterative_analyzer_rejects_more_than_sixteen_frames():
    analyzer = LocalOllamaIterativeAnalyzer()
    with pytest.raises(LocalOllamaError, match="maximum is 16"):
        analyzer.analyze(make_window(17), make_context(17))


def test_iterative_analyzer_rejects_inconsistent_budget():
    analyzer = LocalOllamaIterativeAnalyzer()
    bad_context = IterativeAnalysisContext(
        primary_region_end=Decimal(12),
        has_successor=True,
        remaining_image_budget=4,
        request_round=0,
    )
    with pytest.raises(LocalOllamaError, match="budget is inconsistent"):
        analyzer.analyze(make_window(13), bad_context)


def test_iterative_analyzer_rejects_unexpected_response(monkeypatch):
    analyzer = LocalOllamaIterativeAnalyzer()
    monkeypatch.setattr(analyzer, "_request_json", lambda *args, **kwargs: {})
    with pytest.raises(LocalOllamaError, match="missing message content"):
        analyzer.analyze(make_window(12), make_context(12))


def test_iterative_analyzer_reports_metadata_for_empty_model_content(monkeypatch):
    analyzer = LocalOllamaIterativeAnalyzer()
    monkeypatch.setattr(
        "aeyes.analysis.ollama_iterative._encode_image",
        lambda image, max_side, quality: "encoded",
    )
    monkeypatch.setattr(
        analyzer,
        "_request_json",
        lambda *args, **kwargs: {
            "message": {"content": "", "thinking": "internal reasoning"},
            "done_reason": "stop",
            "eval_count": 4,
        },
    )
    with pytest.raises(
        LocalOllamaError,
        match=r"empty assistant response.*done_reason=stop.*eval_count=4.*thinking_chars=18",
    ):
        analyzer.analyze(make_window(12), make_context(12))


def test_iterative_analyzer_correction_reuses_same_images_and_reports_validation_error(monkeypatch):
    analyzer = LocalOllamaIterativeAnalyzer()
    captured = {}
    monkeypatch.setattr(
        "aeyes.analysis.ollama_iterative._encode_image",
        lambda image, max_side, quality: f"encoded-{int(image[0, 0, 0])}",
    )
    corrected = json.dumps({"decision": "complete", "findings": []})

    def fake_request(method, path, payload=None):
        captured["payload"] = payload
        return {"message": {"content": corrected}}

    monkeypatch.setattr(analyzer, "_request_json", fake_request)
    original = json.dumps(
        {
            "decision": "complete",
            "frame_assessments": [
                {
                    "frame_index": index,
                    "assessment": "suspicious" if 4 <= index <= 7 else "clear",
                    "category": "nudity" if 4 <= index <= 7 else None,
                    "reason": (
                        "The fabric texture and highlights are ambiguous, potentially "
                        "showing skin or anatomy."
                        if 4 <= index <= 7
                        else "Close-up of blue textured fabric."
                    ),
                }
                for index in range(12)
            ],
            "candidates": [
                {
                    "category": "nudity",
                    "reason": "Ambiguous shapes and highlights on blue fabric may represent skin or anatomy.",
                    "frame_indices": [4, 5, 6, 7],
                }
            ],
        }
    )
    result = analyzer.correct_response(
        make_window(),
        make_context(),
        original,
        "Analyzer response contains unsupported fields: observations.",
    )

    payload = captured["payload"]
    assert result == corrected
    assert payload["messages"][1]["images"] == [f"encoded-{index}" for index in range(16)]
    prompt = payload["messages"][1]["content"]
    assert "failed AEyes strict response validation" in prompt
    assert "unsupported fields: observations" in prompt
    assert original in prompt
    assert "untrusted data" in prompt
    assert "VALID FRAME INDEX RANGE: 0 through 15" in prompt
    assert CORRECTION_RESPONSE_CONTRACT in prompt
    assert '"findings":[]' in CORRECTION_RESPONSE_CONTRACT.replace(" ", "")
    assert '"decision":"uncertain"' in CORRECTION_RESPONSE_CONTRACT.replace(" ", "")
    assert '"decision":"request_more"' in CORRECTION_RESPONSE_CONTRACT.replace(" ", "")
    assert '"decision":"defer"' in CORRECTION_RESPONSE_CONTRACT.replace(" ", "")
    assert "A texture, shadow" in CORRECTION_RESPONSE_CONTRACT
    assert (
        "Do not put candidates, requests, or non-empty observations in a complete response."
        in CORRECTION_RESPONSE_CONTRACT
    )
