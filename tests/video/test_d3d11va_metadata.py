from decimal import Decimal
from fractions import Fraction

import pytest

from aeyes.video.d3d11va_metadata import parse_showinfo_metadata
from aeyes.video.sampling import ExplicitTimestampPolicy
from aeyes.video.timestamps import TimeRange


def _schedule():
    return ExplicitTimestampPolicy(
        (Decimal("1.1"), Decimal("1.7"), Decimal("2.35"))
    ).build_schedule(TimeRange(Decimal("1"), Decimal("3")))


def test_parse_showinfo_metadata_preserves_pts_and_schedule_targets():
    stderr = """
[Parsed_showinfo_1] config in time_base: 1/24000, frame_rate: 24000/1001
[Parsed_showinfo_1] n: 0 pts: 26400 pts_time:1.1 fmt:d3d11 s:1920x1080
[Parsed_showinfo_1] n: 1 pts: 40800 pts_time:1.7 fmt:d3d11 s:1920x1080
[Parsed_showinfo_1] n: 2 pts: 56400 pts_time:2.35 fmt:d3d11 s:1920x1080
"""
    frames = parse_showinfo_metadata(stderr, _schedule(), Decimal("0"))

    assert [frame.index for frame in frames] == [0, 1, 2]
    assert [frame.requested_timestamp for frame in frames] == [
        Decimal("1.1"), Decimal("1.7"), Decimal("2.35")
    ]
    assert [frame.pts for frame in frames] == [26400, 40800, 56400]
    assert all(frame.time_base == Fraction(1, 24000) for frame in frames)
    assert [frame.timestamp for frame in frames] == [
        Decimal("1.1"), Decimal("1.7"), Decimal("2.35")
    ]
    assert all((frame.width, frame.height) == (1920, 1080) for frame in frames)
    assert all(not hasattr(frame, "image") for frame in frames)


def test_parse_showinfo_metadata_applies_nonzero_timeline_origin():
    stderr = """
[Parsed_showinfo_1] config in time_base: 1/1000, frame_rate: 24/1
[Parsed_showinfo_1] n: 0 pts: 6100 pts_time:6.1 fmt:d3d11 s:3840x2160
"""
    frames = parse_showinfo_metadata(
        stderr,
        ExplicitTimestampPolicy((Decimal("1.1"),)).build_schedule(
            TimeRange(Decimal("1"), Decimal("2"))
        ),
        Decimal("5"),
    )

    assert frames[0].timestamp == Decimal("1.1")
    assert frames[0].pts == 6100
    assert frames[0].time_base == Fraction(1, 1000)


@pytest.mark.parametrize(
    "stderr, message",
    [
        ("", "time base"),
        (
            "[Parsed_showinfo_1] config in time_base: 0/1000\n"
            "[Parsed_showinfo_1] n: 0 pts: 1 pts_time:0.001 fmt:d3d11 s:1x1",
            "invalid time base",
        ),
    ],
)
def test_parse_showinfo_metadata_rejects_missing_or_invalid_time_base(stderr, message):
    with pytest.raises(RuntimeError, match=message):
        parse_showinfo_metadata(stderr, _schedule(), Decimal("0"))


def test_parse_showinfo_metadata_rejects_more_frames_than_schedule():
    stderr = """
[Parsed_showinfo_1] config in time_base: 1/1000, frame_rate: 24/1
[Parsed_showinfo_1] n: 0 pts: 1100 pts_time:1.1 fmt:d3d11 s:10x10
[Parsed_showinfo_1] n: 1 pts: 1700 pts_time:1.7 fmt:d3d11 s:10x10
[Parsed_showinfo_1] n: 2 pts: 2350 pts_time:2.35 fmt:d3d11 s:10x10
[Parsed_showinfo_1] n: 3 pts: 2400 pts_time:2.4 fmt:d3d11 s:10x10
"""
    with pytest.raises(RuntimeError, match="more frames"):
        parse_showinfo_metadata(stderr, _schedule(), Decimal("0"))


def test_d3d11va_metadata_pass_uses_showinfo_without_hwdownload(
    tmp_path, monkeypatch
):
    from types import SimpleNamespace
    import subprocess

    from aeyes.video.d3d11va_metadata import iter_d3d11va_scheduled_frame_metadata

    media = tmp_path / "clip.mkv"
    media.write_bytes(b"fixture")
    stream = SimpleNamespace(time_base=Fraction(1, 1000))
    reference = SimpleNamespace(
        streams=SimpleNamespace(video=[stream]),
        __enter__=lambda self: self,
        __exit__=lambda self, *args: None,
    )

    class Reference:
        streams = SimpleNamespace(video=[stream])

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return None

    monkeypatch.setattr(
        "aeyes.video.d3d11va_metadata.probe_media",
        lambda source: SimpleNamespace(
            primary_video=SimpleNamespace(index=0, codec="h264")
        ),
        raising=False,
    )
    monkeypatch.setattr(
        "aeyes.video.d3d11va_metadata.av.open",
        lambda *args, **kwargs: Reference(),
    )
    monkeypatch.setattr(
        "aeyes.video.d3d11va_metadata._unused",
        lambda: None,
        raising=False,
    )
    monkeypatch.setattr(
        "aeyes.video.sampler._timeline_origin",
        lambda *args: Decimal("0"),
    )
    monkeypatch.setattr(
        "aeyes.video.sampler._schedule_selection_expression",
        lambda *args: r"select=gte(t\\,1.1)",
    )
    monkeypatch.setattr(
        "aeyes.video.sampler._d3d11va_decoder_options",
        lambda codec: [],
    )
    monkeypatch.setattr(
        "aeyes.video.d3d11va_metadata.shutil.which",
        lambda executable: "ffmpeg.exe",
    )
    captured = {}

    def fake_run(command, **kwargs):
        captured["command"] = command
        stderr = (
            "[Parsed_showinfo_1] config in time_base: 1/1000, frame_rate: 24/1\\n"
            "[Parsed_showinfo_1] n: 0 pts: 1100 pts_time:1.1 fmt:d3d11 s:640x360\\n"
        )
        return subprocess.CompletedProcess(command, 0, stdout="", stderr=stderr)

    monkeypatch.setattr(
        "aeyes.video.d3d11va_metadata.subprocess.run",
        fake_run,
    )

    frames = list(
        iter_d3d11va_scheduled_frame_metadata(
            media,
            ExplicitTimestampPolicy((Decimal("1.1"),)).build_schedule(
                TimeRange(Decimal("1"), Decimal("2"))
            ),
        )
    )

    command = captured["command"]
    filter_graph = command[command.index("-vf") + 1]
    assert "showinfo" in filter_graph
    assert "hwdownload" not in filter_graph
    assert command[-2:] == ["-f", "null"]
    assert len(frames) == 1
    assert frames[0].pts == 1100
