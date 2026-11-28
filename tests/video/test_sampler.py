import shutil
import subprocess
from decimal import Decimal

import pytest

from aeyes.video.sampler import (
    SUPPORTED_SAMPLE_RATES,
    _normalization_filter,
    iter_sampled_frames,
)
from aeyes.video.timestamps import TimeRange


@pytest.fixture(scope="module")
def sample_video(tmp_path_factory):
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        pytest.skip("FFmpeg is not installed.")

    output = tmp_path_factory.mktemp("video") / "sampler_test.mp4"

    subprocess.run(
        [
            ffmpeg,
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=640x360:rate=24000/1001:duration=5",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-g",
            "24",
            "-y",
            str(output),
        ],
        check=True,
        capture_output=True,
    )

    return output


@pytest.mark.parametrize("sample_rate", SUPPORTED_SAMPLE_RATES)
def test_sampling_rates(sample_video, sample_rate):
    time_range = TimeRange(Decimal(0), Decimal(5))

    frames = list(iter_sampled_frames(sample_video, time_range, sample_rate, decoder="software"))

    assert len(frames) == 5 * sample_rate

    assert frames[0].requested_timestamp == Decimal(0)
    assert frames[0].timestamp == Decimal(0)

    assert frames[-1].requested_timestamp < time_range.end
    assert all(frame.timestamp < time_range.end for frame in frames)


def test_sampled_images_are_rgb(sample_video):
    frames = list(
        iter_sampled_frames(
            sample_video,
            TimeRange(Decimal(0), Decimal(1)),
            sample_rate=2,
            decoder="software",
        )
    )

    assert len(frames) == 2

    image = frames[0].image

    assert image.shape == (360, 640, 3)
    assert str(image.dtype) == "uint8"


def test_actual_timestamps_are_monotonic(sample_video):
    frames = list(
        iter_sampled_frames(
            sample_video,
            TimeRange(Decimal(0), Decimal(5)),
            sample_rate=6,
            decoder="software",
        )
    )

    timestamps = [frame.timestamp for frame in frames]

    assert timestamps == sorted(timestamps)
    assert len(timestamps) == len(set(timestamps))


def test_range_sampling_seeks_into_video(sample_video):
    time_range = TimeRange(Decimal(2), Decimal(4))

    frames = list(iter_sampled_frames(sample_video, time_range, sample_rate=2, decoder="software"))

    assert len(frames) == 4
    assert frames[0].requested_timestamp == Decimal(2)
    assert frames[-1].requested_timestamp == Decimal("3.5")

    frame_duration = Decimal(1001) / Decimal(24000)

    for frame in frames:
        assert frame.timestamp >= frame.requested_timestamp
        assert frame.timestamp - frame.requested_timestamp < frame_duration


def test_requested_and_actual_timestamps_are_recorded(sample_video):
    frames = list(
        iter_sampled_frames(
            sample_video,
            TimeRange(Decimal(0), Decimal(1)),
            sample_rate=2,
            decoder="software",
        )
    )

    assert frames[0].requested_timestamp == Decimal(0)
    assert frames[0].timestamp == Decimal(0)
    assert frames[0].pts is not None
    assert frames[0].time_base > 0
    assert frames[0].timestamp_error == Decimal(0)


def test_unsupported_sample_rate_is_rejected():
    with pytest.raises(ValueError, match="Unsupported sample rate"):
        list(
            iter_sampled_frames(
                "unused.mp4",
                TimeRange(Decimal(0), Decimal(5)),
                sample_rate=3,
                decoder="software",
            )
        )



def test_d3d11va_filter_normalizes_hdr_and_removes_metadata():
    filters = _normalization_filter(
        "yuv420p10le",
        True,
        Decimal("10"),
        Decimal("12"),
        2,
    )

    assert filters.startswith("hwdownload,format=p010le,")
    assert "select=gte(t\\,10+selected_n*0.5)*lt(t\\,12)" in filters
    assert "tonemap=tonemap=hable:desat=0" in filters
    assert "format=rgb24" in filters
    assert "MASTERING_DISPLAY_METADATA" in filters
    assert "CONTENT_LIGHT_LEVEL" in filters


def test_d3d11va_filter_converts_sdr_without_tone_mapping():
    filters = _normalization_filter(
        "yuv420p",
        False,
        Decimal("0"),
        Decimal("5"),
        4,
    )

    assert "format=nv12" in filters
    assert (
        "scale=in_color_matrix=bt709:out_color_matrix=bt709:"
        "in_range=auto:out_range=pc"
    ) in filters
    assert "in_range=tv" not in filters
    assert "zscale=" not in filters
    assert "tonemap=" not in filters


def test_unavailable_decoder_is_rejected():
    with pytest.raises(ValueError, match="Unsupported decoder"):
        list(
            iter_sampled_frames(
                "unused.mp4",
                TimeRange(Decimal(0), Decimal(5)),
                decoder="qsv",
            )
        )
