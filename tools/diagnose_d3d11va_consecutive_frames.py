from __future__ import annotations

import argparse
import shutil
import subprocess
from pathlib import Path

import validate_range_seeking as validation
from aeyes.video.probe import probe_media


def main() -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Capture consecutive HDR frames using Intel D3D11VA hardware decoding. "
            "Compare the resulting PNGs with the QSV and software diagnostics."
        )
    )
    parser.add_argument("media", type=Path)
    parser.add_argument("--ffmpeg", default="ffmpeg")
    parser.add_argument("--ffprobe", default="ffprobe")
    parser.add_argument(
        "--range",
        dest="time_range",
        default="01:10:05-01:10:09",
        help="Movie-relative interval, HH:MM:SS-HH:MM:SS.",
    )
    parser.add_argument("--preroll-seconds", type=float, default=2.0)
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=Path("output/d3d11va-consecutive-frames"),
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

    stem = requested.label
    output_dir = args.output_dir / stem
    if output_dir.exists():
        shutil.rmtree(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    pattern = str(output_dir / "frame-%04d.png")
    log_path = args.output_dir / f"{stem}.log"

    # Use D3D11VA hardware decoding rather than the QSV decoder. The decoded
    # D3D11 surfaces are downloaded to the same 10-bit system-memory format
    # used by the QSV diagnostic, then written as RGB PNGs. No fps/select
    # filter or tone mapping is applied.
    filters = f"hwdownload,format={download_format},showinfo,format=rgb24"
    command = [
        args.ffmpeg,
        "-hide_banner",
        "-loglevel", "info",
        "-nostdin",
        "-init_hw_device", "d3d11va=igpu:,vendor_id=0x8086",
        "-filter_hw_device", "igpu",
        "-hwaccel", "d3d11va",
        "-hwaccel_output_format", "d3d11",
        "-ss", str(seek),
        "-t", str(duration),
        "-copyts",
        "-i", str(media),
        "-map", f"0:{info.index}",
        "-an", "-sn", "-dn",
        "-vf", filters,
        "-fps_mode", "passthrough",
        "-enc_time_base:v", "demux",
        "-c:v", "png",
        "-pix_fmt", "rgb24",
        "-start_number", "1",
        "-compression_level", "1",
        "-y", pattern,
    ]

    print(f"Input: {media}", flush=True)
    print(f"Video stream: {info.index}; {info.codec}; {info.width}x{info.height}; {info.pixel_format}", flush=True)
    print(f"Requested interval: {requested.label} (movie-relative)", flush=True)
    print(f"Hardware decoder: D3D11VA on Intel; downloaded format: {download_format}", flush=True)
    print("Frame-rate sampling: DISABLED; every decoded frame will be written.", flush=True)
    print("HDR tone mapping: DISABLED (same as the software/QSV decoder diagnostics).", flush=True)
    print(f"Output folder: {output_dir.resolve()}", flush=True)
    print(f"Log: {log_path.resolve()}", flush=True)
    print("\nRunning D3D11VA capture...", flush=True)

    result = subprocess.run(
        command,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    log_path.write_text(result.stderr, encoding="utf-8")

    images = sorted(output_dir.glob("frame-*.png"))
    if result.returncode:
        print(f"FAILED: FFmpeg exited with code {result.returncode}.", flush=True)
        print(result.stderr[-8000:], flush=True)
        return 1

    print(f"\nWrote {len(images)} consecutive PNG frames.", flush=True)
    print(f"Images: {output_dir.resolve()}", flush=True)
    print(f"Log: {log_path.resolve()}", flush=True)
    if not images:
        print("WARNING: FFmpeg succeeded but produced no PNGs.", flush=True)
        return 1

    print(
        "\nInspect whether these frames are clean or corrupted. Compare the same "
        "frame numbers/timestamps with the QSV and software sequences. If D3D11VA "
        "is clean while QSV is corrupt, that points specifically to the QSV "
        "decoder path. If both hardware paths are corrupt while software is clean, "
        "the issue is more likely shared Intel hardware decode/device handling.",
        flush=True,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
