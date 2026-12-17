from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from aeyes.analysis.pass2_context_video import (
    write_scene_context_preview,
    write_scene_context_video,
)
from aeyes.analysis.pass2_models import Pass2Error


def test_scene_context_video_is_scene_scoped_and_preserves_source_streams(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import aeyes.analysis.pass2_context_video as context_video

    source = tmp_path / "movie.mkv"
    source.write_bytes(b"source")
    output = tmp_path / "pass2" / "scene-context.mkv"
    calls = []

    def fake_run(command, **kwargs):
        calls.append((command, kwargs))
        Path(command[-1]).write_bytes(b"scene-video")
        return SimpleNamespace(returncode=0, stderr="")

    monkeypatch.setattr(context_video.subprocess, "run", fake_run)
    result = write_scene_context_video(
        source,
        "82",
        "143",
        output,
        trailing_padding_seconds="30",
    )

    assert result.path == output
    assert result.scene_start == 82
    assert result.scene_end == 143
    assert result.duration_seconds == 61
    assert result.trailing_padding_seconds == 30
    assert result.container == "matroska"
    assert result.video_mode == "stream_copy"
    assert output.read_bytes() == b"scene-video"
    command = calls[0][0]
    assert command[command.index("-ss") + 1] == "82"
    assert command[command.index("-t") + 1] == "91"
    assert command[command.index("-map") + 1] == "0:v:0"
    assert "0:a?" in command
    assert command[command.index("-c") + 1] == "copy"


def test_scene_context_video_rejects_invalid_scene_interval(tmp_path: Path) -> None:
    source = tmp_path / "movie.mkv"
    source.write_bytes(b"source")

    with pytest.raises(Pass2Error, match="interval or padding is invalid"):
        write_scene_context_video(source, "20", "20", tmp_path / "scene-context.mkv")



def test_scene_context_preview_creates_browser_friendly_mp4_without_replacing_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import aeyes.analysis.pass2_context_video as context_video

    source = tmp_path / "scene-context.mkv"
    source.write_bytes(b"archival-scene-video")
    output = tmp_path / "scene-context-preview.mp4"
    calls = []

    def fake_run(command, **kwargs):
        calls.append((command, kwargs))
        Path(command[-1]).write_bytes(b"browser-preview")
        return SimpleNamespace(returncode=0, stderr="")

    monkeypatch.setattr(context_video.subprocess, "run", fake_run)
    result = write_scene_context_preview(source, output)

    assert result.path == output
    assert result.container == "mp4"
    assert result.video_mode == "h264_aac_preview"
    assert output.read_bytes() == b"browser-preview"
    assert source.read_bytes() == b"archival-scene-video"
    command = calls[0][0]
    assert command[command.index("-c:v") + 1] == "libx264"
    assert command[command.index("-c:a") + 1] == "aac"
    assert "+faststart" in command
