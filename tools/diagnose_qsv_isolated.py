from __future__ import annotations

import argparse
import subprocess
import tempfile
from decimal import Decimal
from fractions import Fraction
from pathlib import Path

import av

import validate_range_seeking as validation
from aeyes.video.probe import probe_media
from aeyes.video.sampler import iter_sampled_frames
from aeyes.video.timestamps import TimeRange


DEFAULT_RANGES = (
    ("00:45:00", "00:45:20"),
    ("01:10:00", "01:10:20"),
)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Compare fresh-process QSV extraction with continuous range decoding."
    )
    parser.add_argument("media", type=Path)
    parser.add_argument(
        "--ranges",
        default=",".join(f"{start}-{end}" for start, end in DEFAULT_RANGES),
        help="Comma-separated HH:MM:SS-HH:MM:SS ranges.",
    )
    parser.add_argument("--ffmpeg", default="ffmpeg")
    parser.add_argument(
        "--preroll-seconds", type=Decimal, default=Decimal("5"),
        help="Decode this many seconds before each target (default: 5).",
    )
    parser.add_argument("--ffprobe", default="ffprobe")
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=Path("output/qsv-isolated-validation"),
    )
    args = parser.parse_args()

    media = args.media.expanduser().resolve()
    if not media.is_file():
        parser.error(f"Media file does not exist: {media}")

    info = probe_media(media, ffprobe_path=args.ffprobe).primary_video
    if info is None or not info.is_hdr:
        parser.error("This diagnostic currently expects an HDR video stream.")

    origin = validation._timeline_origin(media)
    ranges = validation._parse_ranges(args.ranges)
    args.output_dir.mkdir(parents=True, exist_ok=True)
    total = 0
    passed = 0

    for requested in ranges:
        expected = list(
            iter_sampled_frames(media, TimeRange(requested.start, requested.end), 2)
        )
        if not expected:
            raise RuntimeError(f"No reference samples for {requested.label}.")

        selected = (0, len(expected) // 2, len(expected) - 1)
        for sample_index in selected:
            reference = expected[sample_index]
            expected_tb = reference.time_base
            movie_time = reference.timestamp
            requested_time = reference.requested_timestamp
            absolute_target = origin + requested_time
            interval_end = absolute_target + Decimal("0.5")
            seek_time = max(Decimal(0), requested_time - args.preroll_seconds)
            input_duration = requested_time - seek_time + Decimal("2")

            # Each invocation starts a fresh QSV decoder and decodes forward
            # from before the target, rather than seeking directly to it.
            command = [
                args.ffmpeg, "-hide_banner", "-loglevel", "warning", "-nostdin",
                "-init_hw_device", "d3d11va=igpu:,vendor_id=0x8086",
                "-init_hw_device", "qsv=qs@igpu",
                "-filter_hw_device", "qs",
                "-hwaccel", "qsv", "-hwaccel_output_format", "qsv",
                "-ss", str(seek_time), "-t", str(input_duration),
                "-copyts", "-i", str(media),
                "-map", f"0:{info.index}", "-an", "-sn", "-dn",
                "-vf", validation._normalization_filter(
                    info, absolute_target, interval_end, 2, True
                ),
                "-frames:v", "1", "-fps_mode", "passthrough",
                "-enc_time_base:v", "demux",
                "-c:v", "ffv1", "-level", "3", "-pix_fmt", "rgb24",
                "-f", "nut",
            ]

            total += 1
            stem = (
                f"preroll{args.preroll_seconds}s-{requested.label}-sample{sample_index + 1:03d}"
            )
            with tempfile.TemporaryDirectory(prefix="aeyes-qsv-isolated-") as temp:
                nut_path = Path(temp) / "one-frame.nut"
                result = subprocess.run(
                    command + [str(nut_path)],
                    capture_output=True, text=True, encoding="utf-8",
                    errors="replace", check=False,
                )
                if result.returncode or not nut_path.is_file() or nut_path.stat().st_size == 0:
                    print(f"FAIL {stem}: FFmpeg returned {result.returncode}")
                    print(result.stderr.strip())
                    continue

                with av.open(str(nut_path), mode="r", format="nut") as output:
                    stream = output.streams.video[0]
                    frame = next(output.decode(stream), None)
                    if frame is None:
                        print(f"FAIL {stem}: no decoded output frame")
                        continue
                    image = frame.to_ndarray(format="rgb24")
                    if frame.pts is None or frame.time_base is None:
                        print(f"FAIL {stem}: output frame has no timestamp")
                        continue
                    actual_time = Fraction(frame.pts) * Fraction(frame.time_base)

                png_path = args.output_dir / f"{stem}.png"
                validation._write_png(png_path, image)
                suspicious = validation._suspicious_green_frame(image)
                # The NUT muxer may rescale time base. Compare presentation time
                # to the PyAV-selected reference, not raw PTS/time-base pairs.
                expected_time = Fraction(reference.pts) * expected_tb
                timestamp_ok = actual_time == expected_time
                visual_flag = "SUSPECT" if suspicious else "heuristic-clear"
                status = "PASS" if timestamp_ok and not suspicious else "CHECK"
                passed += status == "PASS"
                print(
                    f"{status} {stem}: timestamp={'match' if timestamp_ok else 'MISMATCH'}, "
                    f"image={visual_flag}, size={image.shape[1]}x{image.shape[0]}, "
                    f"movie_time={movie_time}, PNG={png_path}"
                )

    print(f"\nIsolated QSV results: {passed}/{total} passed the limited checks.")
    print("Every sample used a new FFmpeg process; inspect all PNGs visually.")
    return 0 if passed == total else 2


if __name__ == "__main__":
    raise SystemExit(main())
