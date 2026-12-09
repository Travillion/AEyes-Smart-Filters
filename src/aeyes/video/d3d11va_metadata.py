"""Metadata-only scheduled frame selection using D3D11VA hardware surfaces.

The Pass 1 prepass places showinfo after the schedule's select filter and
before any hwdownload. It reports source-frame identity and geometry without
transferring or normalizing image pixels.
"""

from __future__ import annotations

import re
import shutil
import subprocess
from collections.abc import Iterator
from decimal import Decimal
from fractions import Fraction
from pathlib import Path

import av

from aeyes.video.sampling import SamplingSchedule

_SHOWINFO_TIME_BASE = re.compile(r"config in time_base:\s*(\d+)\s*/\s*(\d+)")
_SHOWINFO_FRAME = re.compile(
    r"showinfo.*?n:\s*\d+\s+pts:\s*(-?\d+).*?"
    r".*?\bs:\s*(\d+)x(\d+)"
)


def parse_showinfo_metadata(
    stderr: str,
    schedule: SamplingSchedule,
    timeline_origin: Decimal,
):
    """Convert FFmpeg showinfo records into source-frame metadata records."""
    from aeyes.video.sampler import SampledFrameMetadata, _fraction_to_decimal

    time_base_match = _SHOWINFO_TIME_BASE.search(stderr)
    if time_base_match is None:
        raise RuntimeError("FFmpeg showinfo output did not include a usable time base.")
    time_base = (int(time_base_match.group(1)), int(time_base_match.group(2)))
    if time_base[0] <= 0 or time_base[1] <= 0:
        raise RuntimeError("FFmpeg showinfo reported an invalid time base.")

    records = list(_SHOWINFO_FRAME.finditer(stderr))
    if len(records) > len(schedule.targets):
        raise RuntimeError(
            "D3D11VA metadata pass produced more frames than the sampling schedule: "
            f"selected {len(records)} for {len(schedule.targets)} requested frames "
            f"within [{schedule.time_range.start}, {schedule.time_range.end})."
        )
    if len(records) < len(schedule.targets):
        raise RuntimeError(
            "D3D11VA metadata pass produced an incomplete sampling schedule: "
            f"selected {len(records)} of {len(schedule.targets)} requested frames "
            f"within [{schedule.time_range.start}, {schedule.time_range.end})."
        )

    exact_time_base = Fraction(*time_base)
    result = []
    previous_timestamp: Decimal | None = None
    for index, match in enumerate(records):
        pts = int(match.group(1))
        width = int(match.group(2))
        height = int(match.group(3))
        absolute_timestamp = _fraction_to_decimal(Fraction(pts) * exact_time_base)
        timestamp = absolute_timestamp - timeline_origin
        requested_timestamp = _fraction_to_decimal(schedule.targets[index])
        if timestamp < requested_timestamp:
            raise RuntimeError(
                "D3D11VA metadata selected a frame before its requested timestamp: "
                f"frame {index} at {timestamp}s for target {requested_timestamp}s."
            )
        if timestamp >= schedule.time_range.end:
            raise RuntimeError(
                "D3D11VA metadata selected a frame outside the requested time range: "
                f"frame {index} at {timestamp}s, end {schedule.time_range.end}s."
            )
        if previous_timestamp is not None and timestamp <= previous_timestamp:
            raise RuntimeError(
                "D3D11VA metadata timestamps are not strictly increasing: "
                f"{previous_timestamp}s followed by {timestamp}s."
            )
        previous_timestamp = timestamp
        result.append(
            SampledFrameMetadata(
                index=index,
                requested_timestamp=requested_timestamp,
                timestamp=timestamp,
                pts=pts,
                time_base=exact_time_base,
                width=width,
                height=height,
            )
        )
    return tuple(result)


def iter_d3d11va_scheduled_frame_metadata(
    media_path: str | Path,
    schedule: SamplingSchedule,
    ffmpeg_path: str = "ffmpeg",
) -> Iterator:
    """Yield schedule-selected metadata without downloading pixel data."""
    from aeyes.video.probe import probe_media
    from aeyes.video.sampler import (
        MediaSamplingError,
        _d3d11va_decoder_options,
        _schedule_selection_expression,
        _timeline_origin,
    )

    source = Path(media_path).expanduser().resolve()
    if not source.is_file():
        raise FileNotFoundError(f"Media file not found: {source}")
    info = probe_media(source).primary_video
    if info is None:
        raise MediaSamplingError("The media file contains no video stream.")

    with av.open(str(source), mode="r") as reference:
        if not reference.streams.video:
            raise MediaSamplingError("The media file contains no video stream.")
        source_stream = reference.streams.video[0]
        if not source_stream.time_base:
            raise MediaSamplingError("The video stream has no usable time base.")
        origin = _timeline_origin(reference, source_stream)

    time_range = schedule.time_range
    selection = _schedule_selection_expression(schedule, origin)
    command = [
        ffmpeg_path,
        "-hide_banner",
        "-loglevel",
        "info",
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
        f"{selection},showinfo=checksum=0",
        "-fps_mode",
        "passthrough",
        "-f",
        "null",
        "-",
    ]
    executable = shutil.which(ffmpeg_path) if not Path(ffmpeg_path).is_file() else ffmpeg_path
    if not executable:
        raise MediaSamplingError("FFmpeg was not found. Install FFmpeg and ensure it is on PATH.")
    command[0] = str(executable)

    result = subprocess.run(
        command,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        check=False,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if result.returncode:
        raise MediaSamplingError(
            "FFmpeg D3D11VA metadata sampling failed "
            f"({result.returncode}): {result.stderr.strip()}"
        )
    try:
        yield from parse_showinfo_metadata(result.stderr, schedule, origin)
    except RuntimeError as exc:
        raise MediaSamplingError(str(exc)) from exc
