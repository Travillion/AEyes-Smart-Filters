from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from aeyes.analysis.pass2_context_video import write_scene_context_video
from aeyes.analysis.pass2_models import Pass2Error


def test_scene_context_video_encodes_one_mp4_with_primary_stereo_audio(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import aeyes.analysis.pass2_context_video as context_video

    source = tmp_path / "movie.mkv"
    source.write_bytes(b"source")
    output = tmp_path / "pass2" / "scene-context.mp4"
    calls = []

    monkeypatch.setattr(context_video, "_scene_video_filter", lambda _: "validated-color-filter")

    def fake_run(command, **kwargs):
        calls.append((command, kwargs))
        Path(command[-1]).write_bytes(b"scene-preview")
        return SimpleNamespace(returncode=0, stderr="")

    monkeypatch.setattr(context_video.subprocess, "run", fake_run)
    result = write_scene_context_video(
        source,
        "82",
        "143",
        output,
        trailing_padding_seconds="17.5",
    )

    assert result.path == output
    assert result.scene_start == 82
    assert result.scene_end == 143
    assert result.duration_seconds == 61
    assert result.trailing_padding_seconds == 17.5
    assert result.container == "mp4"
    assert result.video_mode == "h264_aac_stereo_preview"
    assert output.read_bytes() == b"scene-preview"
    command = calls[0][0]
    assert command[command.index("-ss") + 1] == "82"
    assert command[command.index("-t") + 1] == "78.5"
    assert command[command.index("-map") + 1] == "0:v:0"
    assert "0:a:0?" in command
    assert "-sn" in command and "-dn" in command
    assert command[command.index("-vf") + 1] == "validated-color-filter"
    assert command[command.index("-c:v") + 1] == "libx264"
    assert command[command.index("-c:a") + 1] == "aac"
    assert command[command.index("-ac") + 1] == "2"
    assert "+faststart" in command


def test_scene_context_video_rejects_invalid_scene_interval_and_padding(tmp_path: Path) -> None:
    source = tmp_path / "movie.mkv"
    source.write_bytes(b"source")

    with pytest.raises(Pass2Error, match="interval or padding is invalid"):
        write_scene_context_video(source, "20", "20", tmp_path / "scene-context.mp4")

    with pytest.raises(Pass2Error, match="interval or padding is invalid"):
        write_scene_context_video(
            source, "10", "20", tmp_path / "scene-context.mp4", trailing_padding_seconds="-1"
        )


def test_scene_context_video_rejects_non_mp4_destination(tmp_path: Path) -> None:
    source = tmp_path / "movie.mkv"
    source.write_bytes(b"source")
    with pytest.raises(Pass2Error, match="must use the .mp4"):
        write_scene_context_video(source, "0", "10", tmp_path / "scene-context.mkv")
