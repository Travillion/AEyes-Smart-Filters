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
        description="Locate QSV HDR corruption before or after color normalization."
    )
    parser.add_argument("media", type=Path)
    parser.add_argument("--ffmpeg", default="ffmpeg")
    parser.add_argument("--ffprobe", default="ffprobe")
    parser.add_argument("--ranges", default="00:45:00-00:45:20,01:10:00-01:10:20")
    parser.add_argument("--rate", type=int, choices=(2, 4, 6, 12), default=2)
    parser.add_argument("--preroll-seconds", type=Decimal, default=Decimal("5"))
    parser.add_argument("--output-dir", type=Path, default=Path("output/qsv-stage-validation"))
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

    pixel_format = (info.pixel_format or "").lower()
    download_format = "p010le" if "10" in pixel_format or "12" in pixel_format else "nv12"
    print(f"Source pixel format: {info.pixel_format}; download format: {download_format}", flush=True)
    print("Each sample starts a fresh QSV process. Stage A stops after hwdownload; Stage B runs full normalization.", flush=True)
    print("Comparing async_depth=4 (default) against async_depth=1.", flush=True)

    for requested in ranges:
        expected = list(iter_sampled_frames(
            media, TimeRange(requested.start, requested.end), args.rate
        ))
        if not expected:
            print(f"FAIL {requested.label}: no PyAV reference samples")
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
                ("A-downloaded", f"hwdownload,format={download_format},{selector}", download_format),
                ("B-normalized", validation._normalization_filter(
                    info, target, target + Decimal("0.5"), args.rate, True
                ), "rgb24"),
            )
            for async_depth in (4, 1):
                for stage_name, video_filter, output_format in stages:
                    depth_stem = f"{stem}-depth{async_depth}"
                    command = [
                        args.ffmpeg, "-hide_banner", "-loglevel", "warning", "-nostdin",
                        "-init_hw_device", "d3d11va=igpu:,vendor_id=0x8086",
                        "-init_hw_device", "qsv=qs@igpu", "-filter_hw_device", "qs",
                        "-hwaccel", "qsv", "-hwaccel_output_format", "qsv",
                        "-async_depth", str(async_depth),
                        "-ss", str(seek_time), "-t", str(duration), "-copyts", "-i", str(media),
                        "-map", f"0:{info.index}", "-an", "-sn", "-dn",
                        "-vf", video_filter, "-frames:v", "1", "-fps_mode", "passthrough",
                        "-c:v", "ffv1", "-level", "3", "-pix_fmt", output_format, "-f", "nut",
                    ]
                    with tempfile.TemporaryDirectory(prefix="aeyes-qsv-stage-") as temp:
                        nut_path = Path(temp) / "stage.nut"
                        result = subprocess.run(
                            command + [str(nut_path)], capture_output=True, text=True,
                            encoding="utf-8", errors="replace", check=False,
                        )
                        if result.returncode or not nut_path.is_file() or nut_path.stat().st_size == 0:
                            print(f"FAIL {depth_stem} {stage_name}: FFmpeg exit {result.returncode}")
                            print(result.stderr.strip())
                            failures += 1
                            continue
                        try:
                            with av.open(str(nut_path), mode="r", format="nut") as container:
                                frame = next(container.decode(video=0), None)
                                if frame is None:
                                    raise RuntimeError("no output frame")
                                image = frame.to_ndarray(format="rgb24")
                        except Exception as exc:
                            print(f"FAIL {depth_stem} {stage_name}: cannot read stage output: {exc}")
                            failures += 1
                            continue
    
                        png_path = args.output_dir / f"{depth_stem}-{stage_name}.png"
                        validation._write_png(png_path, image)
                        suspicious = validation._suspicious_green_frame(image)
                        status = "SUSPECT" if suspicious else "inspect"
                        print(
                            f"{status} {depth_stem} {stage_name}: {image.shape[1]}x{image.shape[0]}, "
                            f"PNG={png_path}", flush=True
                        )
    
    print(f"\nStage diagnostic completed: {total} sample positions, {failures} extraction/read failures.")
    print("Compare each A-downloaded image with its matching B-normalized image. A is converted to RGB only for PNG viewing; its stored NUT frame remains P010.")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
