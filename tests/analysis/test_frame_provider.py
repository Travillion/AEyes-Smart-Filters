from decimal import Decimal
from fractions import Fraction

import numpy as np
import pytest

from aeyes.analysis import frame_provider
from aeyes.analysis.frame_provider import PyAVAdditionalFrameProvider
from aeyes.analysis.iterative import FrameRequest
from aeyes.analysis.windows import AnalysisWindow
from aeyes.video.sampler import MediaSamplingError, SampledFrame
from aeyes.video.timestamps import TimeRange


def make_frame(index: int, requested: str, actual: str) -> SampledFrame:
    return SampledFrame(
        index=index,
        requested_timestamp=Decimal(requested),
        timestamp=Decimal(actual),
        pts=index,
        time_base=Fraction(1, 24),
        width=2,
        height=2,
        image=np.zeros((2, 2, 3), dtype=np.uint8),
    )


def make_window() -> AnalysisWindow:
    return AnalysisWindow(
        index=0,
        time_range=TimeRange(Decimal("10"), Decimal("25")),
        frames=(),
    )


def test_timestamp_request_extracts_one_frame_at_or_after_target(monkeypatch):
    calls = []

    def fake_extract(path, timestamps, decoder):
        calls.append((path, timestamps, decoder))
        return iter([make_frame(0, "12.5", "12.542")])

    monkeypatch.setattr(frame_provider, "iter_frames_at_timestamps", fake_extract)
    provider = PyAVAdditionalFrameProvider("movie.mkv")
    request = FrameRequest(
        timestamp=Decimal("12.5"),
        reason="Inspect the possible exposure.",
    )

    frames = provider.extract(make_window(), request)

    assert len(frames) == 1
    assert frames[0].timestamp == Decimal("12.542")
    assert calls[0][1] == (Decimal("12.5"),)
    assert calls[0][2] == "software"


def test_range_request_uses_evenly_spaced_targets(monkeypatch):
    captured = []

    def fake_extract(path, timestamps, decoder):
        captured.extend(timestamps)
        return iter(
            [
                make_frame(0, "14", "14.042"),
                make_frame(1, "14.5", "14.542"),
                make_frame(2, "15", "15.042"),
            ]
        )

    monkeypatch.setattr(frame_provider, "iter_frames_at_timestamps", fake_extract)
    provider = PyAVAdditionalFrameProvider("movie.mkv")
    request = FrameRequest(
        time_range=TimeRange(Decimal("14"), Decimal("15.5")),
        frame_count=3,
        reason="Inspect the movement across this interval.",
    )

    frames = provider.extract(make_window(), request)

    assert captured == [
        Decimal("14"),
        Decimal("14.5"),
        Decimal("15"),
    ]
    assert len(frames) == 3


def test_provider_rejects_frame_count_mismatch(monkeypatch):
    monkeypatch.setattr(
        frame_provider,
        "iter_frames_at_timestamps",
        lambda *args, **kwargs: iter([make_frame(0, "14", "14.042")]),
    )
    provider = PyAVAdditionalFrameProvider("movie.mkv")
    request = FrameRequest(
        time_range=TimeRange(Decimal("14"), Decimal("15")),
        frame_count=2,
        reason="Need two frames.",
    )

    with pytest.raises(MediaSamplingError, match="1 frames; 2 were requested"):
        provider.extract(make_window(), request)


def test_provider_rejects_decoded_frame_outside_requested_range(monkeypatch):
    monkeypatch.setattr(
        frame_provider,
        "iter_frames_at_timestamps",
        lambda *args, **kwargs: iter([make_frame(0, "14", "15.1")]),
    )
    provider = PyAVAdditionalFrameProvider("movie.mkv")
    request = FrameRequest(
        time_range=TimeRange(Decimal("14"), Decimal("15")),
        frame_count=1,
        reason="Inspect this interval.",
    )

    with pytest.raises(MediaSamplingError, match="distinct frame inside"):
        provider.extract(make_window(), request)


def test_provider_rejects_frame_outside_analysis_window(monkeypatch):
    monkeypatch.setattr(
        frame_provider,
        "iter_frames_at_timestamps",
        lambda *args, **kwargs: iter([make_frame(0, "24.9", "25.042")]),
    )
    provider = PyAVAdditionalFrameProvider("movie.mkv")
    request = FrameRequest(
        timestamp=Decimal("24.9"),
        reason="Inspect this timestamp.",
    )

    with pytest.raises(MediaSamplingError, match="outside its analysis window"):
        provider.extract(make_window(), request)
