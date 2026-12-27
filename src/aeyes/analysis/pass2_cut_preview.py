from __future__ import annotations

import os
import subprocess
import tempfile
from collections.abc import Iterable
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
class CutPreview:
    path: Path
    preview_start: Decimal
    preview_end: Decimal
    duration_seconds: Decimal
    padding_seconds: Decimal
    cut_intervals: tuple[tuple[Decimal, Decimal], ...]
    keep_intervals: tuple[tuple[Decimal, Decimal], ...]
    has_audio: bool
    sha256: str | None = None


def _source_properties(source: Path) -> tuple[Decimal, bool, dict[str, str]]:
    try:
        with av.open(str(source), mode="r") as container:
            if not container.streams.video:
                raise Pass2Error("Cut preview source contains no video stream.")
            video = container.streams.video[0]
            frame = next(container.decode(video), None)
            if frame is None:
                raise Pass2Error("Cut preview source contains no decodable video frames.")
            if container.duration is not None:
                duration = Decimal(container.duration) / Decimal(av.time_base)
            elif video.duration is not None and video.time_base is not None:
                duration = (
                    Decimal(video.duration)
                    * Decimal(video.time_base.numerator)
                    / Decimal(video.time_base.denominator)
                )
            else:
                raise Pass2Error("Unable to determine the source movie duration.")
            color = {
                "color_range": str(frame.color_range),
                "colorspace": str(frame.colorspace),
                "color_primaries": str(frame.color_primaries),
                "color_trc": str(frame.color_trc),
            }
            return duration, bool(container.streams.audio), color
    except (av.error.FFmpegError, OSError, ValueError) as exc:
        raise Pass2Error(f"Unable to inspect cut preview source: {exc}") from exc


def _normalization_filter(color: dict[str, str]) -> str:
    is_hdr = color["color_trc"] in {"16", "18"}
    try:
        return build_normalization_filter(is_hdr, color) + ",format=yuv420p"
    except FFmpegNormalizationError as exc:
        raise Pass2Error(f"Unable to normalize cut preview color: {exc}") from exc


def _merge_intervals(
    intervals: Iterable[tuple[Decimal | str, Decimal | str]],
    movie_duration: Decimal,
) -> tuple[tuple[Decimal, Decimal], ...]:
    parsed: list[tuple[Decimal, Decimal]] = []
    for raw_start, raw_end in intervals:
        try:
            start, end = Decimal(str(raw_start)), Decimal(str(raw_end))
        except (InvalidOperation, TypeError, ValueError):
            raise Pass2Error("A finalized CUT interval contains an invalid timestamp.") from None
        if not start.is_finite() or not end.is_finite() or start < 0 or end <= start:
            raise Pass2Error("A finalized CUT interval is invalid.")
        start = min(start, movie_duration)
        end = min(end, movie_duration)
        if end > start:
            parsed.append((start, end))
    parsed.sort()
    merged: list[list[Decimal]] = []
    for start, end in parsed:
        if merged and start <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    return tuple((start, end) for start, end in merged)


def write_cut_preview(
    source_path: str | Path,
    cut_intervals: Iterable[tuple[Decimal | str, Decimal | str]],
    output_path: str | Path,
    *,
    padding_seconds: Decimal | str = Decimal(5),
    ffmpeg: str = "ffmpeg",
    timeout_seconds: float = 900,
    source_timeline_origin_seconds: Decimal = Decimal(0),
) -> CutPreview:
    """Create one edited MP4: KEEP footage between padded outer CUT boundaries."""
    try:
        padding = Decimal(str(padding_seconds))
    except (InvalidOperation, TypeError, ValueError):
        raise Pass2Error("Cut preview padding must be a decimal value.") from None
    if not padding.is_finite() or padding < 0:
        raise Pass2Error("Cut preview padding must be finite and non-negative.")

    source = Path(source_path).expanduser().resolve()
    if not source.is_file():
        raise Pass2Error(f"Cut preview source is unavailable: {source}")
    duration, has_audio, color = _source_properties(source)
    cuts = _merge_intervals(cut_intervals, duration)
    if not cuts:
        raise Pass2Error("Cut preview requires at least one finalized CUT interval.")

    preview_start = max(Decimal(0), cuts[0][0] - padding)
    preview_end = min(duration, cuts[-1][1] + padding)
    if preview_end <= preview_start:
        raise Pass2Error("Cut preview window is empty after clamping to the movie.")

    keep: list[tuple[Decimal, Decimal]] = []
    cursor = preview_start
    for cut_start, cut_end in cuts:
        start, end = max(cut_start, preview_start), min(cut_end, preview_end)
        if start > cursor:
            keep.append((cursor, start))
        cursor = max(cursor, end)
    if cursor < preview_end:
        keep.append((cursor, preview_end))
    if not keep:
        raise Pass2Error("The padded preview window contains no KEEP footage.")

    destination = Path(output_path).expanduser().resolve()
    if destination.suffix.lower() != ".mp4":
        raise Pass2Error("Cut preview output must use the .mp4 container.")
    destination.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=".cut-preview-", suffix=".mp4", dir=destination.parent
    )
    os.close(descriptor)
    temporary = Path(temporary_name)
    temporary.unlink(missing_ok=True)

    filters: list[str] = []
    concat_inputs: list[str] = []
    if len(keep) > 1:
        filters.append(
            f"[0:v:0]split={len(keep)}" + "".join(f"[vsrc{index}]" for index in range(len(keep)))
        )
        if has_audio:
            filters.append(
                f"[0:a:0]asplit={len(keep)}"
                + "".join(f"[asrc{index}]" for index in range(len(keep)))
            )
    for index, (start, end) in enumerate(keep):
        start += source_timeline_origin_seconds
        end += source_timeline_origin_seconds
        video_source = f"[vsrc{index}]" if len(keep) > 1 else "[0:v:0]"
        filters.append(
            f"{video_source}trim=start={format(start, 'f')}:end={format(end, 'f')},"
            f"setpts=PTS-STARTPTS[v{index}]"
        )
        if has_audio:
            audio_source = f"[asrc{index}]" if len(keep) > 1 else "[0:a:0]"
            filters.append(
                f"{audio_source}atrim=start={format(start, 'f')}:end={format(end, 'f')},"
                f"asetpts=PTS-STARTPTS[a{index}]"
            )
        concat_inputs.append(f"[v{index}]")
        if has_audio:
            concat_inputs.append(f"[a{index}]")
    concat = "".join(concat_inputs) + f"concat=n={len(keep)}:v=1:a={1 if has_audio else 0}"
    concat += "[joinedv]" + ("[joineda]" if has_audio else "")
    filters.append(concat)
    filters.append(f"[joinedv]{_normalization_filter(color)}[outv]")
    if has_audio:
        filters.append("[joineda]anull[outa]")

    command = [
        ffmpeg,
        "-hide_banner",
        "-loglevel",
        "error",
        "-y",
        "-ss",
        format(preview_start, "f"),
        "-t",
        format(preview_end - preview_start, "f"),
        "-copyts",
        "-i",
        str(source),
        "-filter_complex",
        ";".join(filters),
        "-map",
        "[outv]",
    ]
    if has_audio:
        command.extend(["-map", "[outa]", "-c:a", "aac", "-b:a", "160k", "-ac", "2"])
    command.extend(
        [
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
            "-map_metadata",
            "-1",
            "-sn",
            "-dn",
            "-movflags",
            "+faststart",
            str(temporary),
        ]
    )
    try:
        completed = subprocess.run(
            command, capture_output=True, text=True, check=False, timeout=timeout_seconds
        )
        if completed.returncode != 0:
            detail = (completed.stderr or "").strip()[-8000:]
            raise Pass2Error(
                "FFmpeg could not create the edited cut preview"
                + (f": {detail}" if detail else ".")
            )
        if not temporary.is_file() or temporary.stat().st_size == 0:
            raise Pass2Error("FFmpeg produced an empty edited cut preview.")
        os.replace(temporary, destination)
    except subprocess.TimeoutExpired as exc:
        raise Pass2Error(
            f"FFmpeg timed out creating the edited cut preview after {timeout_seconds:g}s."
        ) from exc
    except OSError as exc:
        raise Pass2Error(f"Unable to create edited cut preview: {exc}") from exc
    finally:
        temporary.unlink(missing_ok=True)

    return CutPreview(
        path=destination,
        preview_start=preview_start,
        preview_end=preview_end,
        duration_seconds=sum(
            (end - start for start, end in keep),
            Decimal(0),
        ),
        padding_seconds=padding,
        cut_intervals=cuts,
        keep_intervals=tuple(keep),
        has_audio=has_audio,
    )
