import json
from decimal import Decimal
from fractions import Fraction
from pathlib import Path
from subprocess import CompletedProcess

import pytest

from aeyes.analysis import ffmpeg_scdet_runner as runner


def test_probe_timing_uses_format_origin_and_selected_stream(monkeypatch, tmp_path: Path) -> None:
    movie = tmp_path / "movie.mkv"
    movie.touch()
    payload = {
        "format": {"start_time": "1.250"},
        "streams": [
            {
                "index": 0,
                "codec_type": "audio",
                "time_base": "1/48000",
            },
            {
                "index": 2,
                "codec_type": "video",
                "time_base": "1/1000",
                "avg_frame_rate": "24000/1001",
                "start_time": "1.300",
            },
        ],
    }
    monkeypatch.setattr(
        runner.subprocess,
        "run",
        lambda *args, **kwargs: CompletedProcess(args[0], 0, json.dumps(payload), ""),
    )

    timing = runner._probe_scdet_timing(movie, ffprobe_path="ffprobe")

    assert timing.stream_index == 2
    assert timing.time_base == Fraction(1, 1000)
    assert timing.frame_rate == Fraction(24000, 1001)
    assert timing.timeline_origin == Decimal("1.250")


def test_probe_timing_rejects_missing_video(monkeypatch, tmp_path: Path) -> None:
    movie = tmp_path / "movie.mkv"
    movie.touch()
    monkeypatch.setattr(
        runner.subprocess,
        "run",
        lambda *args, **kwargs: CompletedProcess(args[0], 0, '{"streams":[]}', ""),
    )

    with pytest.raises(runner.ScdetRunnerError, match="no video stream"):
        runner._probe_scdet_timing(movie, ffprobe_path="ffprobe")


def test_run_scdet_builds_fast_seek_command_and_returns_clusters(
    monkeypatch, tmp_path: Path
) -> None:
    movie = tmp_path / "movie.mkv"
    movie.touch()
    timing = runner.ScdetStreamTiming(
        stream_index=1,
        time_base=Fraction(1, 1000),
        frame_rate=Fraction(24000, 1001),
        timeline_origin=Decimal(0),
    )
    monkeypatch.setattr(runner, "_probe_scdet_timing", lambda *args, **kwargs: timing)
    metadata = """frame:0 pts:100017 pts_time:100.017
lavfi.scd.score=0.000
frame:1 pts:100058 pts_time:100.058
lavfi.scd.score=0.238
lavfi.scd.time=100.058
frame:2 pts:100100 pts_time:100.100
lavfi.scd.score=0.000
frame:3 pts:100142 pts_time:100.142
lavfi.scd.score=0.300
lavfi.scd.time=100.142
"""
    captured: dict[str, object] = {}

    def fake_run(command, **kwargs):
        captured["command"] = command
        captured["kwargs"] = kwargs
        return CompletedProcess(command, 0, "", metadata)

    monkeypatch.setattr(runner.subprocess, "run", fake_run)

    result = runner.run_scdet(
        movie,
        start="100",
        duration="6",
        threshold="0.1",
        ffmpeg_path="ffmpeg",
    )

    command = captured["command"]
    assert command.index("-ss") < command.index("-i")
    assert command.index("-t") < command.index("-i")
    assert command[command.index("-map") + 1] == "0:1"
    assert "-copyts" in command
    assert result.detections[0].timestamp == Decimal("100.058")
    assert len(result.detections) == 2
    assert len(result.clusters) == 1
    assert result.clusters[0].representative.frame_number == 1
    assert len(result.clusters[0].detections) == 2


@pytest.mark.parametrize(
    ("start", "duration", "threshold"),
    [("-1", "2", "2"), ("0", "0", "2"), ("0", "2", "-1"), ("NaN", "2", "2")],
)
def test_run_scdet_rejects_invalid_range_or_threshold(
    start: str,
    duration: str,
    threshold: str,
    tmp_path: Path,
) -> None:
    movie = tmp_path / "movie.mkv"
    movie.touch()

    with pytest.raises(ValueError):
        runner.run_scdet(
            movie,
            start=start,
            duration=duration,
            threshold=threshold,
            ffmpeg_path="ffmpeg",
        )


def test_run_scdet_reports_ffmpeg_failure(monkeypatch, tmp_path: Path) -> None:
    movie = tmp_path / "movie.mkv"
    movie.touch()
    timing = runner.ScdetStreamTiming(
        stream_index=0,
        time_base=Fraction(1, 1000),
        frame_rate=None,
        timeline_origin=Decimal(0),
    )
    monkeypatch.setattr(runner, "_probe_scdet_timing", lambda *args, **kwargs: timing)
    monkeypatch.setattr(
        runner.subprocess,
        "run",
        lambda command, **kwargs: CompletedProcess(command, 1, "", "filter failed"),
    )

    with pytest.raises(runner.ScdetRunnerError, match="filter failed"):
        runner.run_scdet(
            movie,
            start=0,
            duration=5,
            threshold=2,
            ffmpeg_path="ffmpeg",
        )
