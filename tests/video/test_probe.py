from fractions import Fraction
from pathlib import Path

from aeyes.video.probe import parse_probe_data


def test_parse_probe_data():
    data = {
        "format": {
            "format_name": "matroska,webm",
            "duration": "7200.500",
            "size": "15000000000",
            "bit_rate": "16665000",
        },
        "streams": [
            {
                "index": 0,
                "codec_type": "video",
                "codec_name": "hevc",
                "width": 3840,
                "height": 2160,
                "avg_frame_rate": "24000/1001",
                "r_frame_rate": "24000/1001",
                "pix_fmt": "yuv420p10le",
                "color_transfer": "smpte2084",
                "color_primaries": "bt2020",
                "color_space": "bt2020nc",
                "bits_per_raw_sample": "10",
                "time_base": "1/90000",
                "duration_ts": "648000000",
                "start_pts": "0",
            },
            {
                "index": 1,
                "codec_type": "audio",
                "codec_name": "truehd",
                "channels": 8,
                "sample_rate": "48000",
                "tags": {"language": "eng"},
            },
        ],
    }

    result = parse_probe_data(Path("movie.mkv"), data)

    assert result.duration == 7200.500
    assert result.format_name == "matroska,webm"
    assert result.size_bytes == 15_000_000_000

    video = result.primary_video
    assert video is not None
    assert video.codec == "hevc"
    assert video.width == 3840
    assert video.height == 2160
    assert video.frame_rate == Fraction(24000, 1001)
    assert video.is_hdr
    assert video.time_base == Fraction(1, 90_000)
    assert video.duration_ts == 648_000_000
    assert video.start_pts == 0
    assert result.has_hdr_video

    audio = result.audio_streams[0]
    assert audio.codec == "truehd"
    assert audio.channels == 8
    assert audio.sample_rate == 48000
    assert audio.language == "eng"


def test_duration_falls_back_to_stream_duration():
    data = {
        "format": {},
        "streams": [
            {
                "index": 0,
                "codec_type": "video",
                "duration": "120.5",
            }
        ],
    }

    result = parse_probe_data(Path("movie.mkv"), data)

    assert result.duration == 120.5
