from __future__ import annotations

import shutil
import subprocess
import tempfile
from bisect import bisect_left
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from decimal import Decimal
from fractions import Fraction
from itertools import chain, pairwise
from pathlib import Path

import av
import numpy as np
from numpy.typing import NDArray

from aeyes.project.progress import check_cancelled, run_cancellable
from aeyes.video.ffmpeg_normalization import normalize_selected_frames
from aeyes.video.sampling import (
    SUPPORTED_SAMPLE_RATES,
    ExplicitTimestampPolicy,
    SamplingSchedule,
    UniformFpsPolicy,
)
from aeyes.video.timestamps import TimeRange

NORMALIZATION_BATCH_SIZE = 120


class MediaSamplingError(RuntimeError):
    """Raised when video frames cannot be sampled."""


@dataclass(frozen=True)
class SampledFrameMetadata:
    """Timing and geometry for a selected source frame, without pixel data."""

    index: int
    requested_timestamp: Decimal
    timestamp: Decimal
    pts: int
    time_base: Fraction
    width: int
    height: int

    @property
    def timestamp_error(self) -> Decimal:
        """Difference between actual and requested sampling time."""
        return self.timestamp - self.requested_timestamp


@dataclass(frozen=True)
class SampledFrame(SampledFrameMetadata):
    """A decoded video frame with normalized RGB pixels."""

    image: NDArray[np.uint8]


def _fraction_to_decimal(value: Fraction) -> Decimal:
    return Decimal(value.numerator) / Decimal(value.denominator)


def _sampling_target(start: Decimal, sample_index: int, sample_rate: int) -> Fraction:
    """Return an exact sample target without cumulative Decimal drift."""
    return Fraction(start) + Fraction(sample_index, sample_rate)


def _frame_timestamp(
    frame: av.VideoFrame,
    stream: av.video.stream.VideoStream,
    timeline_origin: Decimal,
) -> tuple[Decimal, Fraction] | None:
    """Return a frame's movie-relative PTS and its time base."""
    if frame.pts is None:
        return None

    frame_time_base = frame.time_base or stream.time_base
    if not frame_time_base:
        return None

    time_base = Fraction(frame_time_base)
    return movie_relative_timestamp(frame.pts, time_base, timeline_origin), time_base


def movie_relative_timestamp(pts: int, time_base: Fraction, origin: Decimal) -> Decimal:
    """Legacy scene timeline display time. Source identity remains integer PTS and time base."""
    return Decimal(pts) * _fraction_to_decimal(time_base) - origin


def _timeline_origin(
    container: av.container.InputContainer,
    stream: av.video.stream.VideoStream,
) -> Decimal:
    """Find the timestamp corresponding to the movie's timeline zero."""
    if container.start_time is not None:
        return Decimal(container.start_time) / Decimal(av.time_base)

    if stream.start_time is not None and stream.time_base:
        return Decimal(stream.start_time) * _fraction_to_decimal(Fraction(stream.time_base))

    return Decimal(0)


def _select_video_stream(container, stream_index):
    for stream in container.streams.video:
        if stream_index is None or stream.index == stream_index:
            return stream
    raise MediaSamplingError("The media file does not contain the selected video stream.")


def scheduled_source_timing(media_path: str | Path, stream_index: int | None = None):
    """Read the software sampler's stream, time base and movie origin without decoding."""
    with av.open(str(media_path), mode="r") as container:
        stream = _select_video_stream(container, stream_index)
        if not stream.time_base:
            raise MediaSamplingError("The video stream has no usable time base.")
        return stream.index, Fraction(stream.time_base), _timeline_origin(container, stream)


def _normalize_sample_batch(
    frames: list[av.VideoFrame],
    metadata: list[tuple[Decimal, Decimal, int, Fraction]],
    *,
    is_hdr: bool,
    first_index: int,
) -> Iterator[SampledFrame]:
    """Normalize a bounded selection batch and restore its original timing."""
    normalized_frames = normalize_selected_frames(frames, is_hdr=is_hdr)
    for offset, (frame, record) in enumerate(zip(normalized_frames, metadata)):
        requested, timestamp, pts, time_base = record
        image = frame.to_ndarray(format="rgb24")
        yield SampledFrame(
            index=first_index + offset,
            requested_timestamp=requested,
            timestamp=timestamp,
            pts=pts,
            time_base=time_base,
            width=frame.width,
            height=frame.height,
            image=image,
        )


def _verify_local_occurrences(decoded, qualified_pts, base):
    """Match a seeked software run to the census, including each selected frame's successor."""
    def exact_pts(frame):
        if type(frame.pts) is not int or frame.time_base != base or frame.is_corrupt:
            raise MediaSamplingError("Software decode produced an unqualified frame")
        return frame.pts

    first = next(decoded, None)
    if first is None:
        return
    ordinal = bisect_left(qualified_pts, exact_pts(first))
    # A one-frame lookahead detects extra, missing and repeated software occurrences
    # before the selected image is allowed to leave the decoder.
    pairs = pairwise(chain((first,), decoded, (None,)))
    for frame, following in pairs:
        if (ordinal >= len(qualified_pts) or exact_pts(frame) != qualified_pts[ordinal]
                or (following is None and ordinal + 1 != len(qualified_pts))
                or (following is not None and (
                    ordinal + 1 >= len(qualified_pts)
                    or exact_pts(following) != qualified_pts[ordinal + 1]
                ))):
            raise MediaSamplingError("Software decode differs from the qualified D3D11VA occurrence sequence")
        yield frame
        ordinal += 1


def _iter_pyav_selected_source_frames(
    media_path: str | Path,
    schedule: SamplingSchedule,
    stream_index: int | None = None,
    qualified_pts: Sequence[int] | None = None,
) -> Iterator[tuple[int, Decimal, Decimal, av.VideoFrame, Fraction]]:
    """Yield selected source frames and timing without normalizing their pixels."""
    time_range = schedule.time_range
    source = Path(media_path).expanduser().resolve()
    if not source.is_file():
        raise FileNotFoundError(f"Media file not found: {source}")

    with av.open(str(source), mode="r") as container:
        stream = _select_video_stream(container, stream_index)
        if not stream.time_base:
            raise MediaSamplingError("The video stream has no usable time base.")

        if qualified_pts is not None:
            stream.codec_context.options = {**stream.codec_context.options, "err_detect": "explode"}
        origin = _timeline_origin(container, stream)
        stream_time_base = _fraction_to_decimal(Fraction(stream.time_base))
        if time_range.start > 0:
            absolute_start = time_range.start + origin
            seek_offset = int(absolute_start / stream_time_base)
            if stream.start_time is not None:
                seek_offset = max(seek_offset, stream.start_time)
            container.seek(
                seek_offset,
                stream=stream,
                backward=True,
                any_frame=False,
            )

        decoded_frames = iter(container.decode(stream))
        if qualified_pts is not None:
            decoded_frames = _verify_local_occurrences(decoded_frames, qualified_pts, stream.time_base)
        target_index = 0
        while target_index < len(schedule.targets):
            target = schedule.targets[target_index]
            requested_time = _fraction_to_decimal(target)
            selected_frame = None
            selected_timestamp = None
            selected_time_base = None
            for frame in decoded_frames:
                check_cancelled()
                timing = _frame_timestamp(frame, stream, origin)
                if timing is None:
                    continue
                actual_timestamp, frame_time_base = timing
                if Fraction(actual_timestamp) < target:
                    continue
                if actual_timestamp >= time_range.end:
                    break
                selected_frame = frame
                selected_timestamp = actual_timestamp
                selected_time_base = frame_time_base
                break

            if selected_frame is None:
                break
            assert selected_timestamp is not None
            assert selected_time_base is not None

            yield (
                target_index,
                requested_time,
                selected_timestamp,
                selected_frame,
                selected_time_base,
            )
            target_index += 1

        if target_index != len(schedule.targets):
            raise MediaSamplingError(
                "Software decoding produced an incomplete sampling schedule: "
                f"selected {target_index} of {len(schedule.targets)} requested frames "
                f"within [{time_range.start}, {time_range.end})."
            )


def _iter_pyav_scheduled_frame_metadata(
    media_path: str | Path,
    schedule: SamplingSchedule,
) -> Iterator[SampledFrameMetadata]:
    """Select source frames and emit metadata without image conversion or normalization."""
    for index, requested, timestamp, frame, time_base in _iter_pyav_selected_source_frames(
        media_path, schedule
    ):
        if frame.pts is None:
            raise MediaSamplingError("Selected source frame has no presentation timestamp.")
        yield SampledFrameMetadata(
            index=index,
            requested_timestamp=requested,
            timestamp=timestamp,
            pts=frame.pts,
            time_base=time_base,
            width=frame.width,
            height=frame.height,
        )


def _iter_pyav_scheduled_frames(
    media_path: str | Path,
    schedule: SamplingSchedule,
    stream_index: int | None = None,
    qualified_pts: Sequence[int] | None = None,
) -> Iterator[SampledFrame]:
    """
    Decode the requested schedule in movie-timestamp order.

    PyAV owns source decoding and timestamp selection. Selected source-format
    frames are normalized in bounded batches by the standalone FFmpeg helper.
    """
    from aeyes.video.probe import probe_media

    media_info = probe_media(media_path)
    video_info = next((
        video for video in media_info.video_streams
        if stream_index is None or video.index == stream_index
    ), None)
    if video_info is None:
        raise MediaSamplingError("The media file contains no video stream.")
    batch_frames: list[av.VideoFrame] = []
    batch_metadata: list[tuple[Decimal, Decimal, int, Fraction]] = []
    sample_index = 0

    for index, requested, timestamp, frame, time_base in _iter_pyav_selected_source_frames(
        media_path, schedule, stream_index, qualified_pts
    ):
        if frame.pts is None:
            raise MediaSamplingError("Selected source frame has no presentation timestamp.")
        batch_frames.append(frame)
        batch_metadata.append((requested, timestamp, frame.pts, time_base))
        if len(batch_frames) >= NORMALIZATION_BATCH_SIZE:
            yield from _normalize_sample_batch(
                batch_frames,
                batch_metadata,
                is_hdr=video_info.is_hdr,
                first_index=sample_index,
            )
            sample_index += len(batch_frames)
            batch_frames.clear()
            batch_metadata.clear()

    if batch_frames:
        yield from _normalize_sample_batch(
            batch_frames,
            batch_metadata,
            is_hdr=video_info.is_hdr,
            first_index=sample_index,
        )


def iter_scheduled_frame_metadata(
    media_path: str | Path,
    schedule: SamplingSchedule,
    decoder: str = "software",
) -> Iterator[SampledFrameMetadata]:
    """Select scheduled source frames and return metadata without image pixels.

    The selected decoder performs a metadata-only pass: software decoding uses
    PyAV without normalization; D3D11VA uses showinfo before hwdownload. Both
    paths return the same source-frame identity contract consumed by the
    selective initial-image planner.
    """
    source = Path(media_path).expanduser().resolve()
    if not source.is_file():
        raise FileNotFoundError(f"Media file not found: {source}")
    if decoder == "software":
        yield from _iter_pyav_scheduled_frame_metadata(source, schedule)
        return
    if decoder == "d3d11va":
        from aeyes.video.d3d11va_metadata import iter_d3d11va_scheduled_frame_metadata

        yield from iter_d3d11va_scheduled_frame_metadata(source, schedule)
        return
    raise ValueError("Unsupported decoder. Choose 'd3d11va' or 'software'.")


def _iter_pyav_sampled_frames(
    media_path: str | Path,
    time_range: TimeRange,
    sample_rate: int,
) -> Iterator[SampledFrame]:
    """Compatibility wrapper for the existing uniform-FPS software sampler."""
    schedule = UniformFpsPolicy(sample_rate).build_schedule(time_range)
    yield from _iter_pyav_scheduled_frames(media_path, schedule)


REVIEW_DECODE_CLUSTER_MAX_GAP = Decimal(2)
D3D11VA_EXPLICIT_DECODE_TAIL_SECONDS = Decimal(1)


def _explicit_timestamp_schedule(
    timestamps: tuple[Decimal, ...],
    media_duration: Decimal,
) -> SamplingSchedule:
    """Build a short decode range covering all targets plus a small frame-search tail.

    The tail lets FFmpeg select the first source frame at or after the final
    requested timestamp. It deliberately does not extend to the movie's end:
    missing targets should fail within this bounded interval, not trigger a
    decode of the remainder of a feature-length source.
    """
    end = min(media_duration, timestamps[-1] + D3D11VA_EXPLICIT_DECODE_TAIL_SECONDS)
    if end <= timestamps[-1]:
        raise MediaSamplingError(
            "Requested timestamp leaves no decodable interval before the movie ends."
        )
    return ExplicitTimestampPolicy(timestamps).build_schedule(TimeRange(timestamps[0], end))


def _cluster_requested_timestamps(
    timestamps: tuple[Decimal, ...],
    *,
    max_gap: Decimal = REVIEW_DECODE_CLUSTER_MAX_GAP,
) -> tuple[tuple[Decimal, ...], ...]:
    """Group nearby evidence targets so large gaps can be skipped with a seek."""
    if max_gap <= 0:
        raise ValueError("Maximum timestamp cluster gap must be positive.")
    if not timestamps:
        return ()
    clusters: list[list[Decimal]] = [[timestamps[0]]]
    for timestamp in timestamps[1:]:
        if timestamp - clusters[-1][-1] > max_gap:
            clusters.append([timestamp])
        else:
            clusters[-1].append(timestamp)
    return tuple(tuple(cluster) for cluster in clusters)


def iter_frames_at_timestamps(
    media_path: str | Path,
    timestamps: tuple[Decimal, ...] | list[Decimal],
    decoder: str = "software",
) -> Iterator[SampledFrame]:
    """Decode frames at ordered timestamps through the shared sampler.

    Software decoding uses clustered PyAV seeks. D3D11VA uses the existing
    explicit-schedule FFmpeg path, so callers share frame selection,
    normalization, and timestamp contracts without maintaining another decoder.
    """
    if decoder not in {"software", "d3d11va"}:
        raise ValueError("Unsupported decoder. Choose 'd3d11va' or 'software'.")

    requested = tuple(timestamps)
    if not requested:
        return
    previous: Decimal | None = None
    for timestamp in requested:
        if not isinstance(timestamp, Decimal) or not timestamp.is_finite() or timestamp < 0:
            raise ValueError("Requested timestamps must be finite, non-negative Decimals.")
        if previous is not None and timestamp <= previous:
            raise ValueError("Requested timestamps must be strictly increasing.")
        previous = timestamp

    source = Path(media_path).expanduser().resolve()
    if not source.is_file():
        raise FileNotFoundError(f"Media file not found: {source}")

    if decoder == "d3d11va":
        from aeyes.video.probe import probe_media

        media_info = probe_media(source)
        if media_info.primary_video is None or media_info.duration is None:
            raise MediaSamplingError("Could not determine a video stream and movie duration.")
        if requested[-1] >= media_info.duration:
            raise MediaSamplingError("Requested timestamp falls at or beyond the movie duration.")
        schedule = _explicit_timestamp_schedule(requested, media_info.duration)
        yield from iter_scheduled_frames(source, schedule, decoder="d3d11va")
        return

    from aeyes.video.probe import probe_media

    media_info = probe_media(source)
    video_info = media_info.primary_video
    if video_info is None:
        raise MediaSamplingError("The media file contains no video stream.")
    is_hdr = video_info.is_hdr
    batch_frames: list[av.VideoFrame] = []
    batch_metadata: list[tuple[Decimal, Decimal, int, Fraction]] = []
    sample_index = 0

    with av.open(str(source), mode="r") as container:
        if not container.streams.video:
            raise MediaSamplingError("The media file contains no video stream.")
        stream = container.streams.video[0]
        if not stream.time_base:
            raise MediaSamplingError("The video stream has no usable time base.")

        origin = _timeline_origin(container, stream)
        stream_time_base = _fraction_to_decimal(Fraction(stream.time_base))
        clusters = _cluster_requested_timestamps(requested)
        for cluster in clusters:
            first_timestamp = cluster[0]
            if first_timestamp > 0:
                seek_offset = int((first_timestamp + origin) / stream_time_base)
                if stream.start_time is not None:
                    seek_offset = max(seek_offset, stream.start_time)
                container.seek(
                    seek_offset,
                    stream=stream,
                    backward=True,
                    any_frame=False,
                )

            decoded_frames = iter(container.decode(stream))
            for requested_timestamp in cluster:
                selected = None
                selected_timestamp = None
                selected_time_base = None
                for frame in decoded_frames:
                    timing = _frame_timestamp(frame, stream, origin)
                    if timing is None:
                        continue
                    actual_timestamp, frame_time_base = timing
                    if actual_timestamp < requested_timestamp:
                        continue
                    selected = frame
                    selected_timestamp = actual_timestamp
                    selected_time_base = frame_time_base
                    break

                if selected is None:
                    raise MediaSamplingError(
                        f"Video ended before a frame could be extracted at "
                        f"{requested_timestamp} seconds."
                    )

                batch_frames.append(selected)
                batch_metadata.append(
                    (
                        requested_timestamp,
                        selected_timestamp,
                        selected.pts,
                        selected_time_base,
                    )
                )
                if len(batch_frames) >= NORMALIZATION_BATCH_SIZE:
                    yield from _normalize_sample_batch(
                        batch_frames,
                        batch_metadata,
                        is_hdr=is_hdr,
                        first_index=sample_index,
                    )
                    sample_index += len(batch_frames)
                    batch_frames.clear()
                    batch_metadata.clear()

    if batch_frames:
        yield from _normalize_sample_batch(
            batch_frames,
            batch_metadata,
            is_hdr=is_hdr,
            first_index=sample_index,
        )


def _d3d11va_decoder_options(codec: str | None) -> list[str]:
    """Return decoder options needed for a codec on the Intel D3D11VA path."""
    if (codec or "").lower() == "vc1":
        # Intel's VC-1 decoder can exhaust its default D3D11VA surface pool
        # while seeking/decoding sampled ranges. Keep this workaround codec-
        # specific so other codecs retain FFmpeg's normal allocation.
        return ["-extra_hw_frames", "32"]
    return []


MAX_EXPLICIT_D3D11VA_TARGETS = 128


def _schedule_selection_expression(
    schedule: SamplingSchedule,
    timeline_origin: Decimal,
) -> str:
    """Build a bounded FFmpeg select expression for an ordered schedule."""
    targets = tuple(Fraction(target) + Fraction(timeline_origin) for target in schedule.targets)
    start = Fraction(schedule.time_range.start) + Fraction(timeline_origin)
    end = Fraction(schedule.time_range.end) + Fraction(timeline_origin)

    # Keep the existing compact arithmetic expression for a range-anchored
    # uniform grid. This preserves the proven production filter for 2/4/6/12 fps.
    if targets[0] == start:
        interval = targets[1] - targets[0] if len(targets) > 1 else end - start
        if all(target == start + index * interval for index, target in enumerate(targets)):
            interval_decimal = _fraction_to_decimal(interval)
            return (
                f"select=gte(t\\,{_fraction_to_decimal(start)}"
                f"+selected_n*{interval_decimal})"
                f"*lt(t\\,{_fraction_to_decimal(end)})"
            )

    if len(targets) > MAX_EXPLICIT_D3D11VA_TARGETS:
        raise ValueError(
            "D3D11VA explicit schedules are currently limited to "
            f"{MAX_EXPLICIT_D3D11VA_TARGETS} timestamps per filter. "
            "Large irregular schedules require bounded chunking."
        )

    # selected_n advances only when a frame is selected. Use a balanced
    # binary lookup rather than a linear chain of nested if() calls: FFmpeg's
    # expression parser has a practical recursion limit well below the
    # configured 128-target schedule limit.
    def build_lookup(first: int, stop: int) -> str:
        if stop - first == 1:
            return _fraction_to_decimal(targets[first])
        midpoint = (first + stop) // 2
        left = build_lookup(first, midpoint)
        right = build_lookup(midpoint, stop)
        return f"if(lt(selected_n\\,{midpoint})\\,{left}\\,{right})"

    target_expression = build_lookup(0, len(targets))
    return (
        f"select=lt(selected_n\\,{len(targets)})"
        f"*gte(t\\,{target_expression})"
        f"*lt(t\\,{_fraction_to_decimal(end)})"
    )


def _normalization_filter_for_schedule(
    pixel_format: str | None,
    is_hdr: bool,
    schedule: SamplingSchedule,
    timeline_origin: Decimal,
) -> str:
    """Build the D3D11VA download, schedule selection, and normalization chain."""
    source_format = (pixel_format or "").lower()
    download_format = "p010le" if "10" in source_format or "12" in source_format else "nv12"
    selection = _schedule_selection_expression(schedule, timeline_origin)
    if is_hdr:
        color = (
            "zscale=transfer=linear:npl=100,"
            "format=gbrpf32le,"
            "tonemap=tonemap=hable:desat=0,"
            "zscale=primaries=bt709:transfer=bt709:matrix=gbr:range=full,"
            "format=rgb24"
        )
    else:
        # Blu-ray SDR video is conventionally BT.709 with limited-range YUV.
        # Let FFmpeg honor explicit frame range metadata when available; for
        # untagged YUV, its pixel-format defaults provide the practical fallback.
        # Convert the result to full-range RGB for downstream image analysis.
        color = (
            "scale=in_color_matrix=bt709:out_color_matrix=bt709:"
            "in_range=auto:out_range=pc,"
            "format=rgb24"
        )
    metadata = (
        "sidedata=mode=delete:type=MASTERING_DISPLAY_METADATA,"
        "sidedata=mode=delete:type=CONTENT_LIGHT_LEVEL"
    )
    return f"{selection},hwdownload,format={download_format},{color},{metadata}"


def _normalization_filter(
    pixel_format: str | None,
    is_hdr: bool,
    start: Decimal,
    end: Decimal,
    sample_rate: int,
) -> str:
    """Compatibility helper for the established uniform-FPS filter."""
    schedule = UniformFpsPolicy(sample_rate).build_schedule(TimeRange(start, end))
    return _normalization_filter_for_schedule(pixel_format, is_hdr, schedule, Decimal(0))


def _iter_d3d11va_scheduled_frames(
    source: Path,
    schedule: SamplingSchedule,
    ffmpeg_path: str,
) -> Iterator[SampledFrame]:
    """Stream D3D11VA-decoded, normalized samples from FFmpeg through NUT."""
    from aeyes.video.probe import probe_media

    info = probe_media(source).primary_video
    if info is None:
        raise MediaSamplingError("The media file contains no video stream.")

    with av.open(str(source), mode="r") as reference:
        if not reference.streams.video:
            raise MediaSamplingError("The media file contains no video stream.")
        source_stream = reference.streams.video[0]
        if not source_stream.time_base:
            raise MediaSamplingError("The video stream has no usable time base.")
        source_time_base = Fraction(source_stream.time_base)
        origin = _timeline_origin(reference, source_stream)

    time_range = schedule.time_range
    command = [
        ffmpeg_path,
        "-hide_banner",
        "-loglevel",
        "error",
        "-nostdin",
        "-init_hw_device",
        "d3d11va=igpu:,vendor_id=0x8086",
        "-filter_hw_device",
        "igpu",
        "-hwaccel",
        "d3d11va",
        "-hwaccel_output_format",
        "d3d11",
        *_d3d11va_decoder_options(info.codec),
        "-ss",
        str(time_range.start),
        "-t",
        str(time_range.end - time_range.start),
        "-copyts",
        "-i",
        str(source),
        "-map",
        f"0:{info.index}",
        "-an",
        "-sn",
        "-dn",
        "-vf",
        _normalization_filter_for_schedule(info.pixel_format, info.is_hdr, schedule, origin),
        "-fps_mode",
        "passthrough",
        "-enc_time_base:v",
        "demux",
        "-c:v",
        "ffv1",
        "-level",
        "3",
        "-pix_fmt",
        "rgb24",
        "-frames:v",
        str(len(schedule.targets)),
        "-f",
        "nut",
    ]

    sample_index = 0
    ffmpeg = shutil.which(ffmpeg_path) if not Path(ffmpeg_path).is_file() else ffmpeg_path
    if not ffmpeg:
        raise MediaSamplingError("FFmpeg was not found. Install FFmpeg and ensure it is on PATH.")
    command[0] = str(ffmpeg)

    # PyAV's Windows file-object adapter attempts to seek, which ordinary
    # subprocess pipes do not support. Materialize only this range's selected
    # normalized frames, not the source movie, then decode the temporary NUT.
    with tempfile.TemporaryDirectory(prefix="aeyes-d3d11va-") as temp_dir:
        output_path = Path(temp_dir) / "normalized.nut"
        result = run_cancellable(
            command + ["-y", str(output_path)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            check=False,
        )
        if result.returncode:
            details = result.stderr.decode("utf-8", errors="replace").strip()
            raise MediaSamplingError(
                f"FFmpeg D3D11VA sampling failed ({result.returncode}): {details}"
            )
        if not output_path.is_file() or output_path.stat().st_size == 0:
            raise MediaSamplingError("FFmpeg completed without producing normalized frames.")

        with av.open(str(output_path), mode="r", format="nut") as normalized:
            if not normalized.streams.video:
                raise MediaSamplingError("FFmpeg produced no normalized video stream.")
            output_stream = normalized.streams.video[0]
            for frame in normalized.decode(output_stream):
                if frame.pts is None or frame.time_base is None:
                    raise MediaSamplingError("Normalized frame lost its presentation timestamp.")

                output_time_base = Fraction(frame.time_base)
                absolute_pts_time = Fraction(frame.pts) * output_time_base
                source_pts_value = absolute_pts_time / source_time_base
                if source_pts_value.denominator != 1:
                    raise MediaSamplingError(
                        "Normalized timestamp cannot be represented exactly in the source time base."
                    )
                source_pts = source_pts_value.numerator
                timestamp = (
                    Decimal(absolute_pts_time.numerator) / Decimal(absolute_pts_time.denominator)
                    - origin
                )

                if sample_index >= len(schedule.targets):
                    raise MediaSamplingError(
                        "D3D11VA produced more frames than the sampling schedule requested."
                    )
                target = schedule.targets[sample_index]
                requested_time = _fraction_to_decimal(target)
                if absolute_pts_time - Fraction(origin) < target:
                    continue
                if timestamp >= time_range.end:
                    break

                image = frame.to_ndarray(format="rgb24")
                yield SampledFrame(
                    index=sample_index,
                    requested_timestamp=requested_time,
                    timestamp=timestamp,
                    pts=source_pts,
                    time_base=source_time_base,
                    width=frame.width,
                    height=frame.height,
                    image=image,
                )
                sample_index += 1

    if sample_index != len(schedule.targets):
        raise MediaSamplingError(
            "D3D11VA decoding produced an incomplete sampling schedule: "
            f"selected {sample_index} of {len(schedule.targets)} requested frames "
            f"within [{time_range.start}, {time_range.end})."
        )


def iter_scheduled_frames(
    media_path: str | Path,
    schedule: SamplingSchedule,
    decoder: str = "d3d11va",
    *,
    stream_index: int | None = None,
    qualified_pts: Sequence[int] | None = None,
) -> Iterator[SampledFrame]:
    """Decode and normalize frames requested by a decoder-independent schedule."""
    if decoder not in {"d3d11va", "software"}:
        raise ValueError("Unsupported decoder. Choose 'd3d11va' or 'software'.")

    source = Path(media_path).expanduser().resolve()
    if not source.is_file():
        raise FileNotFoundError(f"Media file not found: {source}")

    if decoder == "software":
        yield from _iter_pyav_scheduled_frames(source, schedule, stream_index, qualified_pts)
        return

    if stream_index is not None:
        raise MediaSamplingError("Explicit scheduled stream selection requires software decoding.")
    if qualified_pts is not None:
        raise MediaSamplingError("Local occurrence comparison requires software decoding.")
    yield from _iter_d3d11va_scheduled_frames(source, schedule, "ffmpeg")


def iter_sampled_frames(
    media_path: str | Path,
    time_range: TimeRange,
    sample_rate: int = 2,
    decoder: str = "d3d11va",
) -> Iterator[SampledFrame]:
    """
    Compatibility API for uniform-FPS sampling.

    Both decoders receive the same explicit schedule internally; the public
    sample_rate argument and its supported values remain unchanged.
    """
    if decoder not in {"d3d11va", "software"}:
        raise ValueError("Unsupported decoder. Choose 'd3d11va' or 'software'.")
    if isinstance(sample_rate, bool) or sample_rate not in SUPPORTED_SAMPLE_RATES:
        raise ValueError(
            f"Unsupported sample rate: {sample_rate}. Choose one of {SUPPORTED_SAMPLE_RATES}."
        )
    schedule = UniformFpsPolicy(sample_rate).build_schedule(time_range)
    yield from iter_scheduled_frames(media_path, schedule, decoder)
