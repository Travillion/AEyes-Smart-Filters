from __future__ import annotations

import argparse
import subprocess
import sys
from decimal import Decimal
from fractions import Fraction
from pathlib import Path

import av

from aeyes.video.probe import probe_media
from aeyes.video.sampler import iter_sampled_frames
from aeyes.video.timestamps import TimeRange


def _fraction(value: Fraction) -> str:
    return f"{value.numerator}/{value.denominator}"


def _timeline_origin(path: Path) -> Decimal:
    """Match the movie timeline origin used by the existing PyAV sampler."""
    with av.open(str(path), mode="r") as container:
        if not container.streams.video:
            raise RuntimeError("No video stream found.")
        stream = container.streams.video[0]
        if container.start_time is not None:
            return Decimal(container.start_time) / Decimal(av.time_base)
        if stream.start_time is not None and stream.time_base:
            base = Fraction(stream.time_base)
            return Decimal(stream.start_time) * Decimal(base.numerator) / Decimal(base.denominator)
    return Decimal(0)

def _filter_for(info, start: Decimal, end: Decimal, decoder: str) -> str:
    # Keep source PTS intact: trim/select do not synthesize a new frame clock.
    # The sampler's exact first-frame-at-or-after rule is applied in Python
    # after reading the timestamp-preserving NUT stream.
    # QSV decoder frames are hardware surfaces. Download them before CPU-only
    # zscale/tonemap filters; use the source bit depth's expected transfer format.
    download = ""
    if decoder in {"qsv", "d3d11va"}:
        pixel_format = (info.pixel_format or "").lower()
        download_format = "p010le" if "10" in pixel_format or "12" in pixel_format else "nv12"
        download = f"hwdownload,format={download_format},"
    trim = f"trim=start={start}:end={end}"
    if info.is_hdr:
        color = (
            "zscale=transfer=linear:npl=100,"
            "format=gbrpf32le,"
            "tonemap=tonemap=hable:desat=0,"
            "zscale=primaries=bt709:transfer=bt709:matrix=gbr:range=full,"
            "format=rgb24"
        )
    else:
        color = (
            "zscale=primaries=bt709:transfer=bt709:matrix=gbr:range=full,"
            "format=rgb24"
        )
    metadata = (
        "sidedata=mode=delete:type=MASTERING_DISPLAY_METADATA,"
        "sidedata=mode=delete:type=CONTENT_LIGHT_LEVEL"
    )
    return f"{download}{trim},{color},{metadata}"


def _decode_normalized(
    path: Path,
    ffmpeg: str,
    ffprobe: str,
    start: Decimal,
    end: Decimal,
    decoder: str,
):
    info = probe_media(path, ffprobe_path=ffprobe).primary_video
    if info is None:
        raise RuntimeError("No video stream found.")

    source_start = _timeline_origin(path)
    absolute_start = source_start + start
    absolute_end = source_start + end

    command = [ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin"]
    if decoder == "qsv":
        command += [
            "-init_hw_device", "d3d11va=igpu:,vendor_id=0x8086",
            "-init_hw_device", "qsv=qs@igpu",
            "-filter_hw_device", "qs",
            "-hwaccel", "qsv",
            "-hwaccel_output_format", "qsv",
        ]
    elif decoder == "d3d11va":
        command += [
            "-init_hw_device", "d3d11va=igpu:,vendor_id=0x8086",
            "-filter_hw_device", "igpu",
            "-hwaccel", "d3d11va",
            "-hwaccel_output_format", "d3d11",
        ]
    command += [
        "-copyts", "-i", str(path),
        "-map", f"0:{info.index}",
        "-an", "-sn", "-dn",
        "-vf", _filter_for(info, absolute_start, absolute_end, decoder),
        "-fps_mode", "passthrough",
        # Use the demuxer's source time base for the encoder. Otherwise FFmpeg
        # may choose a frame-rate-derived time base and round source PTS values
        # (for example, 501 ms to 500.5 ms at 24000/1001 fps).
        "-enc_time_base:v", "demux",
        # FFV1 is lossless and supports RGB; using a completed file avoids
        # PyAV/FFmpeg pipe lifetime and broken-pipe issues on Windows.
        "-c:v", "ffv1", "-level", "3", "-pix_fmt", "rgb24",
    ]

    import tempfile

    with tempfile.TemporaryDirectory(prefix="aeyes-normalizer-") as temp_dir:
        output_path = Path(temp_dir) / "normalized.nut"
        result = subprocess.run(
            command + ["-f", "nut", str(output_path)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        if result.returncode:
            raise RuntimeError(
                f"FFmpeg normalization failed ({result.returncode}):\
"
                f"{result.stderr.strip()}\
"
                f"Command: {subprocess.list2cmdline(command + ['-f', 'nut', str(output_path)])}"
            )
        if not output_path.is_file() or output_path.stat().st_size == 0:
            raise RuntimeError("FFmpeg completed without producing a NUT output file.")

        frames = []
        first_image = None
        try:
            with av.open(str(output_path), mode="r", format="nut") as output:
                stream = output.streams.video[0]
                for frame in output.decode(stream):
                    if frame.pts is None or frame.time_base is None:
                        raise RuntimeError("Normalized output lost its PTS or time base.")
                    frames.append(
                        (
                            Decimal(frame.pts) * Decimal(Fraction(frame.time_base).numerator)
                            / Decimal(Fraction(frame.time_base).denominator),
                            Fraction(frame.time_base),
                            frame.pts,
                            frame.width,
                            frame.height,
                            frame.format.name,
                        )
                    )
                    if first_image is None:
                        first_image = frame.to_ndarray(format="rgb24")
        except Exception as exc:
            raise RuntimeError(
                f"PyAV could not read completed NUT output ({output_path.stat().st_size} bytes): {exc}"
            ) from exc

    return info, frames, "", first_image

def main() -> int:
    parser = argparse.ArgumentParser(
        description="Validate FFmpeg SDR/HDR normalization and preservation of source frame timestamps."
    )
    parser.add_argument("media", type=Path, help="Path to a representative SDR or HDR video.")
    parser.add_argument("--start", type=Decimal, default=Decimal("0"), help="Movie-relative range start in seconds.")
    parser.add_argument("--duration", type=Decimal, default=Decimal("8"), help="Short test duration in seconds.")
    parser.add_argument("--rates", default="2,4,6,12", help="Comma-separated sample rates to compare.")
    parser.add_argument("--ffmpeg", default="ffmpeg")
    parser.add_argument("--ffprobe", default="ffprobe")
    decoder_group = parser.add_mutually_exclusive_group()
    decoder_group.add_argument("--qsv", action="store_true", help="Use Intel Quick Sync hardware decoding.")
    decoder_group.add_argument("--d3d11va", action="store_true", help="Use Intel D3D11VA hardware decoding.")
    args = parser.parse_args()

    media = args.media.expanduser().resolve()
    if not media.is_file():
        parser.error(f"Media file does not exist: {media}")
    if args.start < 0 or args.duration <= 0:
        parser.error("--start must be non-negative and --duration must be positive.")

    end = args.start + args.duration
    decoder = "qsv" if args.qsv else "d3d11va" if args.d3d11va else "software"
    info, normalized, _, first_image = _decode_normalized(
        media, args.ffmpeg, args.ffprobe, args.start, end, decoder
    )
    if not normalized:
        raise RuntimeError("FFmpeg produced no normalized frames.")

    print(f"Input: {media}")
    print(f"Detected transfer: {info.color_transfer or 'unspecified'}")
    print(f"HDR path: {'yes' if info.is_hdr else 'no'}")
    print(f"Decode: {decoder}")
    print(f"Normalized decoded frames: {len(normalized)}")
    first = normalized[0]
    print(
        f"Output: {first[3]}x{first[4]} {first[5]}, "
        f"uint8 RGB array shape {first_image.shape}, dtype {first_image.dtype}"
    )
    print(f"First output timestamp/time base: {first[0]} / {_fraction(first[1])}")
    print(f"Last output timestamp/time base: {normalized[-1][0]} / {_fraction(normalized[-1][1])}")

    # Compare the FFmpeg stream's available source timestamps to the existing
    # PyAV sampler. This deliberately checks selection separately from color
    # conversion so any discrepancy is easy to diagnose.
    rates = [int(value) for value in args.rates.split(",")]
    for rate in rates:
        expected = list(iter_sampled_frames(media, TimeRange(args.start, end), rate, decoder="software"))
        actual_times = [entry[0] - _timeline_origin(media) for entry in normalized]
        selected = []
        cursor = 0
        interval = Decimal(1) / Decimal(rate)
        requested = args.start
        while requested < end:
            while cursor < len(actual_times) and actual_times[cursor] < requested:
                cursor += 1
            if cursor >= len(actual_times) or actual_times[cursor] >= end:
                break
            selected.append((actual_times[cursor], normalized[cursor]))
            cursor += 1
            requested += interval

        expected_times = [frame.timestamp for frame in expected]
        selected_times = [item[0] for item in selected]
        # Compare exact presentation instants as rational numbers. The NUT
        # muxer may choose a different time base (for example 1/64000 instead
        # of the source 1/1000) while preserving every timestamp exactly.
        passed = len(selected) == len(expected) and all(
            Fraction(actual_frame[2]) * actual_frame[1]
            == Fraction(expected_frame.pts) * expected_frame.time_base
            for expected_frame, (_, actual_frame) in zip(expected, selected)
        )
        print(
            f"{rate} FPS selection: {'PASS' if passed else 'MISMATCH'} "
            f"(PyAV {len(expected)} frames, FFmpeg/NUT {len(selected)} frames)"
        )
        if not passed:
            for index, (pyav_frame, ffmpeg_item) in enumerate(zip(expected, selected)):
                ffmpeg_time, ffmpeg_frame = ffmpeg_item
                if (
                    Fraction(pyav_frame.pts) * pyav_frame.time_base
                    != Fraction(ffmpeg_frame[2]) * ffmpeg_frame[1]
                ):
                    print(f"  First difference at sample {index}, requested {pyav_frame.requested_timestamp}:")
                    print(
                        f"    PyAV:       timestamp={pyav_frame.timestamp}, "
                        f"PTS={pyav_frame.pts}, time_base={_fraction(pyav_frame.time_base)}"
                    )
                    print(
                        f"    FFmpeg/NUT: timestamp={ffmpeg_time}, "
                        f"PTS={ffmpeg_frame[2]}, time_base={_fraction(ffmpeg_frame[1])}"
                    )
                    print(
                        f"    Exact presentation-time match: "
                        f"{Fraction(pyav_frame.pts) * pyav_frame.time_base == Fraction(ffmpeg_frame[2]) * ffmpeg_frame[1]}"
                    )
                    break
            return 2
    print("Timestamp-selection comparison passed for all requested rates.")
    print("Visual quality and metadata stripping still require inspection of the output.")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, RuntimeError, ValueError, av.error.FFmpegError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        raise SystemExit(1)
