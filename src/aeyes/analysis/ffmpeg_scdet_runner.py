from __future__ import annotations

import json
import os
import shutil
import subprocess
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from fractions import Fraction
from pathlib import Path

from aeyes.analysis.ffmpeg_scdet import (
    ScdetCluster,
    ScdetDetection,
    consolidate_scdet_detections,
    parse_scdet_metadata,
)
from aeyes.project.progress import run_cancellable


class ScdetRunnerError(RuntimeError):
    """Raised when FFmpeg scdet cannot be run or its source timing is invalid."""


@dataclass(frozen=True)
class ScdetStreamTiming:
    """Source timing required to translate FFmpeg PTS into movie-relative time."""

    stream_index: int
    time_base: Fraction
    frame_rate: Fraction | None
    timeline_origin: Decimal


@dataclass(frozen=True)
class ScdetRunResult:
    """Raw and consolidated scdet evidence from one bounded source interval."""

    media_path: Path
    requested_start: Decimal
    requested_duration: Decimal
    threshold: Decimal
    timing: ScdetStreamTiming
    detections: tuple[ScdetDetection, ...]
    clusters: tuple[ScdetCluster, ...]
    command: tuple[str, ...]
    ffmpeg_stderr: str


def _parse_fraction(value: object, *, field: str) -> Fraction:
    try:
        parsed = Fraction(str(value))
    except (ValueError, ZeroDivisionError):
        raise ScdetRunnerError(f"FFprobe returned an invalid {field}: {value!r}") from None
    if parsed <= 0:
        raise ScdetRunnerError(f"FFprobe returned a non-positive {field}: {value!r}")
    return parsed


def _parse_decimal(value: object, *, field: str) -> Decimal:
    try:
        parsed = Decimal(str(value))
    except (InvalidOperation, ValueError):
        raise ScdetRunnerError(f"FFprobe returned an invalid {field}: {value!r}") from None
    if not parsed.is_finite():
        raise ScdetRunnerError(f"FFprobe returned a non-finite {field}: {value!r}")
    return parsed


def _probe_scdet_timing(
    media_path: Path,
    *,
    ffprobe_path: str | None = None,
    stream_index: int | None = None,
) -> ScdetStreamTiming:
    executable = ffprobe_path or shutil.which("ffprobe")
    if not executable:
        raise ScdetRunnerError("FFprobe was not found. Check your FFmpeg installation and PATH.")

    command = [
        executable,
        "-v",
        "error",
        "-show_entries",
        "format=start_time:stream=index,codec_type,time_base,avg_frame_rate,r_frame_rate,start_time",
        "-of",
        "json",
        str(media_path),
    ]
    result = subprocess.run(
        command,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if result.returncode != 0:
        raise ScdetRunnerError(result.stderr.strip() or "FFprobe failed.")

    try:
        payload = json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        raise ScdetRunnerError("FFprobe returned invalid JSON.") from exc

    streams = [item for item in payload.get("streams", []) if item.get("codec_type") == "video"]
    if stream_index is None:
        if not streams:
            raise ScdetRunnerError("The source contains no video stream.")
        selected = streams[0]
    else:
        selected = next(
            (item for item in streams if item.get("index") == stream_index),
            None,
        )
        if selected is None:
            raise ScdetRunnerError(f"Video stream index {stream_index} was not found.")

    index = selected.get("index")
    if isinstance(index, bool) or not isinstance(index, int):
        raise ScdetRunnerError("FFprobe returned an invalid video stream index.")

    time_base = _parse_fraction(selected.get("time_base"), field="stream time base")
    frame_rate_value = selected.get("avg_frame_rate") or selected.get("r_frame_rate")
    frame_rate: Fraction | None = None
    if frame_rate_value not in (None, "", "N/A", "0/0"):
        try:
            candidate = Fraction(str(frame_rate_value))
            if candidate > 0:
                frame_rate = candidate
        except (ValueError, ZeroDivisionError):
            frame_rate = None

    format_start = payload.get("format", {}).get("start_time")
    stream_start = selected.get("start_time")
    origin_value = format_start if format_start not in (None, "", "N/A") else stream_start
    origin = (
        _parse_decimal(origin_value, field="timeline start time")
        if origin_value not in (None, "", "N/A")
        else Decimal(0)
    )
    return ScdetStreamTiming(
        stream_index=index,
        time_base=time_base,
        frame_rate=frame_rate,
        timeline_origin=origin,
    )


def _format_decimal(value: Decimal) -> str:
    return format(value, "f")


def run_scdet(
    media_path: str | Path,
    *,
    start: Decimal | float | str,
    duration: Decimal | float | str,
    threshold: Decimal | float | str,
    max_frame_gap: int = 2,
    stream_index: int | None = None,
    ffmpeg_path: str | None = None,
    ffprobe_path: str | None = None,
    timeout: float | None = None,
) -> ScdetRunResult:
    """Run FFmpeg scdet over a fast-seeked interval and consolidate duplicate hits.

    Input-side -ss/-t keep the operation bounded. -copyts preserves source PTS;
    timestamps returned to callers are reconstructed from integer PTS and the
    probed stream time base, adjusted to the movie timeline origin. FFmpeg's
    frame ordinal is local to this invocation, but preserves decoded source
    frame order and is therefore suitable for within-run duplicate grouping.
    """
    path = Path(media_path).expanduser().resolve()
    if not path.is_file():
        raise FileNotFoundError(f"Media file not found: {path}")

    try:
        start_value = Decimal(str(start))
        duration_value = Decimal(str(duration))
        threshold_value = Decimal(str(threshold))
    except (InvalidOperation, ValueError):
        raise ValueError("Start, duration, and threshold must be valid decimal numbers.") from None
    if not start_value.is_finite() or start_value < 0:
        raise ValueError("Start must be finite and non-negative.")
    if not duration_value.is_finite() or duration_value <= 0:
        raise ValueError("Duration must be finite and positive.")
    if not threshold_value.is_finite() or threshold_value < 0:
        raise ValueError("Threshold must be finite and non-negative.")

    timing = _probe_scdet_timing(
        path,
        ffprobe_path=ffprobe_path,
        stream_index=stream_index,
    )
    executable = ffmpeg_path or shutil.which("ffmpeg")
    if not executable:
        raise ScdetRunnerError("FFmpeg was not found. Check your FFmpeg installation and PATH.")

    filtergraph = (
        f"scdet=threshold={_format_decimal(threshold_value)}:sc_pass=0,metadata=mode=print"
    )
    command = (
        executable,
        "-hide_banner",
        "-loglevel",
        "info",
        "-copyts",
        "-ss",
        _format_decimal(start_value),
        "-t",
        _format_decimal(duration_value),
        "-i",
        str(path),
        "-map",
        f"0:{timing.stream_index}",
        "-an",
        "-sn",
        "-dn",
        "-vf",
        filtergraph,
        "-fps_mode",
        "passthrough",
        "-f",
        "null",
        os.devnull,
    )
    try:
        result = run_cancellable(
            list(command),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired as exc:
        raise ScdetRunnerError("FFmpeg scdet timed out.") from exc

    if result.returncode != 0:
        raise ScdetRunnerError(result.stderr.strip() or "FFmpeg scdet failed.")

    detections = parse_scdet_metadata(
        result.stderr,
        time_base=timing.time_base,
        timeline_origin=timing.timeline_origin,
    )
    clusters = consolidate_scdet_detections(
        detections,
        max_frame_gap=max_frame_gap,
    )
    return ScdetRunResult(
        media_path=path,
        requested_start=start_value,
        requested_duration=duration_value,
        threshold=threshold_value,
        timing=timing,
        detections=detections,
        clusters=clusters,
        command=command,
        ffmpeg_stderr=result.stderr,
    )
