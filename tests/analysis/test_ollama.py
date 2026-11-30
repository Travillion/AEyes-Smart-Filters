from __future__ import annotations

import base64
import io
import json
from decimal import Decimal
from fractions import Fraction

import numpy as np
import pytest
from PIL import Image

from aeyes.analysis.ollama import (
    DEFAULT_MODEL,
    LocalOllamaAnalyzer,
    LocalOllamaError,
    _encode_image,
    _select_frames,
    _validate_local_url,
)
from aeyes.analysis.windows import AnalysisWindow
from aeyes.video.sampler import SampledFrame
from aeyes.video.timestamps import TimeRange


def make_frame(index: int, timestamp: int) -> SampledFrame:
    return SampledFrame(
        index=100 + index,
        requested_timestamp=Decimal(timestamp),
        timestamp=Decimal(timestamp),
        pts=timestamp * 24,
        time_base=Fraction(1, 24),
        width=8,
        height=8,
        image=np.full((8, 8, 3), index, dtype=np.uint8),
    )


def make_window(frame_count: int = 5) -> AnalysisWindow:
    return AnalysisWindow(
        index=0,
        time_range=TimeRange(Decimal(0), Decimal(5)),
        frames=tuple(make_frame(index, index) for index in range(frame_count)),
    )


def test_default_model_is_qwen3_vl_instruct() -> None:
    assert DEFAULT_MODEL == "qwen3-vl:8b-instruct"


@pytest.mark.parametrize(
    "url",
    [
        "https://127.0.0.1:11434",
        "http://ollama.example.com:11434",
        "http://192.168.1.20:11434",
        "http://user:pass@127.0.0.1:11434",
        "http://127.0.0.1:11434/api",
        "http://127.0.0.1:invalid",
    ],
)
def test_rejects_nonlocal_or_malformed_urls(url: str) -> None:
    with pytest.raises(ValueError):
        _validate_local_url(url)


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("http://127.0.0.1:11434", "http://127.0.0.1:11434"),
        ("http://localhost:11434/", "http://localhost:11434"),
        ("http://[::1]:11434", "http://[::1]:11434"),
    ],
)
def test_accepts_loopback_urls(url: str, expected: str) -> None:
    assert _validate_local_url(url) == expected


def test_select_frames_keeps_all_when_under_limit() -> None:
    frames = make_window().frames
    assert _select_frames(frames, 8) == frames


def test_select_frames_is_evenly_spaced_and_keeps_endpoints() -> None:
    frames = make_window(11).frames
    selected = _select_frames(frames, 4)
    assert [frame.index for frame in selected] == [100, 103, 106, 110]


def test_select_one_frame_uses_middle_sample() -> None:
    frames = make_window(5).frames
    assert _select_frames(frames, 1) == (frames[2],)


def test_encode_image_resizes_and_returns_jpeg() -> None:
    encoded = _encode_image(np.zeros((20, 40, 3), dtype=np.uint8), 10, 85)
    decoded = Image.open(io.BytesIO(base64.b64decode(encoded)))
    assert decoded.format == "JPEG"
    assert decoded.size == (10, 5)


def test_analyze_sends_only_selected_images_and_maps_evidence(monkeypatch) -> None:
    analyzer = LocalOllamaAnalyzer(max_images=3)
    captured: dict[str, object] = {}

    monkeypatch.setattr(
        "aeyes.analysis.ollama._encode_image",
        lambda image, max_side, quality: f"encoded-{int(image[0, 0, 0])}",
    )

    def fake_request(method, path, payload=None):
        assert method == "POST"
        assert path == "/api/chat"
        captured["payload"] = payload
        return {
            "message": {
                "content": json.dumps(
                    {
                        "findings": [
                            {
                                "category": "gore",
                                "start": 1.0,
                                "end": 2.0,
                                "confidence": 0.91,
                                "description": "Graphic injury is visible.",
                                "evidence_frame_indices": [1],
                            }
                        ]
                    }
                )
            }
        }

    monkeypatch.setattr(analyzer, "_request_json", fake_request)
    findings = analyzer.analyze(make_window())

    payload = captured["payload"]
    assert payload["model"] == DEFAULT_MODEL
    assert payload["stream"] is False
    assert payload["format"] == "json"
    assert payload["options"] == {"temperature": 0}
    assert payload["messages"][1]["images"] == ["encoded-0", "encoded-2", "encoded-4"]
    assert "Frame 1: timestamp 2 seconds" in payload["messages"][1]["content"]
    assert len(findings) == 1
    assert findings[0].evidence_frames[0].sample_index == 102
    assert findings[0].evidence_frames[0].timestamp == Decimal(2)



def test_analyze_sends_configured_context_length(monkeypatch) -> None:
    analyzer = LocalOllamaAnalyzer(context_length=8192)
    captured: dict[str, object] = {}

    monkeypatch.setattr(
        "aeyes.analysis.ollama._encode_image",
        lambda image, max_side, quality: "encoded",
    )
    monkeypatch.setattr(
        analyzer,
        "_request_json",
        lambda method, path, payload=None: (
            captured.setdefault("payload", payload)
            or {"message": {"content": json.dumps({"findings": []})}}
        ),
    )

    analyzer.analyze(make_window(1))

    assert captured["payload"]["options"] == {"temperature": 0, "num_ctx": 8192}


def test_analyzer_uses_injected_frame_selector(monkeypatch) -> None:
    frames = make_window(5).frames
    selected = (frames[1], frames[3])
    analyzer = LocalOllamaAnalyzer(frame_selector=lambda candidates, maximum: selected)
    captured: dict[str, object] = {}

    monkeypatch.setattr(
        "aeyes.analysis.ollama._encode_image",
        lambda image, max_side, quality: f"encoded-{int(image[0, 0, 0])}",
    )

    def fake_request(method, path, payload=None):
        captured["payload"] = payload
        return {"message": {"content": json.dumps({"findings": []})}}

    monkeypatch.setattr(analyzer, "_request_json", fake_request)
    assert analyzer.analyze(make_window()) == ()
    assert captured["payload"]["messages"][1]["images"] == ["encoded-1", "encoded-3"]


def test_analyze_returns_empty_without_contacting_ollama(monkeypatch) -> None:
    analyzer = LocalOllamaAnalyzer()
    monkeypatch.setattr(
        analyzer,
        "_request_json",
        lambda *args, **kwargs: pytest.fail("Ollama should not be contacted for an empty window"),
    )
    assert analyzer.analyze(make_window(0)) == ()


def test_analyze_wraps_invalid_model_response(monkeypatch) -> None:
    analyzer = LocalOllamaAnalyzer()
    monkeypatch.setattr(
        "aeyes.analysis.ollama._encode_image",
        lambda image, max_side, quality: "encoded",
    )
    monkeypatch.setattr(
        analyzer,
        "_request_json",
        lambda *args, **kwargs: {"message": {"content": '{"findings": [{"category": "unknown"}]}'}},
    )

    with pytest.raises(LocalOllamaError, match="failed AEyes validation"):
        analyzer.analyze(make_window(1))


def test_analyze_rejects_unexpected_ollama_response(monkeypatch) -> None:
    analyzer = LocalOllamaAnalyzer()
    monkeypatch.setattr(
        "aeyes.analysis.ollama._encode_image",
        lambda image, max_side, quality: "encoded",
    )
    monkeypatch.setattr(analyzer, "_request_json", lambda *args, **kwargs: {})

    with pytest.raises(LocalOllamaError, match="missing message content"):
        analyzer.analyze(make_window(1))


def test_check_available_uses_local_tags_endpoint(monkeypatch) -> None:
    analyzer = LocalOllamaAnalyzer()
    calls = []
    monkeypatch.setattr(
        analyzer,
        "_request_json",
        lambda method, path, payload=None: calls.append((method, path, payload)) or {},
    )

    analyzer.check_available()
    assert calls == [("GET", "/api/tags", None)]


@pytest.mark.parametrize(
    "kwargs",
    [
        {"model": ""},
        {"model": "qwen3-vl:235b-cloud"},
        {"timeout_seconds": 0},
        {"timeout_seconds": float("nan")},
        {"max_images": 0},
        {"image_max_side": 0},
        {"jpeg_quality": 0},
        {"jpeg_quality": 101},
        {"context_length": 0},
        {"context_length": -1},
        {"context_length": True},
    ],
)
def test_rejects_invalid_configuration(kwargs: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        LocalOllamaAnalyzer(**kwargs)
