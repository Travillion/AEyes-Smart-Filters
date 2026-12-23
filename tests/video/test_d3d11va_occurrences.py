from fractions import Fraction

import pytest

from aeyes.video.d3d11va_occurrences import compare_occurrences, parse_d3d11va_occurrences


def metadata(*points):
    return ["showinfo config in time_base: 1/1000, frame_rate: 4/1"] + [
        f"[Parsed_showinfo_0] n: {ordinal} pts: {pts} pts_time:0 fmt:d3d11"
        for ordinal, pts in enumerate(points)
    ]


def test_census_retains_repeated_decoded_occurrences_independently_of_packets():
    ticks = parse_d3d11va_occurrences(metadata(0, 0, 250, 500), Fraction(1, 1000))
    result = compare_occurrences(ticks, [0, 500, 250, 0])
    assert result["status"] == "unsupported"
    assert result["ambiguous_pts"] == [{"pts": 0, "decode_ordinals": [0, 1]}]
    assert result["packet_census_differences"] == []


def test_census_handles_reordered_packets_and_reports_missing_pts():
    assert compare_occurrences([0, 250, 500], [0, 500, 250])["status"] == "compatible"
    result = compare_occurrences([0, 250, 500], [0, 500, None])
    assert result["status"] == "unsupported"
    assert result["packet_census_differences"] == [
        {"pts": 250, "hardware_occurrences": 1, "source_packets": 0},
        {"pts": None, "hardware_occurrences": 0, "source_packets": 1},
    ]


@pytest.mark.parametrize("lines", [
    metadata(0, "NOPTS"),
    metadata(250, 0),
    [line.replace("fmt:d3d11", "fmt:yuv420p") for line in metadata(0)],
    [line.replace("1/1000", "1/90000") for line in metadata(0)],
    [line.replace("n: 1", "n: 2") for line in metadata(0, 250)],
])
def test_census_fails_closed_on_unsupported_observations(lines):
    with pytest.raises(ValueError, match="census"):
        parse_d3d11va_occurrences(lines, Fraction(1, 1000))


def test_occurrence_diagnostic_matches_packet_and_short_software_censuses(tmp_path, monkeypatch):
    import shutil
    import subprocess
    import sys

    from aeyes.video import d3d11va_occurrences

    if not (shutil.which("ffmpeg") and shutil.which("ffprobe")):
        pytest.skip("FFmpeg and FFprobe are required")
    movie = tmp_path / "repeated.mkv"
    popen = subprocess.Popen
    subprocess.run([
        "ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi",
        "-i", "testsrc2=size=96x64:rate=8", "-frames:v", "8",
        "-vf", "setpts=floor(N/2)", "-fps_mode", "passthrough", "-c:v", "libx264",
        "-bf", "0", str(movie),
    ], check=True, timeout=30)

    def stub_hardware(command, **kwargs):
        if "showinfo=checksum=0" not in command:
            return popen(command, **kwargs)
        assert "-ss" not in command and "-t" not in command
        assert command[command.index("-vf") + 1] == "showinfo=checksum=0"
        assert command[command.index("-hwaccel_output_format") + 1] == "d3d11"
        for line in metadata(0, 0, 125, 125, 250, 250, 375, 375):
            kwargs["stderr"].write((line + "\n").encode())
        return popen([sys.executable, "-c", "print('frame=8')"], **kwargs)

    monkeypatch.setattr(d3d11va_occurrences.subprocess, "Popen", stub_hardware)
    report = d3d11va_occurrences.diagnose_d3d11va_occurrences(movie, short_software_reference=True)
    assert report["status"] == "unsupported"
    assert report["packet_census_differences"] == []
    assert report["short_software_reference"]["ordinal_differences"] == []
    assert report["ambiguous_pts"] == report["short_software_reference"]["ambiguous_pts"]
    assert report["ambiguous_pts"][0] == {"pts": 0, "decode_ordinals": [0, 1]}


def test_production_hevc_main10_hdr_mkv_census_retains_offset_and_irregular_pts(tmp_path, monkeypatch):
    import json
    import shutil
    import subprocess
    import sys

    from aeyes.video import d3d11va_occurrences

    if not (shutil.which("ffmpeg") and shutil.which("ffprobe")):
        pytest.skip("FFmpeg and FFprobe are required")
    encoder = subprocess.run(["ffmpeg", "-hide_banner", "-encoders"], capture_output=True, text=True, check=True)
    if "libx265" not in encoder.stdout:
        pytest.skip("HEVC fixture requires libx265")
    movie = tmp_path / "hdr-irregular-offset.mkv"
    popen = subprocess.Popen
    subprocess.run([
        "ffmpeg", "-nostdin", "-v", "error", "-filter_threads", "1", "-f", "lavfi",
        "-i", "testsrc2=size=96x64:rate=8", "-frames:v", "8",
        "-vf", "format=yuv420p10le,setpts=N+floor(N/2)", "-fps_mode", "passthrough",
        "-c:v", "libx265", "-x265-params", "pools=none:frame-threads=1:log-level=error:hdr10=1:colorprim=bt2020:transfer=smpte2084:colormatrix=bt2020nc",
        "-color_primaries", "bt2020", "-color_trc", "smpte2084", "-colorspace", "bt2020nc",
        "-output_ts_offset", "3", str(movie),
    ], check=True, timeout=30)
    packet_report = subprocess.run([
        "ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
        "packet=pts", "-of", "json", str(movie),
    ], check=True, capture_output=True, text=True)
    ticks = sorted(item["pts"] for item in json.loads(packet_report.stdout)["packets"])

    def stub_hardware(command, **kwargs):
        if "showinfo=checksum=0" not in command:
            return popen(command, **kwargs)
        assert "-copyts" in command
        for line in metadata(*ticks):
            kwargs["stderr"].write((line + "\n").encode())
        return popen([sys.executable, "-c", "print('frame=8')"], **kwargs)

    monkeypatch.setattr(d3d11va_occurrences.subprocess, "Popen", stub_hardware)
    observed, report = d3d11va_occurrences.observe_d3d11va_occurrences(movie)
    assert observed == ticks and ticks[0] == 3000
    assert report["status"] == "compatible"
    assert report["variable_pts_spacing"] is True
    assert report["start_pts"] == 3000
    assert report["codec"] == "hevc"
    assert report["pixel_format"] == "yuv420p10le"
    assert report["color_transfer"] == "smpte2084"
    assert "matroska" in report["container"]


@pytest.mark.parametrize("local", [(250, 250, 500), (250, 750), (250,)])
def test_software_cross_decode_checks_the_local_successor_before_exposing_the_frame(local):
    from types import SimpleNamespace

    from aeyes.video.sampler import MediaSamplingError, _verify_local_occurrences

    base = Fraction(1, 1000)
    frames = iter(SimpleNamespace(pts=pts, time_base=base, is_corrupt=False) for pts in local)
    qualified = [0, 250, 500, 750]
    with pytest.raises(MediaSamplingError, match="qualified D3D11VA occurrence sequence"):
        next(_verify_local_occurrences(frames, qualified, base))

    valid = iter(SimpleNamespace(pts=pts, time_base=base, is_corrupt=False) for pts in qualified[1:])
    assert [frame.pts for frame in _verify_local_occurrences(valid, qualified, base)] == qualified[1:]
