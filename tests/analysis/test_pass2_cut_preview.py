from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest

from aeyes.analysis.pass2_cut_preview import write_cut_preview
from aeyes.analysis.pass2_models import Pass2Error


def _setup(monkeypatch, tmp_path, *, has_audio=True, duration="200"):
    import aeyes.analysis.pass2_cut_preview as module

    source = tmp_path / "movie.mkv"
    source.write_bytes(b"source")
    monkeypatch.setattr(
        module,
        "_source_properties",
        lambda _: (
            Decimal(duration),
            has_audio,
            {
                "color_range": "1",
                "colorspace": "9",
                "color_primaries": "9",
                "color_trc": "1",
            },
        ),
    )
    monkeypatch.setattr(module, "_normalization_filter", lambda _: "validated-hdr-sdr-filter")
    calls = []

    def fake_run(command, **kwargs):
        calls.append((command, kwargs))
        Path(command[-1]).write_bytes(b"edited-preview")
        return SimpleNamespace(returncode=0, stderr="")

    monkeypatch.setattr(module.subprocess, "run", fake_run)
    return module, source, calls


def test_cut_preview_removes_all_cuts_and_keeps_only_padded_outer_window(
    tmp_path, monkeypatch
):
    module, source, calls = _setup(monkeypatch, tmp_path)
    output = tmp_path / "cut-preview.mp4"

    result = write_cut_preview(
        source,
        [("120", "125"), ("104", "108"), ("100", "105")],
        output,
        padding_seconds="5",
    )

    assert result.preview_start == 95
    assert result.preview_end == 130
    assert result.duration_seconds == 22
    assert result.cut_intervals == ((100, 108), (120, 125))
    assert result.keep_intervals == ((95, 100), (108, 120), (125, 130))
    assert result.has_audio is True
    assert output.read_bytes() == b"edited-preview"

    command = calls[0][0]
    assert command[command.index("-ss") + 1] == "95"
    assert command[command.index("-t") + 1] == "35"
    assert "-copyts" in command
    graph = command[command.index("-filter_complex") + 1]
    assert "trim=start=95:end=100" in graph
    assert "trim=start=108:end=120" in graph
    assert "trim=start=125:end=130" in graph
    assert "atrim=start=95:end=100" in graph
    assert "split=3[vsrc0][vsrc1][vsrc2]" in graph
    assert "asplit=3[asrc0][asrc1][asrc2]" in graph
    assert "concat=n=3:v=1:a=1" in graph
    assert "[joinedv]validated-hdr-sdr-filter[outv]" in graph
    assert "[joineda]anull[outa]" in graph
    assert command[command.index("-map") + 1] == "[outv]"
    assert "[outa]" in command
    assert "-sn" in command and "-dn" in command
    assert "+faststart" in command


def test_cut_preview_merges_adjacent_cuts_and_clamps_to_movie_edges(tmp_path, monkeypatch):
    _, source, _ = _setup(monkeypatch, tmp_path)
    result = write_cut_preview(
        source,
        [("2", "4"), ("4", "6"), ("198", "199")],
        tmp_path / "edge-preview.mp4",
        padding_seconds="5",
    )

    assert result.preview_start == 0
    assert result.preview_end == 200
    assert result.cut_intervals == ((2, 6), (198, 199))
    assert result.keep_intervals == ((0, 2), (6, 198), (199, 200))


def test_cut_preview_without_audio_uses_video_only_concat(tmp_path, monkeypatch):
    _, source, calls = _setup(monkeypatch, tmp_path, has_audio=False)
    write_cut_preview(source, [("10", "20")], tmp_path / "no-audio.mp4", padding_seconds="2")
    command = calls[0][0]
    graph = command[command.index("-filter_complex") + 1]
    assert "concat=n=2:v=1:a=0" in graph
    assert "atrim=" not in graph
    assert "[outa]" not in command


def test_cut_preview_rejects_empty_or_invalid_cut_intervals(tmp_path, monkeypatch):
    _, source, calls = _setup(monkeypatch, tmp_path)
    with pytest.raises(Pass2Error, match="at least one finalized CUT"):
        write_cut_preview(source, [], tmp_path / "empty.mp4")
    with pytest.raises(Pass2Error, match="CUT interval is invalid"):
        write_cut_preview(source, [("10", "10")], tmp_path / "invalid.mp4")
    assert calls == []


def test_cut_preview_rejects_padding_below_zero(tmp_path, monkeypatch):
    _, source, _ = _setup(monkeypatch, tmp_path)
    with pytest.raises(Pass2Error, match="finite and non-negative"):
        write_cut_preview(
            source, [("10", "20")], tmp_path / "bad-padding.mp4", padding_seconds="-0.1"
        )
