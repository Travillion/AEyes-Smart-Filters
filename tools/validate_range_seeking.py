from __future__ import annotations

import argparse
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from fractions import Fraction
from pathlib import Path

import av
import numpy as np

from aeyes.video.probe import probe_media
from aeyes.video.sampler import iter_sampled_frames
from aeyes.video.timestamps import TimeRange


@dataclass(frozen=True)
class RequestedRange:
    start: Decimal
    end: Decimal

    @property
    def label(self) -> str:
        return f"{_clock(self.start)}-{_clock(self.end)}"


def _clock(value: Decimal) -> str:
    total = int(value)
    hours, remainder = divmod(total, 3600)
    minutes, seconds = divmod(remainder, 60)
    return f"{hours:02d}-{minutes:02d}-{seconds:02d}"


def _parse_clock(value: str) -> Decimal:
    parts = value.strip().split(":")
    if len(parts) != 3:
        raise argparse.ArgumentTypeError(f"Expected HH:MM:SS, got {value!r}")
    try:
        hours, minutes, seconds = (Decimal(part) for part in parts)
    except InvalidOperation as exc:
        raise argparse.ArgumentTypeError(f"Invalid time: {value!r}") from exc
    if hours < 0 or not 0 <= minutes < 60 or not 0 <= seconds < 60:
        raise argparse.ArgumentTypeError(f"Invalid time: {value!r}")
    return hours * 3600 + minutes * 60 + seconds


def _parse_ranges(value: str) -> list[RequestedRange]:
    ranges = []
    for item in value.split(","):
        try:
            start_text, end_text = item.strip().split("-", maxsplit=1)
            start = _parse_clock(start_text)
            end = _parse_clock(end_text)
        except ValueError as exc:
            raise argparse.ArgumentTypeError(
                f"Invalid range {item!r}; use HH:MM:SS-HH:MM:SS"
            ) from exc
        if end <= start:
            raise argparse.ArgumentTypeError(f"Range end must follow start: {item!r}")
        ranges.append(RequestedRange(start, end))
    return ranges


def _fraction(value: Fraction) -> str:
    return f"{value.numerator}/{value.denominator}"


def _decimal_fraction(value: Fraction) -> Decimal:
    return Decimal(value.numerator) / Decimal(value.denominator)


def _timeline_origin(path: Path) -> Decimal:
    """Use the same movie-relative timeline origin as the PyAV sampler."""
    with av.open(str(path), mode="r") as container:
        if not container.streams.video:
            raise RuntimeError("No video stream found.")
        stream = container.streams.video[0]
        if container.start_time is not None:
            return Decimal(container.start_time) / Decimal(av.time_base)
        if stream.start_time is not None and stream.time_base:
            return Decimal(stream.start_time) * _decimal_fraction(Fraction(stream.time_base))
    return Decimal(0)


def _normalization_filter(info, absolute_start: Decimal, absolute_end: Decimal,
                          rate: int, decoder: str) -> str:
    """Select the first frame at/after each requested instant, then normalize it."""
    download = ""
    if decoder in {"qsv", "d3d11va"}:
        pixel_format = (info.pixel_format or "").lower()
        download_format = "p010le" if "10" in pixel_format or "12" in pixel_format else "nv12"
        download = f"hwdownload,format={download_format},"

    interval = Decimal(1) / Decimal(rate)
    # selected_n advances only when a frame is selected. This makes the next
    # threshold start + N/rate, rather than previous_frame_time + interval.
    select = (
        f"select=gte(t\\,{absolute_start}+selected_n*{interval})"
        f"*lt(t\\,{absolute_end})"
    )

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
    return f"{download}{select},{color},{metadata}"


def _write_png(path: Path, image: np.ndarray) -> None:
    with av.open(str(path), mode="w", format="image2") as output:
        stream = output.add_stream("png", rate=1)
        stream.width = int(image.shape[1])
        stream.height = int(image.shape[0])
        stream.pix_fmt = "rgb24"
        frame = av.VideoFrame.from_ndarray(image, format="rgb24")
        frame.pts = 0
        frame.time_base = Fraction(1, 1)
        for packet in stream.encode(frame):
            output.mux(packet)
        for packet in stream.encode():
            output.mux(packet)


def _side_data_names(frame: av.VideoFrame) -> list[str]:
    names = []
    for item in frame.side_data:
        value = getattr(item, "type", None)
        names.append(getattr(value, "name", str(value)))
    return names


def _suspicious_green_frame(image: np.ndarray) -> bool:
    # This is a diagnostic heuristic, not a universal image-validity rule.
    # It flags near-uniform, strongly green frames like the failed PNGs.
    sample = image[::64, ::64, :].astype(np.float32)
    channel_spread = sample.std(axis=(0, 1))
    means = sample.mean(axis=(0, 1))
    return float(channel_spread.max()) < 3.0 and means[1] > max(
        12.0, 2.5 * (means[0] + means[2])
    )


def _run_case(media: Path, ffmpeg: str, ffprobe: str, requested: RequestedRange,
              rate: int, decoder: str, output_dir: Path) -> bool:
    info = probe_media(media, ffprobe_path=ffprobe).primary_video
    if info is None:
        raise RuntimeError("No video stream found.")

    origin = _timeline_origin(media)
    absolute_start = origin + requested.start
    absolute_end = origin + requested.end

    command = [ffmpeg, "-hide_banner", "-loglevel", "warning", "-nostdin"]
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

    # Input-side -ss asks FFmpeg to seek to a preceding keyframe. Accurate
    # seeking remains enabled: FFmpeg decodes the preroll but discards frames
    # before the requested start. The timestamp-based select then applies the
    # same first-frame-at-or-after rule as the PyAV sampler.
    command += [
        "-ss", str(requested.start),
        "-t", str(requested.end - requested.start),
        "-copyts",
        "-i", str(media),
        "-map", f"0:{info.index}",
        "-an", "-sn", "-dn",
        "-vf", _normalization_filter(info, absolute_start, absolute_end, rate, decoder),
        "-fps_mode", "passthrough",
        "-enc_time_base:v", "demux",
        "-c:v", "ffv1", "-level", "3", "-pix_fmt", "rgb24",
        "-f", "nut",
    ]

    print(f"  Preparing PyAV timestamp reference for {requested.label}...", flush=True)
    expected = []
    for frame in iter_sampled_frames(media, TimeRange(requested.start, requested.end), rate):
        expected.append((frame.pts, frame.time_base, frame.timestamp, frame.requested_timestamp))

    if not expected:
        raise RuntimeError(f"PyAV sampler returned no frames for {requested.label}.")

    output_dir.mkdir(parents=True, exist_ok=True)
    decoder = "qsv" if qsv else "software"
    stem = f"{decoder}-{requested.label}-{rate}fps"
    png_indices = {0, len(expected) // 2, len(expected) - 1}
    actual = []
    suspicious = []
    metadata_found = []
    images = {}

    with tempfile.TemporaryDirectory(prefix="aeyes-range-seek-") as temp_dir:
        nut_path = Path(temp_dir) / "selected.nut"
        print(
            f"  {decoder.upper()} decoding only {requested.label} "
            f"({requested.end - requested.start} seconds; fast seek + bounded input duration)...",
            flush=True,
        )
        result = subprocess.run(
            command + [str(nut_path)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        if result.returncode:
            raise RuntimeError(
                f"FFmpeg {decoder} decode failed for {requested.label} ({result.returncode}):\n"
                f"{result.stderr.strip()}\n"
                f"Command: {subprocess.list2cmdline(command + [str(nut_path)])}"
            )
        if not nut_path.is_file() or nut_path.stat().st_size == 0:
            raise RuntimeError(f"FFmpeg produced no frames for {requested.label}.")

        with av.open(str(nut_path), mode="r", format="nut") as normalized:
            stream = normalized.streams.video[0]
            for index, frame in enumerate(normalized.decode(stream)):
                if frame.pts is None or frame.time_base is None:
                    raise RuntimeError(f"Output frame {index} has no PTS/time base.")
                actual.append((frame.pts, Fraction(frame.time_base)))
                names = _side_data_names(frame)
                if any("MASTERING_DISPLAY" in name or "CONTENT_LIGHT" in name for name in names):
                    metadata_found.extend(names)
                image = frame.to_ndarray(format="rgb24")
                if _suspicious_green_frame(image):
                    suspicious.append(index)
                if index in png_indices:
                    images[index] = image

    exact = len(actual) == len(expected) and all(
        Fraction(actual_pts) * actual_base == Fraction(expected_pts) * expected_base
        for (actual_pts, actual_base), (expected_pts, expected_base, _, _) in zip(actual, expected)
    )

    print(f"  {decoder.upper()} {requested.label} at {rate} FPS: "
          f"{'PASS' if exact else 'FAIL'} ({len(actual)} FFmpeg frames, {len(expected)} PyAV frames)")
    if not exact:
        for index, (actual_item, expected_item) in enumerate(zip(actual, expected)):
            if Fraction(actual_item[0]) * actual_item[1] != Fraction(expected_item[0]) * expected_item[1]:
                print(f"    First timestamp mismatch at sample {index}:")
                print(f"      PyAV: PTS={expected_item[0]} time_base={_fraction(expected_item[1])} "
                      f"movie_time={expected_item[2]}")
                print(f"      FFmpeg: PTS={actual_item[0]} time_base={_fraction(actual_item[1])}")
                break

    if suspicious:
        print(f"    WARNING: possible near-solid green corruption at selected frame(s): {suspicious}")
    else:
        print("    Green-frame heuristic: no suspicious selected frames")
    if metadata_found:
        print(f"    WARNING: HDR metadata still present: {sorted(set(metadata_found))}")
    else:
        print("    HDR mastering/content-light metadata: absent from normalized frames")

    for index, image in images.items():
        png_path = output_dir / f"{stem}-sample{index + 1:03d}.png"
        _write_png(png_path, image)
    print(f"    Inspection PNGs: {len(images)} written to {output_dir}")

    return exact and not suspicious and not metadata_found


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Exercise keyframe seeking, continuous decode, sampling, and HDR normalization."
    )
    parser.add_argument("media", type=Path)
    parser.add_argument(
        "--ranges",
        type=_parse_ranges,
        default=_parse_ranges("00:30:45-00:31:05,00:45:00-00:45:20,01:10:00-01:10:20"),
        help="Comma-separated movie-relative ranges, each HH:MM:SS-HH:MM:SS.",
    )
    parser.add_argument("--rates", default="2", help="Comma-separated rates (default: 2).")
    # This test intentionally targets the intended production path first.
    # Add a software-decoding comparison only if QSV testing exposes a failure.
    parser.add_argument("--decoder", choices=("qsv", "d3d11va"), default="qsv",\n                        help="Hardware decoder to test (default: qsv).")
    parser.add_argument("--ffmpeg", default="ffmpeg")
    parser.add_argument("--ffprobe", default="ffprobe")
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=Path("output/range-seek-validation"),
    )
    args = parser.parse_args()

    media = args.media.expanduser().resolve()
    if not media.is_file():
        parser.error(f"Media file does not exist: {media}")
    try:
        rates = [int(value.strip()) for value in args.rates.split(",")]
    except ValueError:
        parser.error("--rates must be comma-separated integers.")
    if not rates or any(rate not in (2, 4, 6, 12) for rate in rates):
        parser.error("--rates must contain supported rates: 2, 4, 6, 12.")

    info = probe_media(media, ffprobe_path=args.ffprobe)
    duration = info.duration
    for item in args.ranges:
        if duration is not None and item.end > duration:
            parser.error(f"Range {item.label} exceeds media duration ({duration} seconds).")

    decoders = [args.decoder]
    print(f"Input: {media}")
    print(f"Video: {info.primary_video.codec}, {info.primary_video.width}x{info.primary_video.height}")
    print(f"Transfer: {info.primary_video.color_transfer or 'unspecified'}; "
          f"HDR normalization: {'yes' if info.primary_video.is_hdr else 'no'}")
    print(f"Ranges: {', '.join(item.label for item in args.ranges)}")
    print(f"Rates: {', '.join(str(rate) for rate in rates)} FPS")
    print("Each range is half-open: [start, end).")
    print("A PASS requires exact source presentation instants, no suspicious green frames, "
          "and no retained HDR mastering/content-light metadata.")

    results = []
    for decoder in decoders:
        for item in args.ranges:
            for rate in rates:
                results.append(
                    _run_case(media, args.ffmpeg, args.ffprobe, item, rate,
                              decoder, args.output_dir)
                )

    passed = sum(results)
    print(f"\nResult: {passed}/{len(results)} test cases passed.")
    print(f"PNG inspection files: {args.output_dir.resolve()}")
    return 0 if all(results) else 2


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, RuntimeError, ValueError, av.error.FFmpegError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        raise SystemExit(1)
