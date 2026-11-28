from __future__ import annotations

import argparse
import subprocess
import tempfile
from decimal import Decimal
from pathlib import Path

import av

import validate_range_seeking as validation
from aeyes.video.probe import probe_media
from aeyes.video.sampler import iter_sampled_frames
from aeyes.video.timestamps import TimeRange


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Compare software-decoded HDR frames before and after normalization."
    )
    parser.add_argument("media", type=Path)
    parser.add_argument("--ffmpeg", default="ffmpeg")
    parser.add_argument("--ffprobe", default="ffprobe")
    parser.add_argument("--ranges", default="00:45:00-00:45:20,01:10:00-01:10:20")
    parser.add_argument("--rate", type=int, choices=(2, 4, 6, 12), default=2)
    parser.add_argument("--preroll-seconds", type=Decimal, default=Decimal("5"))
    parser.add_argument(
        "--output-dir", type=Path, default=Path("output/software-stage-validation")
    )
    args = parser.parse_args()

    media = args.media.expanduser().resolve()
    if not media.is_file():
        parser.error(f"Media file does not exist: {media}")
    info = probe_media(media, ffprobe_path=args.ffprobe).primary_video
    if info is None or not info.is_hdr:
        parser.error("This diagnostic expects an HDR video stream.")

    origin = validation._timeline_origin(media)
    ranges = validation._parse_ranges(args.ranges)
    args.output_dir.mkdir(parents=True, exist_ok=True)
    failures = 0
    total = 0
    source_format = info.pixel_format or "yuv420p10le"

    print(f"Source pixel format: {info.pixel_format}; software decode output: {source_format}", flush=True)
    print(
        "Each sample starts a fresh FFmpeg process. Stage A preserves decoded source pixels; "
        "Stage B applies the normal HDR-to-SDR conversion.",
        flush=True,
    )

    for requested in ranges:
        print(f"Preparing PyAV timestamp reference for {requested.label}...", flush=True)
        expected = list(
            iter_sampled_frames(media, TimeRange(requested.start, requested.end), args.rate)
        )
        if not expected:
            print(f"FAIL {requested.label}: no PyAV reference samples", flush=True)
            failures += 1
            continue

        for sample_index in sorted({0, len(expected) // 2, len(expected) - 1}):
            reference = expected[sample_index]
            target = origin + reference.requested_timestamp
            seek_time = max(Decimal(0), reference.requested_timestamp - args.preroll_seconds)
            duration = reference.requested_timestamp - seek_time + Decimal("2")
            selector = f"select=gte(t\\,{target})*lt(t\\,{target + Decimal('0.5')})"
            stem = f"{requested.label}-sample{sample_index + 1:03d}"
            total += 1

            stages = (
                ("A-software-decoded", selector, source_format),
                (
                    "B-normalized",
                    validation._normalization_filter(
                        info, target, target + Decimal("0.5"), args.rate, False
                    ),
                    "rgb24",
                ),
            )
            for stage_name, video_filter, output_format in stages:
                command = [
                    args.ffmpeg, "-hide_banner", "-loglevel", "warning", "-nostdin",
                    "-ss", str(seek_time), "-t", str(duration), "-copyts", "-i", str(media),
                    "-map", f"0:{info.index}", "-an", "-sn", "-dn",
                    "-vf", video_filter, "-frames:v", "1", "-fps_mode", "passthrough",
                    "-c:v", "ffv1", "-level", "3", "-pix_fmt", output_format, "-f", "nut",
                ]
                with tempfile.TemporaryDirectory(prefix="aeyes-software-stage-") as temp:
                    nut_path = Path(temp) / "stage.nut"
                    result = subprocess.run(
                        command + [str(nut_path)], capture_output=True, text=True,
                        encoding="utf-8", errors="replace", check=False,
                    )
                    if result.returncode or not nut_path.is_file() or nut_path.stat().st_size == 0:
                        print(f"FAIL {stem} {stage_name}: FFmpeg exit {result.returncode}", flush=True)
                        print(result.stderr.strip(), flush=True)
                        failures += 1
                        continue
                    try:
                        with av.open(str(nut_path), mode="r", format="nut") as container:
                            frame = next(container.decode(video=0), None)
                            if frame is None:
                                raise RuntimeError("no output frame")
                            image = frame.to_ndarray(format="rgb24")
                    except Exception as exc:
                        print(f"FAIL {stem} {stage_name}: cannot read stage output: {exc}", flush=True)
                        failures += 1
                        continue

                    png_path = args.output_dir / f"{stem}-{stage_name}.png"
                    validation._write_png(png_path, image)
                    suspicious = validation._suspicious_green_frame(image)
                    status = "SUSPECT" if suspicious else "inspect"
                    print(
                        f"{status} {stem} {stage_name}: {image.shape[1]}x{image.shape[0]}, "
                        f"PNG={png_path}",
                        flush=True,
                    )

    print(
        f"\\nSoftware stage diagnostic completed: {total} sample positions, "
        f"{failures} extraction/read failures.",
        flush=True,
    )
    print(
        "Compare each A-software-decoded image with its matching B-normalized image. "
        "Stage A is converted to RGB only for PNG viewing; its stored NUT frame retains "
        "the source pixel format.",
        flush=True,
    )
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
