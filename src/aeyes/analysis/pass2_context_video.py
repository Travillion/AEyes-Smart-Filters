from __future__ import annotations

import os
import subprocess
import tempfile
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path

import av

from aeyes.analysis.pass2_models import Pass2Error
from aeyes.video.ffmpeg_normalization import (
    FFmpegNormalizationError,
    build_normalization_filter,
)


@dataclass(frozen=True)
class SceneContextVideo:
    path: Path
    scene_start: Decimal
    scene_end: Decimal
    duration_seconds: Decimal
    trailing_padding_seconds: Decimal
    container: str = "mp4"
    video_mode: str = "h264_aac_stereo_preview"


def _scene_video_filter(source_path: Path) -> str:
    """Use AEyes' established frame-extraction color normalization for preview video."""
    try:
        with av.open(str(source_path), mode="r") as container:
            if not container.streams.video:
                raise Pass2Error("Directed Scene context source contains no video stream.")
            stream = container.streams.video[0]
            frame = next(container.decode(stream), None)
            if frame is None:
                raise Pass2Error(
                    "Directed Scene context source contains no decodable video frames."
                )
            source_color = {
                "color_range": str(frame.color_range),
                "colorspace": str(frame.colorspace),
                "color_primaries": str(frame.color_primaries),
                "color_trc": str(frame.color_trc),
            }
    except (av.error.FFmpegError, OSError, ValueError) as exc:
        raise Pass2Error(f"Unable to inspect Directed Scene source color metadata: {exc}") from exc

    is_hdr = source_color["color_trc"] in {"16", "18"}
    try:
        return build_normalization_filter(is_hdr, source_color) + ",format=yuv420p"
    except FFmpegNormalizationError as exc:
        raise Pass2Error(f"Unable to normalize Directed Scene preview color: {exc}") from exc


def write_scene_context_video(
    source_path: str | Path,
    scene_start: Decimal | str,
    scene_end: Decimal | str,
    output_path: str | Path,
    *,
    ffmpeg: str = "ffmpeg",
    trailing_padding_seconds: Decimal = Decimal(30),
    timeout_seconds: float = 900,
) -> SceneContextVideo:
    """Encode one browser-playable MP4 for the complete Directed Scene.

    The preview is generated directly from the source movie. It contains only
    the primary video stream and primary audio stream (downmixed to AAC stereo);
    subtitles, alternate soundtracks, attachments, and data streams are omitted.
    Video color normalization reuses the same validated HDR-to-SDR/SDR-range
    filter chain used by frame extraction.
    """
    try:
        start = Decimal(str(scene_start))
        end = Decimal(str(scene_end))
        padding = Decimal(str(trailing_padding_seconds))
    except (InvalidOperation, TypeError, ValueError):
        raise Pass2Error(
            "Directed Scene context video timestamps and padding must be decimal values."
        ) from None
    if (
        not start.is_finite()
        or not end.is_finite()
        or not padding.is_finite()
        or start < 0
        or end <= start
        or padding < 0
    ):
        raise Pass2Error("Directed Scene context video interval or padding is invalid.")

    source = Path(source_path).expanduser().resolve()
    if not source.is_file():
        raise Pass2Error(f"Directed Scene context video source is unavailable: {source}")
    destination = Path(output_path).expanduser().resolve()
    if destination.suffix.lower() != ".mp4":
        raise Pass2Error("Scene context video output must use the .mp4 container.")
    destination.parent.mkdir(parents=True, exist_ok=True)
    video_filter = _scene_video_filter(source)

    descriptor, temporary_name = tempfile.mkstemp(
        prefix=".scene-context-", suffix=".mp4", dir=destination.parent
    )
    os.close(descriptor)
    temporary = Path(temporary_name)
    temporary.unlink(missing_ok=True)

    duration = end - start
    command = [
        ffmpeg,
        "-hide_banner",
        "-loglevel",
        "error",
        "-y",
        "-ss",
        format(start, "f"),
        "-i",
        str(source),
        "-t",
        format(duration + padding, "f"),
        "-map",
        "0:v:0",
        "-map",
        "0:a:0?",
        "-sn",
        "-dn",
        "-map_metadata",
        "-1",
        "-vf",
        video_filter,
        "-c:v",
        "libx264",
        "-preset",
        "veryfast",
        "-crf",
        "22",
        "-pix_fmt",
        "yuv420p",
        "-color_range",
        "tv",
        "-color_primaries",
        "bt709",
        "-color_trc",
        "bt709",
        "-colorspace",
        "bt709",
        "-c:a",
        "aac",
        "-b:a",
        "160k",
        "-ac",
        "2",
        "-movflags",
        "+faststart",
        str(temporary),
    ]
    try:
        completed = subprocess.run(
            command, capture_output=True, text=True, check=False, timeout=timeout_seconds
        )
        if completed.returncode != 0:
            detail = (completed.stderr or "").strip()[-8000:]
            raise Pass2Error(
                "FFmpeg could not create the Directed Scene context preview"
                + (f": {detail}" if detail else ".")
            )
        if not temporary.is_file() or temporary.stat().st_size == 0:
            raise Pass2Error("FFmpeg produced an empty Directed Scene context preview.")
        os.replace(temporary, destination)
    except subprocess.TimeoutExpired as exc:
        raise Pass2Error(
            "FFmpeg timed out creating the Directed Scene context preview "
            f"after {timeout_seconds:g}s."
        ) from exc
    except OSError as exc:
        raise Pass2Error(f"Unable to create Directed Scene context preview: {exc}") from exc
    finally:
        temporary.unlink(missing_ok=True)

    return SceneContextVideo(
        path=destination,
        scene_start=start,
        scene_end=end,
        duration_seconds=duration,
        trailing_padding_seconds=padding,
    )
