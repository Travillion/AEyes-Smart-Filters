from __future__ import annotations

import os
import subprocess
import tempfile
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path

from aeyes.analysis.pass2_models import Pass2Error


@dataclass(frozen=True)
class SceneContextVideo:
    path: Path
    scene_start: Decimal
    scene_end: Decimal
    duration_seconds: Decimal
    trailing_padding_seconds: Decimal
    container: str = "matroska"
    video_mode: str = "stream_copy"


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
    """Write one stream-copied context clip for the complete Directed Scene.

    Input seeking is keyframe-aligned and stream copy preserves the source
    codecs, including HDR video. A trailing pad protects the scene's end from
    input-seek preroll when the preceding keyframe is earlier than the
    requested scene start. The clip is intentionally scene-scoped, never
    generated separately for individual CUT blocks.
    """
    try:
        start = Decimal(str(scene_start))
        end = Decimal(str(scene_end))
        padding = Decimal(str(trailing_padding_seconds))
    except (InvalidOperation, TypeError, ValueError):
        raise Pass2Error(
            "Directed Scene context video timestamps must be decimal values."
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
    if destination.suffix.lower() != ".mkv":
        raise Pass2Error("Scene context video output must use the .mkv container.")
    destination.parent.mkdir(parents=True, exist_ok=True)

    descriptor, temporary_name = tempfile.mkstemp(
        prefix=".scene-context-", suffix=".mkv", dir=destination.parent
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
        "0:a?",
        "-map_metadata",
        "0",
        "-c",
        "copy",
        "-avoid_negative_ts",
        "make_zero",
        str(temporary),
    ]
    try:
        completed = subprocess.run(
            command,
            capture_output=True,
            text=True,
            check=False,
            timeout=timeout_seconds,
        )
        if completed.returncode != 0:
            detail = (completed.stderr or "").strip()[-8000:]
            raise Pass2Error(
                "FFmpeg could not create the Directed Scene context video"
                + (f": {detail}" if detail else ".")
            )
        if not temporary.is_file() or temporary.stat().st_size == 0:
            raise Pass2Error("FFmpeg produced an empty Directed Scene context video.")
        os.replace(temporary, destination)
    except subprocess.TimeoutExpired as exc:
        raise Pass2Error(
            "FFmpeg timed out creating the Directed Scene context video "
            f"after {timeout_seconds:g}s."
        ) from exc
    except OSError as exc:
        raise Pass2Error(f"Unable to create Directed Scene context video: {exc}") from exc
    finally:
        temporary.unlink(missing_ok=True)

    return SceneContextVideo(
        path=destination,
        scene_start=start,
        scene_end=end,
        duration_seconds=duration,
        trailing_padding_seconds=padding,
    )



@dataclass(frozen=True)
class SceneContextPreview:
    """Browser-oriented H.264 preview derived from the preserved scene MKV."""

    path: Path
    container: str = "mp4"
    video_mode: str = "h264_aac_preview"


def write_scene_context_preview(
    source_path: str | Path,
    output_path: str | Path,
    *,
    ffmpeg: str = "ffmpeg",
    timeout_seconds: float = 900,
) -> SceneContextPreview:
    """Transcode the scene MKV to a broadly playable MP4 review proxy.

    The stream-copied MKV remains the archival-quality context artifact. This
    smaller compatibility copy is only for in-browser review playback.
    """
    source = Path(source_path).expanduser().resolve()
    if not source.is_file():
        raise Pass2Error(f"Scene context preview source is unavailable: {source}")
    destination = Path(output_path).expanduser().resolve()
    if destination.suffix.lower() != ".mp4":
        raise Pass2Error("Scene context preview output must use the .mp4 container.")
    destination.parent.mkdir(parents=True, exist_ok=True)

    descriptor, temporary_name = tempfile.mkstemp(
        prefix=".scene-context-preview-", suffix=".mp4", dir=destination.parent
    )
    os.close(descriptor)
    temporary = Path(temporary_name)
    temporary.unlink(missing_ok=True)
    command = [
        ffmpeg,
        "-hide_banner",
        "-loglevel",
        "error",
        "-y",
        "-i",
        str(source),
        "-map",
        "0:v:0",
        "-map",
        "0:a?",
        "-sn",
        "-dn",
        "-c:v",
        "libx264",
        "-preset",
        "veryfast",
        "-crf",
        "22",
        "-pix_fmt",
        "yuv420p",
        "-c:a",
        "aac",
        "-b:a",
        "160k",
        "-movflags",
        "+faststart",
        str(temporary),
    ]
    try:
        completed = subprocess.run(
            command,
            capture_output=True,
            text=True,
            check=False,
            timeout=timeout_seconds,
        )
        if completed.returncode != 0:
            detail = (completed.stderr or "").strip()[-8000:]
            raise Pass2Error(
                "FFmpeg could not create the browser-compatible scene preview"
                + (f": {detail}" if detail else ".")
            )
        if not temporary.is_file() or temporary.stat().st_size == 0:
            raise Pass2Error("FFmpeg produced an empty scene context preview.")
        os.replace(temporary, destination)
    except subprocess.TimeoutExpired as exc:
        raise Pass2Error(
            "FFmpeg timed out creating the scene context preview "
            f"after {timeout_seconds:g}s."
        ) from exc
    except OSError as exc:
        raise Pass2Error(f"Unable to create scene context preview: {exc}") from exc
    finally:
        temporary.unlink(missing_ok=True)

    return SceneContextPreview(path=destination)
