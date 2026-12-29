"""Movie ASS parser, timing, and actual libass raster coverage."""

import shutil
import subprocess
from fractions import Fraction

import pytest

from aeyes.project.movie_ass import blackout_times, parse_srt, render_v1, style_v1, union

DURATION = Fraction(12001, 10000)
TALK = "1\n00:00:00,120 --> 00:00:00,804\n<i>¡Hola, 世界!</i>\n<b>Salut</b>"
SRT = TALK + "\n\n2\n00:00:00,700 --> 00:00:01,200\nSecond cue\n"


def test_exact_union_and_outward_quantization():
    exact = union(
        [
            (Fraction(0), Fraction("0.102"), ["start"]),
            (Fraction("0.1"), Fraction("0.2"), ["overlap"]),
            (Fraction("0.2"), Fraction("0.305"), ["adjacent"]),
            (Fraction("0.309"), Fraction("0.401"), ["sub-centisecond gap"]),
            (Fraction("1.197"), DURATION, ["terminal"]),
        ]
    )
    assert [(a, b) for a, b, _ in exact] == [
        (0, Fraction("0.305")),
        (Fraction("0.309"), Fraction("0.401")),
        (Fraction("1.197"), DURATION),
    ]
    rounded = blackout_times(exact)
    assert [(a, b) for a, b, _ in rounded] == [(0, 41), (119, 121)]
    assert rounded[0][2] == {"start", "overlap", "adjacent", "sub-centisecond gap"}
    assert b"Dialogue: 0,0:00:01.19,0:00:01.21,Blackout" in render_v1(
        style_v1(320, 180), rounded, []
    )


@pytest.mark.parametrize("encoding", ["utf-8", "utf-8-sig", "utf-16"])
def test_unicode_multiline_overlapping_srt(encoding):
    raw = SRT.replace("\n", "\r\n").encode(encoding)
    cues = parse_srt(raw, DURATION, "utf-8-sig" if encoding == "utf-8" else encoding)
    assert cues == [[120, 804, "<i>¡Hola, 世界!</i>\n<b>Salut</b>"], [700, 1200, "Second cue"]]
    dialogue_only = render_v1(style_v1(320, 180), [], cues).decode()
    assert "Dialogue: 0," not in dialogue_only
    assert r"{\i1}¡Hola, 世界!{\i0}\N{\b1}Salut{\b0}" in dialogue_only
    assert "Dialogue: 1,0:00:00.12,0:00:00.80,Dialogue" in dialogue_only


@pytest.mark.parametrize(
    ("raw", "encoding", "error"),
    [
        (b"\xff", "utf-8-sig", "Cannot decode"),
        (SRT.encode(), "latin-1", "Unsupported SRT encoding"),
        (SRT.encode("utf-16-le"), "utf-16", "byte-order mark"),
        (SRT.replace("00:00:00,120", "00:00:60,000").encode(), "utf-8-sig", "Malformed"),
        (SRT.replace("00:00:01,200", "00:00:01,202").encode(), "utf-8-sig", "duration"),
        (SRT.replace("00:00:01,200", "00:00:00,600").encode(), "utf-8-sig", "increase"),
        (TALK.replace("</i>", "</b>").encode(), "utf-8-sig", "Unbalanced"),
        (
            TALK.replace("<i>", '<font color="red">').encode(),
            "utf-8-sig",
            "Unsupported SRT formatting",
        ),
        (b"1\n00:00:00,120 --> 00:00:00,804\n", "utf-8-sig", "Missing dialogue"),
    ],
)
def test_invalid_srt_is_rejected(raw, encoding, error):
    with pytest.raises(ValueError, match=error):
        parse_srt(raw, DURATION, encoding)


def test_explicit_windows_encoding_and_literal_ass_text():
    raw = "00:00:00,006 --> 00:00:00,009\nCafé {\\p1} \\N\\n\\h \\{} <b>ok</b>"
    cues = parse_srt(raw.encode("cp1252"), DURATION, "cp1252")
    line = render_v1(style_v1(320, 180), [], cues).decode().splitlines()[-1]
    escaped = "\\\u2060"
    assert line.endswith(
        "Café \\{"
        + escaped
        + "p1\\} "
        + (escaped + "N" + escaped + "n" + escaped + "h")
        + " "
        + escaped
        + r"\{\} {\b1}ok{\b0}"
    )
    assert line.startswith("Dialogue: 1,0:00:00.00,0:00:00.01")


@pytest.fixture(scope="module")
def ffmpeg_ass():
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        pytest.skip("FFmpeg is required for raster validation")
    filters = subprocess.check_output([ffmpeg, "-hide_banner", "-filters"], text=True)
    if "Render ASS subtitles" not in filters:
        pytest.skip("FFmpeg needs libass")
    return ffmpeg


@pytest.mark.parametrize(
    ("width", "height", "sar"),
    [
        (320, 180, "1/1"),
        (426, 180, "1/1"),
        (240, 180, "1/1"),
        (180, 320, "1/1"),
        (320, 240, "4/3"),
        (3840, 2160, "1/1"),
    ],
)
def test_libass_covers_every_pixel_and_preserves_dialogue(
    tmp_path,
    ffmpeg_ass,
    width,
    height,
    sar,
):
    script = tmp_path / "test.ass"
    script.write_bytes(
        render_v1(
            style_v1(width, height),
            [(1, 3, [])],
            [
                [20, 30, r"Visible {\p1} \N"],
            ],
        )
    )
    raster = subprocess.run(
        [
            ffmpeg_ass,
            "-nostdin",
            "-v",
            "error",
            "-filter_threads",
            "1",
            "-f",
            "lavfi",
            "-i",
            f"color=white:size={width}x{height}:rate=100",
            "-vf",
            f"setsar={sar},ass=test.ass",
            "-frames:v",
            "4",
            "-threads",
            "1",
            "-pix_fmt",
            "rgb24",
            "-f",
            "rawvideo",
            "pipe:1",
        ],
        cwd=tmp_path,
        check=True,
        capture_output=True,
        timeout=60,
    ).stdout
    frame = width * height * 3
    assert len(raster) == 4 * frame
    assert min(raster[:frame]) >= 250
    assert not any(raster[frame : 2 * frame])  # Includes all four edges.
    dialogue = raster[2 * frame : 3 * frame]
    assert max(dialogue) >= 200
    assert not any(dialogue[: width * height * 3 // 2])
    for y in range(height):
        row_start = y * width * 3
        assert (
            dialogue[row_start : row_start + 3]
            == dialogue[row_start + width * 3 - 3 : row_start + width * 3]
            == b"\0" * 3
        )
    assert min(raster[3 * frame :]) >= 250
