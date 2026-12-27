import json
import shutil
import subprocess
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from fractions import Fraction
from pathlib import Path
from typing import Any


class FFprobeError(RuntimeError):
    """Raised when FFprobe cannot inspect a media file."""


def _decimal(value: Any) -> Decimal | None:
    if value in (None, "", "N/A"):
        return None
    try:
        result = Decimal(str(value))
        return result if result.is_finite() else None
    except InvalidOperation:
        return None


def _fraction(value: Any) -> Fraction | None:
    if not value or value in ("N/A", "0/0"):
        return None
    try:
        result = Fraction(str(value))
        return result if result.denominator != 0 else None
    except (ValueError, ZeroDivisionError):
        return None


def _integer(value: Any) -> int | None:
    if value in (None, "", "N/A"):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


@dataclass(frozen=True)
class VideoStreamInfo:
    index: int
    codec: str | None
    width: int | None
    height: int | None
    frame_rate: Fraction | None
    nominal_frame_rate: Fraction | None
    pixel_format: str | None
    color_transfer: str | None
    color_primaries: str | None
    color_space: str | None
    bits_per_raw_sample: int | None
    time_base: Fraction | None = None
    duration_ts: int | None = None
    start_pts: int | None = None
    index_reported: bool = True
    container_stream_id: str | None = None

    @property
    def is_hdr(self) -> bool:
        return self.color_transfer in {
            "smpte2084",
            "arib-std-b67",
        }


@dataclass(frozen=True)
class AudioStreamInfo:
    index: int
    codec: str | None
    channels: int | None
    sample_rate: int | None
    language: str | None
    default: bool = False


@dataclass(frozen=True)
class MediaInfo:
    path: Path
    duration: Decimal | None
    format_name: str | None
    size_bytes: int | None
    bit_rate: int | None
    video_streams: tuple[VideoStreamInfo, ...]
    audio_streams: tuple[AudioStreamInfo, ...]
    start_time: Decimal | None = None

    @property
    def primary_video(self) -> VideoStreamInfo | None:
        return self.video_streams[0] if self.video_streams else None

    @property
    def has_hdr_video(self) -> bool:
        return any(stream.is_hdr for stream in self.video_streams)


def parse_probe_data(path: Path, data: dict[str, Any]) -> MediaInfo:
    """Convert FFprobe JSON into structured media information."""
    format_data = data.get("format", {})
    streams = data.get("streams", [])

    video_streams = []
    audio_streams = []
    stream_durations = []

    for stream in streams:
        stream_duration = _decimal(stream.get("duration"))
        if stream_duration is not None:
            stream_durations.append(stream_duration)

        codec_type = stream.get("codec_type")

        if codec_type == "video":
            bits = stream.get("bits_per_raw_sample")
            try:
                bits = int(bits) if bits not in (None, "", "N/A") else None
            except (ValueError, TypeError):
                bits = None

            video_streams.append(
                VideoStreamInfo(
                    index=int(stream.get("index", 0)),
                    index_reported=type(stream.get("index")) is int,
                    container_stream_id=stream.get("id"),
                    codec=stream.get("codec_name"),
                    width=stream.get("width"),
                    height=stream.get("height"),
                    frame_rate=_fraction(stream.get("avg_frame_rate")),
                    nominal_frame_rate=_fraction(stream.get("r_frame_rate")),
                    pixel_format=stream.get("pix_fmt"),
                    color_transfer=stream.get("color_transfer"),
                    color_primaries=stream.get("color_primaries"),
                    color_space=stream.get("color_space"),
                    bits_per_raw_sample=bits,
                    time_base=_fraction(stream.get("time_base")),
                    duration_ts=_integer(stream.get("duration_ts")),
                    start_pts=_integer(stream.get("start_pts")),
                )
            )

        elif codec_type == "audio":
            tags = stream.get("tags", {})
            channels = stream.get("channels")
            sample_rate = stream.get("sample_rate")

            audio_streams.append(
                AudioStreamInfo(
                    index=int(stream.get("index", 0)),
                    codec=stream.get("codec_name"),
                    channels=int(channels) if channels is not None else None,
                    sample_rate=int(sample_rate) if sample_rate else None,
                    language=tags.get("language"),
                    default=stream.get("disposition", {}).get("default") == 1,
                )
            )

    duration = _decimal(format_data.get("duration"))
    if duration is None and stream_durations:
        duration = max(stream_durations)

    size = format_data.get("size")
    bit_rate = format_data.get("bit_rate")

    return MediaInfo(
        path=path,
        duration=duration,
        format_name=format_data.get("format_name"),
        size_bytes=int(size) if size not in (None, "", "N/A") else None,
        bit_rate=int(bit_rate) if bit_rate not in (None, "", "N/A") else None,
        video_streams=tuple(video_streams),
        audio_streams=tuple(audio_streams),
        start_time=_decimal(format_data.get("start_time")),
    )


def probe_media(
    path: str | Path,
    ffprobe_path: str | None = None,
) -> MediaInfo:
    """Inspect a media file using FFprobe."""
    media_path = Path(path).expanduser().resolve()

    if not media_path.is_file():
        raise FileNotFoundError(f"Media file not found: {media_path}")

    executable = ffprobe_path or shutil.which("ffprobe")
    if not executable:
        raise FFprobeError("FFprobe was not found. Check your FFmpeg installation and PATH.")

    command = [
        executable,
        "-v",
        "error",
        "-show_format",
        "-show_streams",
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
        raise FFprobeError(result.stderr.strip() or "FFprobe failed.")

    try:
        data = json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        raise FFprobeError("FFprobe returned invalid JSON.") from exc

    return parse_probe_data(media_path, data)

