import shutil
import subprocess
from pathlib import Path

from aeyes.video.timestamps import format_ffmpeg_timestamp, parse_timestamp


class FFmpegError(RuntimeError):
    """Raised when FFmpeg cannot process a media file."""


def extract_frame(
    media_path: str | Path,
    timestamp: str | float,
    output_path: str | Path,
    ffmpeg_path: str | None = None,
) -> Path:
    """Extract one frame at a requested movie timestamp."""
    source = Path(media_path).expanduser().resolve()
    destination = Path(output_path).expanduser().resolve()

    if not source.is_file():
        raise FileNotFoundError(f"Media file not found: {source}")

    time_value = parse_timestamp(timestamp)

    executable = ffmpeg_path or shutil.which("ffmpeg")
    if not executable:
        raise FFmpegError("FFmpeg was not found. Check your FFmpeg installation and PATH.")

    if destination.suffix.lower() not in {".png", ".jpg", ".jpeg"}:
        raise ValueError("Frame output must use a PNG or JPEG extension.")

    destination.parent.mkdir(parents=True, exist_ok=True)

    command = [
        executable,
        "-hide_banner",
        "-loglevel",
        "error",
        "-i",
        str(source),
        "-map",
        "0:v:0",
        "-ss",
        format_ffmpeg_timestamp(time_value),
        "-frames:v",
        "1",
        "-an",
        "-sn",
        "-dn",
        "-y",
        str(destination),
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
        raise FFmpegError(result.stderr.strip() or "FFmpeg frame extraction failed.")

    if not destination.is_file() or destination.stat().st_size == 0:
        raise FFmpegError(
            f"FFmpeg completed without producing a frame at {format_ffmpeg_timestamp(time_value)}."
        )

    return destination
