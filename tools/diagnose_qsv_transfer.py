from __future__ import annotations

import argparse
import shutil
import subprocess
from pathlib import Path

import validate_range_seeking as validation
from aeyes.video.probe import probe_media


def _run(command: list[str], log_path: Path) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(
        command,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    log_path.write_text(result.stderr, encoding="utf-8")
    return result


def main() -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Compare ordinary QSV hwdownload against a D3D11 hwmap + "
            "hwdownload transfer path using the same HDR range and sampling rate."
        )
    )
    parser.add_argument("media", type=Path)
    parser.add_argument("--ffmpeg", default="ffmpeg")
    parser.add_argument("--ffprobe", default="ffprobe")
    parser.add_argument(
        "--range",
        dest="time_range",
        default="00:45:00-00:45:20",
        help="One movie-relative range, HH:MM:SS-HH:MM:SS.",
    )
    parser.add_argument("--rate", type=int, choices=(1, 2, 4), default=2)
    parser.add_argument("--async-depth", type=int, choices=(1, 4), default=4)
    parser.add_argument("--preroll-seconds", type=float, default=5.0)
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=Path("output/qsv-transfer-comparison"),
    )
    args = parser.parse_args()

    media = args.media.expanduser().resolve()
    if not media.is_file():
        parser.error(f"Media file does not exist: {media}")

    info = probe_media(media, ffprobe_path=args.ffprobe).primary_video
    if info is None or not info.is_hdr:
        parser.error("This diagnostic expects an HDR video stream.")

    ranges = validation._parse_ranges(args.time_range)
    if len(ranges) != 1:
        parser.error("--range must specify exactly one time range.")
    requested = ranges[0]

    pixel_format = (info.pixel_format or "").lower()
    download_format = (
        "p010le" if "10" in pixel_format or "12" in pixel_format else "nv12"
    )
    seek = max(0.0, float(requested.start) - args.preroll_seconds)
    duration = float(requested.end) - seek
    args.output_dir.mkdir(parents=True, exist_ok=True)

    cases = {
        "ordinary-hwdownload": f"hwdownload,format={download_format}",
        "d3d11-hwmap": (
            "hwmap=derive_device=d3d11va:mode=read:format=d3d11,"
            f"hwdownload,format={download_format}"
        ),
    }
    results: dict[str, tuple[int, Path, Path]] = {}

    print(f"Input: {media}", flush=True)
    print(f"Range: {requested.label}; sampling: {args.rate} FPS", flush=True)
    print(
        f"QSV async depth: {args.async_depth}; downloaded format: {download_format}",
        flush=True,
    )
    print("The only intended difference between cases is the transfer filter.", flush=True)

    for label, transfer_filter in cases.items():
        stem = f"{requested.label}-depth{args.async_depth}-{label}"
        output_dir = args.output_dir / stem
        if output_dir.exists():
            shutil.rmtree(output_dir)
        output_dir.mkdir(parents=True)
        pattern = str(output_dir / "frame-%03d.png")
        log_path = args.output_dir / f"{stem}.log"

        command = [
            args.ffmpeg, "-hide_banner", "-loglevel", "verbose", "-nostdin",
            "-init_hw_device", "d3d11va=igpu:,vendor_id=0x8086",
            "-init_hw_device", "qsv=qs@igpu",
            "-filter_hw_device", "qs",
            "-hwaccel", "qsv",
            "-hwaccel_output_format", "qsv",
            "-async_depth", str(args.async_depth),
            "-ss", str(seek), "-t", str(duration), "-copyts",
            "-i", str(media),
            "-map", f"0:{info.index}",
            "-an", "-sn", "-dn",
            "-vf", f"{transfer_filter},fps={args.rate},format=rgb24",
            "-fps_mode", "passthrough",
            "-c:v", "png", "-pix_fmt", "rgb24",
            "-start_number", "1", "-compression_level", "1",
            "-y", pattern,
        ]

        print(f"\nRunning {label}...", flush=True)
        result = _run(command, log_path)
        images = sorted(output_dir.glob("frame-*.png"))
        results[label] = (result.returncode, output_dir, log_path)
        if result.returncode:
            print(f"  FAILED (exit {result.returncode}); see {log_path}", flush=True)
            print(result.stderr[-5000:], flush=True)
        else:
            print(f"  Wrote {len(images)} PNG frames to {output_dir}", flush=True)
            print(f"  Log: {log_path}", flush=True)
            if not images:
                print("  WARNING: FFmpeg succeeded but produced no PNGs.", flush=True)

    ordinary = results["ordinary-hwdownload"]
    mapped = results["d3d11-hwmap"]
    if ordinary[0] == 0 and mapped[0] == 0:
        ordinary_count = len(list(ordinary[1].glob("frame-*.png")))
        mapped_count = len(list(mapped[1].glob("frame-*.png")))
        print("\nBoth transfer runs completed.")
        print(f"Frame counts: ordinary={ordinary_count}, D3D11 hwmap={mapped_count}")
        print(f"Compare the two folders side by side: {args.output_dir.resolve()}")
        print(
            "Look for whether the corruption begins at the same numbered frame "
            "and whether its shape/severity changes. Matching corruption would "
            "make the transfer method less likely to be the cause; a clean "
            "D3D11-mapped sequence would implicate the ordinary download path."
        )
        return 0

    print("\nAt least one transfer run failed. Preserve and share both logs.")
    print(f"Output directory: {args.output_dir.resolve()}")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
