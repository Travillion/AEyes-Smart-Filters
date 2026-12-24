from __future__ import annotations

import shutil
import subprocess
import tempfile
from fractions import Fraction
from pathlib import Path

import av

from aeyes.project.progress import check_cancelled, run_cancellable, timed_phase


class FFmpegNormalizationError(RuntimeError):
    """Raised when selected frames cannot be safely normalized by system FFmpeg."""


def _color_properties(frame: av.VideoFrame) -> dict[str, str]:
    return {
        "color_range": str(frame.color_range),
        "colorspace": str(frame.colorspace),
        "color_primaries": str(frame.color_primaries),
        "color_trc": str(frame.color_trc),
    }


def build_normalization_filter(is_hdr: bool, source_color: dict[str, str]) -> str:
    """Build the established SDR or HDR filter chain for decoded source frames."""
    if is_hdr:
        color_range = {"1": "limited", "2": "full"}.get(source_color["color_range"])
        colorspace = {"1": "709", "9": "2020_ncl"}.get(source_color["colorspace"])
        primaries = {"1": "709", "9": "2020"}.get(source_color["color_primaries"])
        transfer = {
            "1": "709",
            "14": "2020_10",
            "15": "2020_12",
            "16": "smpte2084",
            "18": "arib-std-b67",
        }.get(source_color["color_trc"])
        if not all((color_range, colorspace, primaries, transfer)):
            raise FFmpegNormalizationError(
                "Unsupported or unspecified HDR source color description: "
                f"range={source_color['color_range']}, "
                f"matrix={source_color['colorspace']}, "
                f"primaries={source_color['color_primaries']}, "
                f"transfer={source_color['color_trc']}."
            )

        setparams_primaries = {"709": "bt709", "2020": "bt2020"}[primaries]
        setparams_transfer = {
            "709": "bt709",
            "2020_10": "bt2020-10",
            "2020_12": "bt2020-12",
            "smpte2084": "smpte2084",
            "arib-std-b67": "arib-std-b67",
        }[transfer]
        setparams_colorspace = {"709": "bt709", "2020_ncl": "bt2020nc"}[colorspace]
        color = (
            f"setparams=range={color_range}:color_primaries={setparams_primaries}:"
            f"color_trc={setparams_transfer}:colorspace={setparams_colorspace},"
            "zscale=transfer=linear:npl=100,"
            "format=gbrpf32le,"
            "tonemap=tonemap=hable:desat=0,"
            "zscale=primaries=bt709:transfer=bt709:matrix=gbr:range=full,"
            "format=rgb24"
        )
    else:
        # SDR Blu-ray remuxes are treated as BT.709. Auto range honors explicit
        # frame metadata and uses FFmpeg's pixel-format defaults when untagged.
        color = (
            "scale=in_color_matrix=bt709:out_color_matrix=bt709:"
            "in_range=auto:out_range=pc,"
            "format=rgb24"
        )

    return (
        color
        + ",sidedata=mode=delete:type=MASTERING_DISPLAY_METADATA"
        + ",sidedata=mode=delete:type=CONTENT_LIGHT_LEVEL"
    )


def normalize_selected_frames(
    frames: list[av.VideoFrame],
    *,
    is_hdr: bool,
    ffmpeg_path: str | None = None,
) -> list[av.VideoFrame]:
    """Normalize a bounded batch of selected source frames through FFV1/NUT.

    Source frames are transported without color conversion, then system FFmpeg
    applies the established SDR/HDR chain and writes RGB24 NUT. Exact presentation
    times are checked before returning. The caller retains the source timestamp
    mapping and remains responsible for the SampledFrame contract.
    """
    if not frames:
        return []

    executable = ffmpeg_path or shutil.which("ffmpeg")
    if not executable:
        raise FFmpegNormalizationError(
            "FFmpeg was not found. Install FFmpeg and ensure it is on PATH."
        )

    first = frames[0]
    pixel_format = first.format.name
    source_time_base = Fraction(first.time_base) if first.time_base else None
    if source_time_base is None or source_time_base <= 0:
        raise FFmpegNormalizationError("Selected source frame has no usable time base.")

    supported_formats = {item.name for item in (av.codec.Codec("ffv1", "w").video_formats or [])}
    if pixel_format not in supported_formats:
        raise FFmpegNormalizationError(
            f"FFV1 does not advertise source pixel format {pixel_format!r}; "
            "refusing an implicit conversion."
        )

    source_color = _color_properties(first)
    for index, frame in enumerate(frames):
        if frame.pts is None or frame.time_base is None:
            raise FFmpegNormalizationError(f"Selected frame {index} has no PTS/time base.")
        if (
            frame.width != first.width
            or frame.height != first.height
            or frame.format.name != pixel_format
            or Fraction(frame.time_base) != source_time_base
        ):
            raise FFmpegNormalizationError(
                "A normalization batch must have consistent dimensions, pixel format, "
                "and source time base."
            )
        if _color_properties(frame) != source_color:
            raise FFmpegNormalizationError(
                "Selected frames have different source color descriptions; "
                "refusing to normalize them with one filter chain."
            )

    filter_description = build_normalization_filter(is_hdr, source_color)
    source_times = [Fraction(frame.pts) * Fraction(frame.time_base) for frame in frames]
    # PyAV's NUT muxer may rebase the first packet to PTS zero. The absolute
    # source timestamps are retained by the caller; this transport only needs
    # to preserve the exact spacing between selected frames.
    source_offsets = [timestamp - source_times[0] for timestamp in source_times]

    with tempfile.TemporaryDirectory(prefix="aeyes-ffmpeg-normalize-") as directory:
        source_nut = Path(directory) / "source.nut"
        normalized_nut = Path(directory) / "normalized.nut"

        try:
            with (timed_phase("Write lossless normalization input", image_count=len(frames)),
                  av.open(str(source_nut), mode="w", format="nut") as output):
                stream = output.add_stream("ffv1", rate=Fraction(1, 1))
                stream.width = first.width
                stream.height = first.height
                stream.pix_fmt = pixel_format
                stream.codec_context.time_base = source_time_base
                stream.time_base = source_time_base
                for frame in frames:
                    check_cancelled()
                    for packet in stream.encode(frame):
                        output.mux(packet)
                for packet in stream.encode(None):
                    output.mux(packet)
        except (av.error.FFmpegError, ValueError) as exc:
            raise FFmpegNormalizationError(
                f"Unable to write selected frames to source-format NUT: {exc}"
            ) from exc

        command = [
            str(executable),
            "-hide_banner",
            "-loglevel",
            "error",
            "-nostdin",
            "-y",
            "-i",
            str(source_nut),
            "-map",
            "0:v:0",
            "-an",
            "-sn",
            "-dn",
            "-vf",
            filter_description,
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
            "-f",
            "nut",
            str(normalized_nut),
        ]
        with timed_phase("Normalize selected frames with FFmpeg", image_count=len(frames)):
            result = run_cancellable(
                command,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                check=False,
            )
        if result.returncode:
            details = result.stderr.decode("utf-8", errors="replace").strip()
            raise FFmpegNormalizationError(
                f"FFmpeg normalization failed ({result.returncode}): {details}"
            )
        if not normalized_nut.is_file() or normalized_nut.stat().st_size == 0:
            raise FFmpegNormalizationError(
                "FFmpeg completed without producing normalized NUT frames."
            )

        try:
            with av.open(str(normalized_nut), mode="r", format="nut") as normalized:
                if not normalized.streams.video:
                    raise FFmpegNormalizationError("FFmpeg produced no normalized video stream.")
                output_frames = list(normalized.decode(normalized.streams.video[0]))
        except (av.error.FFmpegError, ValueError) as exc:
            raise FFmpegNormalizationError(f"Unable to read normalized NUT output: {exc}") from exc

        if len(output_frames) != len(frames):
            raise FFmpegNormalizationError(
                f"Normalized frame count changed: {len(frames)} -> {len(output_frames)}."
            )

        output_times: list[Fraction] = []
        for index, frame in enumerate(output_frames):
            if frame.pts is None or frame.time_base is None:
                raise FFmpegNormalizationError(
                    f"Normalized frame {index} lost its presentation timestamp."
                )
            output_times.append(Fraction(frame.pts) * Fraction(frame.time_base))

        output_offsets = [timestamp - output_times[0] for timestamp in output_times]
        if output_offsets != source_offsets:
            raise FFmpegNormalizationError(
                "Normalized frame presentation intervals changed: "
                f"{source_offsets} -> {output_offsets}."
            )

        for index, frame in enumerate(output_frames):
            if frame.width != first.width or frame.height != first.height:
                raise FFmpegNormalizationError(
                    f"Normalized frame {index} has unexpected dimensions "
                    f"{frame.width}x{frame.height}."
                )
            if frame.format.name not in {"rgb24", "bgr0"}:
                raise FFmpegNormalizationError(
                    f"Normalized frame {index} has unexpected output format "
                    f"{frame.format.name} ({frame.width}x{frame.height})."
                )

        # FFV1 may decode its RGB24 stream as bgr0. Convert that representation
        # explicitly to the public RGB24 contract before returning.
        return [frame.reformat(format="rgb24") for frame in output_frames]
