import shutil
import subprocess
from decimal import Decimal
from fractions import Fraction
from pathlib import Path

import av
import pytest

from aeyes.analysis.sampling_plan import plan_initial_frame_transfer
from aeyes.analysis.windows import iter_analysis_windows
from aeyes.video.normalization import FrameNormalizer
from aeyes.video.sampler import (
    SUPPORTED_SAMPLE_RATES,
    _d3d11va_decoder_options,
    _normalization_filter,
    _normalization_filter_for_schedule,
    _sampling_target,
    _schedule_selection_expression,
    iter_sampled_frames,
    iter_scheduled_frame_metadata,
    iter_scheduled_frames,
)
from aeyes.video.sampling import ExplicitTimestampPolicy, UniformFpsPolicy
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
    assert [frame.requested_timestamp for frame in frames] == list(
        UniformFpsPolicy(sample_rate).build_schedule(time_range).requested_timestamps
    )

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
        Decimal(10),
        Decimal(12),
        2,
    )

    assert filters.startswith("select=gte(")
    assert filters.index("select=") < filters.index("hwdownload,")
    assert filters.index("hwdownload,") < filters.index("format=p010le,")
    assert "select=gte(t\\,10+selected_n*0.5)*lt(t\\,12)" in filters
    assert "tonemap=tonemap=hable:desat=0" in filters
    assert "format=rgb24" in filters
    assert "MASTERING_DISPLAY_METADATA" in filters
    assert "CONTENT_LIGHT_LEVEL" in filters


def test_d3d11va_filter_converts_sdr_without_tone_mapping():
    filters = _normalization_filter(
        "yuv420p",
        False,
        Decimal(0),
        Decimal(5),
        4,
    )

    assert filters.startswith("select=gte(")
    assert filters.index("select=") < filters.index("hwdownload,")
    assert filters.index("hwdownload,") < filters.index("format=nv12,")
    assert (
        "scale=in_color_matrix=bt709:out_color_matrix=bt709:in_range=auto:out_range=pc"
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


def test_review_timestamp_clusters_split_only_at_large_gaps():
    from aeyes.video.sampler import _cluster_requested_timestamps

    timestamps = (
        Decimal("1.1"),
        Decimal("1.7"),
        Decimal("3.7"),
        Decimal("3.9"),
        Decimal("8.0"),
    )

    assert _cluster_requested_timestamps(timestamps) == (
        (Decimal("1.1"), Decimal("1.7"), Decimal("3.7"), Decimal("3.9")),
        (Decimal("8.0"),),
    )
    assert _cluster_requested_timestamps((), max_gap=Decimal(1)) == ()


def test_exact_timestamp_sampling_returns_distinct_frames_in_order(sample_video):
    from aeyes.video.sampler import iter_frames_at_timestamps

    requested = (
        Decimal("1.1"),
        Decimal("1.7"),
        Decimal("2.35"),
    )
    frames = list(
        iter_frames_at_timestamps(
            sample_video,
            requested,
            decoder="software",
        )
    )

    assert len(frames) == len(requested)
    assert [frame.requested_timestamp for frame in frames] == list(requested)
    assert [frame.timestamp for frame in frames] == sorted(frame.timestamp for frame in frames)
    assert len({frame.timestamp for frame in frames}) == len(frames)
    assert all(frame.timestamp >= frame.requested_timestamp for frame in frames)
    assert all(frame.image.shape == (360, 640, 3) for frame in frames)


def test_exact_timestamp_sampling_seeks_again_after_large_timestamp_gap(sample_video):
    from aeyes.video.sampler import iter_frames_at_timestamps

    requested = (Decimal("1.1"), Decimal("1.7"), Decimal("4.0"))
    frames = list(iter_frames_at_timestamps(sample_video, requested, decoder="software"))

    assert [frame.requested_timestamp for frame in frames] == list(requested)
    assert [frame.timestamp for frame in frames] == sorted(frame.timestamp for frame in frames)
    assert len({(frame.pts, frame.time_base) for frame in frames}) == len(requested)
    assert all(frame.timestamp >= target for frame, target in zip(frames, requested, strict=True))


def test_exact_timestamp_sampling_rejects_non_increasing_targets():
    from aeyes.video.sampler import iter_frames_at_timestamps

    with pytest.raises(ValueError, match="strictly increasing"):
        list(
            iter_frames_at_timestamps(
                "unused.mp4",
                [Decimal(1), Decimal(1)],
            )
        )


def test_exact_timestamp_sampling_uses_shared_d3d11va_schedule(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from aeyes.video.sampler import iter_frames_at_timestamps

    media = tmp_path / "movie.mkv"
    media.write_bytes(b"fixture")
    calls = []
    monkeypatch.setattr(
        "aeyes.video.probe.probe_media",
        lambda path: SimpleNamespace(primary_video=object(), duration=Decimal(10)),
    )

    def fake_scheduled_frames(path, schedule, decoder):
        calls.append((path, schedule, decoder))
        return iter(())

    monkeypatch.setattr("aeyes.video.sampler.iter_scheduled_frames", fake_scheduled_frames)
    requested = (Decimal("1.1"), Decimal("4.25"), Decimal("8.753"))

    assert list(iter_frames_at_timestamps(media, requested, decoder="d3d11va")) == []
    path, schedule, decoder = calls[0]
    assert path == media.resolve()
    assert schedule.requested_timestamps == requested
    assert schedule.time_range == TimeRange(Decimal("1.1"), Decimal("9.753"))
    assert decoder == "d3d11va"


def test_exact_timestamp_sampling_bounds_decode_tail_at_movie_end(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from aeyes.video.sampler import iter_frames_at_timestamps

    media = tmp_path / "movie.mkv"
    media.write_bytes(b"fixture")
    monkeypatch.setattr(
        "aeyes.video.probe.probe_media",
        lambda path: SimpleNamespace(primary_video=object(), duration=Decimal(10)),
    )
    captured = []

    def fake_scheduled_frames(path, schedule, decoder):
        captured.append(schedule)
        return iter(())

    monkeypatch.setattr("aeyes.video.sampler.iter_scheduled_frames", fake_scheduled_frames)
    requested = (Decimal("9.5"), Decimal("9.9"))

    list(iter_frames_at_timestamps(media, requested, decoder="d3d11va"))

    assert captured[0].requested_timestamps == requested
    assert captured[0].time_range == TimeRange(Decimal("9.5"), Decimal(10))


def test_d3d11va_timestamp_sampler_stops_after_requested_frames(tmp_path, monkeypatch):
    from types import SimpleNamespace

    import numpy as np

    from aeyes.video.sampler import _iter_d3d11va_scheduled_frames

    media = tmp_path / "movie.mkv"
    media.write_bytes(b"fixture")
    video_info = SimpleNamespace(
        index=0,
        codec="h264",
        pixel_format="yuv420p",
        is_hdr=False,
    )
    monkeypatch.setattr(
        "aeyes.video.probe.probe_media",
        lambda path: SimpleNamespace(primary_video=video_info),
    )

    class FakeContainer:
        start_time = None
        streams = SimpleNamespace(
            video=[SimpleNamespace(time_base=Fraction(1, 1000), start_time=None)]
        )

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return None

        def decode(self, stream):
            return iter(
                (
                    SimpleNamespace(
                        pts=1100,
                        time_base=Fraction(1, 1000),
                        width=640,
                        height=360,
                        to_ndarray=lambda format: np.zeros((360, 640, 3), dtype=np.uint8),
                    ),
                )
            )

    monkeypatch.setattr("aeyes.video.sampler.av.open", lambda *args, **kwargs: FakeContainer())
    monkeypatch.setattr("aeyes.video.sampler.shutil.which", lambda executable: "ffmpeg.exe")
    captured = {}

    def fake_run(command, **kwargs):
        captured["command"] = command
        Path(command[-1]).write_bytes(b"normalized")
        return subprocess.CompletedProcess(command, 0, stdout=b"", stderr=b"")

    monkeypatch.setattr("aeyes.video.sampler.subprocess.run", fake_run)
    schedule = ExplicitTimestampPolicy((Decimal("1.1"),)).build_schedule(
        TimeRange(Decimal(1), Decimal(2))
    )

    frames = list(_iter_d3d11va_scheduled_frames(media, schedule, "ffmpeg"))

    command = captured["command"]
    assert command[command.index("-ss") + 1] == "1"
    assert command[command.index("-t") + 1] == "1"
    assert command[command.index("-frames:v") + 1] == "1"
    assert len(frames) == 1
    assert frames[0].timestamp == Decimal("1.1")


def test_explicit_schedule_is_consumed_by_software_sampler(sample_video):
    schedule = ExplicitTimestampPolicy(
        (Decimal("1.1"), Decimal("1.7"), Decimal("2.35"))
    ).build_schedule(TimeRange(Decimal(1), Decimal(3)))

    frames = list(iter_scheduled_frames(sample_video, schedule, decoder="software"))

    assert [frame.requested_timestamp for frame in frames] == [
        Decimal("1.1"),
        Decimal("1.7"),
        Decimal("2.35"),
    ]
    assert all(frame.timestamp >= frame.requested_timestamp for frame in frames)
    assert len({frame.pts for frame in frames}) == len(frames)


def test_d3d11va_filter_maps_explicit_schedule_targets_in_order():
    schedule = ExplicitTimestampPolicy(
        (Decimal("1.1"), Decimal("4.25"), Decimal("8.753"))
    ).build_schedule(TimeRange(Decimal(1), Decimal(9)))

    filters = _normalization_filter_for_schedule("yuv420p", False, schedule, Decimal("0.5"))
    selection = filters.split(",hwdownload", maxsplit=1)[0]

    assert selection.startswith("select=lt(selected_n\\,3)*gte(t\\,if(lt(selected_n\\,1)")
    assert "1.6" in selection
    assert "4.75" in selection
    assert "9.253" in selection
    assert "lt(t\\,9.5)" in selection


def test_explicit_schedule_ffmpeg_expression_matches_software_pts(sample_video, tmp_path):
    schedule = ExplicitTimestampPolicy(
        (Decimal("1.1"), Decimal("1.7"), Decimal("2.35"))
    ).build_schedule(TimeRange(Decimal(1), Decimal(3)))
    selection = _schedule_selection_expression(schedule, Decimal(0))
    output = tmp_path / "selected_frames.nut"
    ffmpeg = shutil.which("ffmpeg")
    assert ffmpeg is not None

    subprocess.run(
        [
            ffmpeg,
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            str(sample_video),
            "-vf",
            selection,
            "-fps_mode",
            "passthrough",
            "-c:v",
            "ffv1",
            "-f",
            "nut",
            "-y",
            str(output),
        ],
        check=True,
        capture_output=True,
    )

    with av.open(str(output), mode="r", format="nut") as container:
        stream = container.streams.video[0]
        selected_times = [
            Decimal(frame.pts)
            * Decimal(frame.time_base.numerator)
            / Decimal(frame.time_base.denominator)
            for frame in container.decode(stream)
        ]

    software_frames = list(iter_scheduled_frames(sample_video, schedule, decoder="software"))
    software_times = [frame.timestamp for frame in software_frames]

    assert len(selected_times) == len(schedule.targets)
    assert selected_times == software_times


def test_large_explicit_schedule_expression_parses_in_ffmpeg(sample_video):
    timestamps = tuple(Decimal(1) + Decimal(index) / Decimal(100) for index in range(103))
    schedule = ExplicitTimestampPolicy(timestamps).build_schedule(TimeRange(Decimal(1), Decimal(3)))
    selection = _schedule_selection_expression(schedule, Decimal(0))
    ffmpeg = shutil.which("ffmpeg")
    assert ffmpeg is not None

    subprocess.run(
        [
            ffmpeg,
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            str(sample_video),
            "-vf",
            selection,
            "-fps_mode",
            "passthrough",
            "-f",
            "null",
            "-y",
            "NUL",
        ],
        check=True,
        capture_output=True,
    )


def test_d3d11va_filter_bounds_large_irregular_schedules():
    schedule = ExplicitTimestampPolicy(
        tuple(Decimal("0.01") * index for index in range(1, 130))
    ).build_schedule(TimeRange(Decimal(0), Decimal(2)))

    with pytest.raises(ValueError, match="limited to 128 timestamps"):
        _normalization_filter_for_schedule("yuv420p", False, schedule, Decimal(0))


def test_software_sampling_uses_shared_ffmpeg_normalization(sample_video):
    frames = list(
        iter_sampled_frames(
            sample_video,
            TimeRange(Decimal(1), Decimal(2)),
            sample_rate=2,
            decoder="software",
        )
    )

    assert len(frames) == 2
    assert all(frame.image.shape == (360, 640, 3) for frame in frames)
    assert all(frame.image.dtype.name == "uint8" for frame in frames)
    assert all(frame.time_base > 0 for frame in frames)
    assert [frame.index for frame in frames] == [0, 1]


def test_software_frame_normalizer_converts_limited_range_sdr_to_rgb():
    frame = av.VideoFrame(32, 32, "yuv420p")
    frame.planes[0].update(bytes([16]) * frame.planes[0].buffer_size)
    frame.planes[1].update(bytes([128]) * frame.planes[1].buffer_size)
    frame.planes[2].update(bytes([128]) * frame.planes[2].buffer_size)
    frame.pts = 1234
    frame.time_base = Fraction(1, 1000)

    normalized = FrameNormalizer().normalize(frame, is_hdr=False)
    image = normalized.to_ndarray()

    assert normalized.format.name == "rgb24"
    assert image.shape == (32, 32, 3)
    assert str(image.dtype) == "uint8"
    # Limited-range black (Y=16, Cb=Cr=128) becomes full-range RGB black.
    assert int(image.max()) <= 2


def test_sampling_targets_do_not_accumulate_decimal_interval_drift():
    start = Decimal("166.007")
    target = _sampling_target(start, 45, 6)

    # The 46th target is exactly representable as 173.507 seconds. Repeated
    # Decimal addition of 1/6 used to drift slightly above this boundary.
    assert target == Fraction(173507, 1000)
    assert Decimal(target.numerator) / Decimal(target.denominator) == Decimal("173.507")


def test_sampling_targets_are_anchored_to_original_start():
    start = Decimal("166.007")
    targets = [_sampling_target(start, index, 6) for index in range(90)]

    assert targets[45] == Fraction(173507, 1000)
    assert targets == sorted(targets)
    assert len(targets) == len(set(targets))


@pytest.mark.parametrize("codec", ["vc1", "VC1"])
def test_vc1_d3d11va_requests_extra_hardware_frames(codec):
    assert _d3d11va_decoder_options(codec) == ["-extra_hw_frames", "32"]


@pytest.mark.parametrize("codec", ["h264", "hevc", "mpeg2video", None, ""])
def test_other_codecs_keep_default_d3d11va_frame_allocation(codec):
    assert _d3d11va_decoder_options(codec) == []


def test_metadata_prepass_matches_software_sampling_without_normalization(
    sample_video, monkeypatch
):
    schedule = UniformFpsPolicy(6).build_schedule(TimeRange(Decimal("0.25"), Decimal("4.25")))
    reference = list(iter_scheduled_frames(sample_video, schedule, decoder="software"))

    def fail_if_normalized(*args, **kwargs):
        raise AssertionError("Metadata-only prepass must not normalize pixels.")

    monkeypatch.setattr(
        "aeyes.video.sampler.normalize_selected_frames",
        fail_if_normalized,
    )
    metadata = list(iter_scheduled_frame_metadata(sample_video, schedule, decoder="software"))

    assert len(metadata) == len(reference)
    assert all(not hasattr(frame, "image") for frame in metadata)
    assert [
        (
            frame.index,
            frame.requested_timestamp,
            frame.timestamp,
            frame.pts,
            frame.time_base,
            frame.width,
            frame.height,
        )
        for frame in metadata
    ] == [
        (
            frame.index,
            frame.requested_timestamp,
            frame.timestamp,
            frame.pts,
            frame.time_base,
            frame.width,
            frame.height,
        )
        for frame in reference
    ]


def test_metadata_prepass_feeds_exact_window_transfer_plan(sample_video):
    time_range = TimeRange(Decimal(0), Decimal(5))
    schedule = UniformFpsPolicy(6).build_schedule(time_range)
    metadata = tuple(iter_scheduled_frame_metadata(sample_video, schedule, decoder="software"))
    windows = tuple(
        iter_analysis_windows(
            metadata,
            movie_duration=Decimal(5),
            window_seconds=Decimal(3),
            overlap_seconds=Decimal(1),
        )
    )

    plan = plan_initial_frame_transfer(windows, image_budget=12)

    assert len(metadata) == 30
    assert [len(window.frames) for window in windows] == [18, 18]
    assert [len(window.frame_keys) for window in plan.windows] == [12, 12]
    assert len(plan.frames) == len(plan.schedule.targets)
    assert len(plan.frames) < len(metadata)
    assert all(not hasattr(frame, "image") for frame in metadata)
    assert all(
        key in {frame.key for frame in plan.frames}
        for window in plan.windows
        for key in window.frame_keys
    )


def test_scheduled_metadata_dispatches_to_d3d11va_without_image_sampling(tmp_path, monkeypatch):
    from aeyes.video.sampler import SampledFrameMetadata

    media = tmp_path / "movie.mkv"
    media.write_bytes(b"fixture")
    schedule = ExplicitTimestampPolicy((Decimal("1.1"),)).build_schedule(
        TimeRange(Decimal(1), Decimal(2))
    )
    expected = SampledFrameMetadata(
        index=0,
        requested_timestamp=Decimal("1.1"),
        timestamp=Decimal("1.1"),
        pts=1100,
        time_base=Fraction(1, 1000),
        width=1920,
        height=1080,
    )
    calls = []

    def fake_d3d11va(path, requested_schedule):
        calls.append((path, requested_schedule))
        yield expected

    monkeypatch.setattr(
        "aeyes.video.d3d11va_metadata.iter_d3d11va_scheduled_frame_metadata",
        fake_d3d11va,
    )

    actual = tuple(iter_scheduled_frame_metadata(media, schedule, decoder="d3d11va"))

    assert actual == (expected,)
    assert calls == [(media.resolve(), schedule)]


def test_d3d11va_metadata_requires_complete_schedule():
    from aeyes.video.d3d11va_metadata import parse_showinfo_metadata

    schedule = ExplicitTimestampPolicy((Decimal("1.1"), Decimal("1.7"))).build_schedule(
        TimeRange(Decimal(1), Decimal(2))
    )
    stderr = (
        "config in time_base: 1/1000, frame_rate: 24/1\n"
        "showinfo n: 0 pts: 1600 pts_time:1.6 s: 640x360\n"
    )

    with pytest.raises(RuntimeError, match="incomplete sampling schedule: selected 1 of 2"):
        parse_showinfo_metadata(stderr, schedule, Decimal("0.5"))


def test_d3d11va_metadata_preserves_origin_and_validates_selected_timestamps():
    from aeyes.video.d3d11va_metadata import parse_showinfo_metadata

    schedule = ExplicitTimestampPolicy((Decimal("1.1"), Decimal("1.7"))).build_schedule(
        TimeRange(Decimal(1), Decimal(2))
    )
    stderr = (
        "config in time_base: 1/1000, frame_rate: 24/1\n"
        "showinfo n: 0 pts: 1600 pts_time:1.6 s: 640x360\n"
        "showinfo n: 1 pts: 2200 pts_time:2.2 s: 640x360\n"
    )

    frames = parse_showinfo_metadata(stderr, schedule, Decimal("0.5"))

    assert [frame.requested_timestamp for frame in frames] == [Decimal("1.1"), Decimal("1.7")]
    assert [frame.timestamp for frame in frames] == [Decimal("1.1"), Decimal("1.7")]
    assert [frame.pts for frame in frames] == [1600, 2200]
    assert all(frame.time_base == Fraction(1, 1000) for frame in frames)


@pytest.mark.parametrize(
    ("pts_values", "message"),
    (
        ((1599, 2200), "before its requested timestamp"),
        ((1600, 2500), "outside the requested time range"),
        ((2000, 1900), "not strictly increasing"),
    ),
)
def test_d3d11va_metadata_rejects_invalid_timestamp_sequence(pts_values, message):
    from aeyes.video.d3d11va_metadata import parse_showinfo_metadata

    targets = (
        (Decimal("1.1"), Decimal("1.2"))
        if message == "not strictly increasing"
        else (Decimal("1.1"), Decimal("1.7"))
    )
    schedule = ExplicitTimestampPolicy(targets).build_schedule(TimeRange(Decimal(1), Decimal(2)))
    stderr = (
        "config in time_base: 1/1000, frame_rate: 24/1\n"
        f"showinfo n: 0 pts: {pts_values[0]} pts_time:1.6 s: 640x360\n"
        f"showinfo n: 1 pts: {pts_values[1]} pts_time:2.2 s: 640x360\n"
    )

    with pytest.raises(RuntimeError, match=message):
        parse_showinfo_metadata(stderr, schedule, Decimal("0.5"))


def test_software_sampler_rejects_schedule_past_end_of_media(sample_video):
    from aeyes.video.sampler import MediaSamplingError

    schedule = UniformFpsPolicy(2).build_schedule(TimeRange(Decimal(4), Decimal(6)))

    with pytest.raises(
        MediaSamplingError,
        match="incomplete sampling schedule: selected 2 of 4",
    ):
        list(iter_scheduled_frames(sample_video, schedule, decoder="software"))
