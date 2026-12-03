from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest

from aeyes.analysis.artifacts import ProcessingMetadata
from aeyes.analysis.movie_orchestrator import (
    MovieAnalysisConfig,
    analyze_movie_pass1,
)
from aeyes.video.probe import MediaInfo, VideoStreamInfo


def _processing():
    return ProcessingMetadata(
        stage="pass1",
        created_at="2026-12-03T12:00:00Z",
        model_id="gemma4:12b",
        prompt_version="pass1-v1",
        response_schema_version="iterative-v2",
        sampling={"sample_rate": 6, "window_seconds": "15", "overlap_seconds": "3"},
        preprocessing_version="hdr-sdr-v1",
        algorithm_version="pass1-v1",
    )


def _media(path, duration=Decimal("30")):
    return MediaInfo(
        path=path,
        duration=duration,
        format_name="matroska,webm",
        size_bytes=1000,
        bit_rate=100000,
        video_streams=(
            VideoStreamInfo(
                index=0,
                codec="hevc",
                width=3840,
                height=2160,
                frame_rate=None,
                nominal_frame_rate=None,
                pixel_format="yuv420p10le",
                color_transfer="smpte2084",
                color_primaries="bt2020",
                color_space="bt2020nc",
                bits_per_raw_sample=10,
            ),
        ),
        audio_streams=(),
    )


def _config(tmp_path, **overrides):
    values = {
        "output_directory": tmp_path / "pass1",
        "run_id": "run-001",
        "processing": _processing(),
    }
    values.update(overrides)
    return MovieAnalysisConfig(**values)


def test_movie_orchestrator_wires_full_duration_sampler_and_window_pipeline(
    tmp_path, monkeypatch
):
    source = tmp_path / "movie.mkv"
    source.write_bytes(b"local movie placeholder")
    media = _media(source)
    captured = {}

    monkeypatch.setattr(
        "aeyes.analysis.movie_orchestrator.probe_media",
        lambda path, ffprobe_path=None: media,
    )

    def fake_sampler(path, time_range, sample_rate, decoder):
        captured["sampler"] = (path, time_range, sample_rate, decoder)
        return iter(())

    monkeypatch.setattr(
        "aeyes.analysis.movie_orchestrator.iter_sampled_frames",
        fake_sampler,
    )

    def fake_windows(frames, movie_duration, window_seconds, overlap_seconds):
        captured["windows"] = (frames, movie_duration, window_seconds, overlap_seconds)
        return iter(())

    monkeypatch.setattr(
        "aeyes.analysis.movie_orchestrator.iter_analysis_windows",
        fake_windows,
    )

    def fake_analysis(windows, analyzer, provider, artifact_config, *, on_window_complete):
        captured["analysis"] = (windows, analyzer, provider, artifact_config)
        on_window_complete(SimpleNamespace(window_index=0))
        return SimpleNamespace(windows=(SimpleNamespace(window_index=0),))

    monkeypatch.setattr(
        "aeyes.analysis.movie_orchestrator.analyze_windows_iteratively_with_artifacts",
        fake_analysis,
    )

    analyzer = object()
    provider = object()
    progress = []
    result = analyze_movie_pass1(
        source,
        analyzer,
        provider,
        _config(tmp_path),
        progress_callback=lambda *args: progress.append(args),
    )

    sampled_path, time_range, rate, decoder = captured["sampler"]
    assert sampled_path == source.resolve()
    assert time_range.start == Decimal(0)
    assert time_range.end == Decimal("30")
    assert rate == 6
    assert decoder == "d3d11va"

    _, duration, window_seconds, overlap_seconds = captured["windows"]
    assert duration == Decimal("30")
    assert window_seconds == Decimal("15")
    assert overlap_seconds == Decimal("3")

    _, captured_analyzer, captured_provider, artifact_config = captured["analysis"]
    assert captured_analyzer is analyzer
    assert captured_provider is provider
    assert artifact_config.run_id == "run-001"
    assert artifact_config.movie.source_path == str(source.resolve())
    assert artifact_config.movie.file_size_bytes == source.stat().st_size
    assert artifact_config.movie.duration_seconds == Decimal("30")
    assert result.completed_window_count == 1
    assert progress == [(1, 2, Decimal("12"), Decimal("30"))]


@pytest.mark.parametrize(
    "overrides",
    [
        {"sample_rate": 3},
        {"decoder": "cuda"},
        {"window_seconds": Decimal("0")},
        {"window_seconds": Decimal("15"), "overlap_seconds": Decimal("15")},
        {"overlap_seconds": Decimal("-1")},
    ],
)
def test_movie_config_rejects_invalid_sampling_and_window_settings(tmp_path, overrides):
    with pytest.raises(ValueError):
        _config(tmp_path, **overrides)


def test_movie_orchestrator_rejects_media_without_duration_or_video(tmp_path, monkeypatch):
    source = tmp_path / "movie.mkv"
    source.write_bytes(b"placeholder")
    monkeypatch.setattr(
        "aeyes.analysis.movie_orchestrator.probe_media",
        lambda path, ffprobe_path=None: _media(path, duration=None),
    )

    with pytest.raises(ValueError, match="valid movie duration"):
        analyze_movie_pass1(source, object(), object(), _config(tmp_path))


def test_movie_config_requires_pass1_processing_stage(tmp_path):
    processing = ProcessingMetadata(
        stage="pass2",
        created_at="2026-12-03T12:00:00Z",
        model_id="gemma4:12b",
        prompt_version="pass1-v1",
        response_schema_version="iterative-v2",
        sampling={},
        preprocessing_version="hdr-sdr-v1",
        algorithm_version="pass1-v1",
    )
    with pytest.raises(ValueError, match="stage='pass1'"):
        _config(tmp_path, processing=processing)
