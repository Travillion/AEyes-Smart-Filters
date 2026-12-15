from decimal import Decimal
from fractions import Fraction

import numpy as np
import pytest

from aeyes.analysis.ollama import LocalOllamaError
from aeyes.analysis.ollama_pass1_v3 import (
    PASS1_V3_MAX_IMAGES,
    LocalOllamaPass1V3Analyzer,
)
from aeyes.analysis.pass1_manifest_v3 import build_pass1_input_manifest
from aeyes.analysis.pass1_prompts_v3 import (
    PASS1_V3_SYSTEM_PROMPT,
    build_pass1_v3_user_prompt,
)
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


def make_window(frame_count: int = 3) -> AnalysisWindow[SampledFrame]:
    frames = tuple(make_frame(index, str(index * 3)) for index in range(frame_count))
    return AnalysisWindow(
        index=0,
        time_range=TimeRange(Decimal(0), Decimal(15)),
        frames=frames,
    )


def test_user_prompt_embeds_exact_request_manifest_in_attachment_order():
    manifest = build_pass1_input_manifest(
        make_window(),
        primary_region_end=Decimal(15),
    )

    prompt = build_pass1_v3_user_prompt(manifest)

    assert (
        'INPUT MANIFEST\n{"images":[{"role":"target","frame_id":"F001"},'
        '{"role":"target","frame_id":"F002"},{"role":"target","frame_id":"F003"}]}'
    ) in prompt
    assert "Return exactly one frame_assessments record for every attached image" in prompt
    assert "Examine every target independently" in prompt
    assert (
        "Do not carry a scene interpretation, visual feature, or category assessment from one target into another"
        in prompt
    )
    assert (
        "no supported category is visibly present or specifically indicated by visual evidence"
        in prompt
    )


def test_v3_nudity_prompt_preserves_anatomical_exclusions():
    assert "visible male nipples" in PASS1_V3_SYSTEM_PROMPT
    assert "even when the chest is otherwise bare" in PASS1_V3_SYSTEM_PROMPT
    assert "An exposed abdomen, stomach, or midriff is not nudity" in PASS1_V3_SYSTEM_PROMPT
    assert (
        "Female nipples or areolas visibly discernible through a sheer covering"
        in PASS1_V3_SYSTEM_PROMPT
    )
    assert "Pubic hair visibly discernible through a sheer covering" in PASS1_V3_SYSTEM_PROMPT
    assert "nipples/areolas, and pubic hair" not in PASS1_V3_SYSTEM_PROMPT


def test_v3_prompt_requires_frame_local_evidence_and_prevents_temporal_carryover():
    required_rules = (
        "Treat every target frame as an independent visual observation.",
        "Use sequence context only when it helps clarify a specific visual feature",
        "A suspicious assessment requires a specific, identifiable visual feature in the current target frame",
        "A person's clothing, state of undress, or exposed skin when no qualifying anatomy is visible",
        "Do not infer concealed genitalia merely because the relevant anatomy is outside the frame",
        "Do not apply the contextual interpretation broadly or automatically.",
        "If the category's supporting visual evidence is no longer visible or indicated in a target frame",
        "Do not overlook brief evidence.",
        "The mere possibility that qualifying content exists behind an obstruction or outside the visible composition is insufficient.",
    )

    for rule in required_rules:
        assert rule in PASS1_V3_SYSTEM_PROMPT


def test_v3_prompt_preserves_sheer_covering_criteria_with_underwear_exclusion():
    assert (
        "Female nipples or areolas visibly discernible through a sheer covering"
        in PASS1_V3_SYSTEM_PROMPT
    )
    assert "Pubic hair visibly discernible through a sheer covering" in PASS1_V3_SYSTEM_PROMPT
    assert (
        "When intimate anatomy is concealed, underwear and lingerie remain excluded."
        in PASS1_V3_SYSTEM_PROMPT
    )


def test_prompt_builder_rejects_non_manifest_input():
    with pytest.raises(TypeError, match="Pass1InputManifest"):
        build_pass1_v3_user_prompt("not a manifest")


def test_v3_analyzer_sends_manifest_and_images_in_the_same_order(monkeypatch):
    analyzer = LocalOllamaPass1V3Analyzer(model="gemma4:12b")
    captured = {}
    monkeypatch.setattr(
        "aeyes.analysis.ollama_pass1_v3._encode_image",
        lambda image, max_side, quality: f"encoded-{int(image[0, 0, 0])}",
    )
    raw = '{"frame_assessments":[]}'

    def fake_request(method, path, payload=None):
        captured["method"] = method
        captured["path"] = path
        captured["payload"] = payload
        return {"message": {"content": raw}}

    monkeypatch.setattr(analyzer, "_request_json", fake_request)
    window = make_window()
    result = analyzer.analyze(
        window,
        primary_region_end=Decimal(15),
    )

    payload = captured["payload"]
    assert result.raw_response == raw
    assert result.manifest.target_frame_ids == ("F001", "F002", "F003")
    assert all(
        actual is expected
        for actual, expected in zip(result.manifest.frames, window.frames, strict=True)
    )
    assert captured["method"] == "POST"
    assert captured["path"] == "/api/chat"
    assert payload["model"] == "gemma4:12b"
    assert payload["format"] == "json"
    assert payload["think"] is False
    assert payload["options"] == {"temperature": 0}
    assert payload["messages"][0]["content"] == PASS1_V3_SYSTEM_PROMPT
    assert payload["messages"][1]["images"] == [
        "encoded-0",
        "encoded-1",
        "encoded-2",
    ]
    assert (
        '{"images":[{"role":"target","frame_id":"F001"},'
        '{"role":"target","frame_id":"F002"},{"role":"target","frame_id":"F003"}]}'
    ) in payload["messages"][1]["content"]


def test_v3_analyzer_rejects_more_than_the_supported_image_budget():
    analyzer = LocalOllamaPass1V3Analyzer()
    window = AnalysisWindow(
        index=0,
        time_range=TimeRange(Decimal(0), Decimal(30)),
        frames=tuple(make_frame(index, str(index)) for index in range(PASS1_V3_MAX_IMAGES + 1)),
    )

    with pytest.raises(LocalOllamaError, match="maximum of 12"):
        analyzer.analyze(window, primary_region_end=Decimal(30))


def test_v3_analyzer_rejects_missing_model_content(monkeypatch):
    analyzer = LocalOllamaPass1V3Analyzer()
    monkeypatch.setattr(analyzer, "_request_json", lambda *args, **kwargs: {})
    with pytest.raises(LocalOllamaError, match="missing message content"):
        analyzer.analyze(make_window(1), primary_region_end=Decimal(15))


def test_v3_analyzer_rejects_empty_model_content_with_metadata(monkeypatch):
    analyzer = LocalOllamaPass1V3Analyzer()
    monkeypatch.setattr(
        "aeyes.analysis.ollama_pass1_v3._encode_image",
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
        match=(
            r"empty Pass 1 v3 assistant response.*done_reason=stop.*"
            r"eval_count=4.*thinking_chars=18"
        ),
    ):
        analyzer.analyze(make_window(1), primary_region_end=Decimal(15))
