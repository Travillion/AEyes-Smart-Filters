from __future__ import annotations

import argparse
import shutil
import subprocess
from pathlib import Path

from aeyes.video.probe import probe_media
import validate_range_seeking as validation


def _capture(
    *,
    ffmpeg: str,
    media: Path,
    stream_index: int,
    seek: float,
    duration: float,
    async_depth: int,
    extra_hw_frames: int | None,
    download_format: str,
    output_dir: Path,
) -> tuple[int, Path]:
    if output_dir.exists():
        shutil.rmtree(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    label = "default-pool" if extra_hw_frames is None else f"extra-{extra_hw_frames}-frames"
    log_path = output_dir.parent / f"{label}.log"
    filters = f"hwdownload,format={download_format},showinfo,format=rgb24"

    command = [
        ffmpeg,
        "-hide_banner",
        "-loglevel", "info",
        "-nostdin",
        "-init_hw_device", "d3d11va=igpu:,vendor_id=0x8086",
        "-init_hw_device", "qsv=qs@igpu",
        "-filter_hw_device", "qs",
        "-hwaccel", "qsv",
        "-hwaccel_output_format", "qsv",
        "-async_depth", str(async_depth),
    ]
    # This is an input/decoder setting. The baseline deliberately leaves it
    # unset; the comparison allocates additional hardware frames.
    if extra_hw_frames is not None:
        command += ["-extra_hw_frames", str(extra_hw_frames)]

    pattern = str(output_dir / "frame-%04d.png")
    command += [
        "-ss", str(seek),
        "-t", str(duration),
        "-copyts",
        "-i", str(media),
        "-map", f"0:{stream_index}",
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

    print(f"\nRunning {label}...", flush=True)
    print("Command: " + subprocess.list2cmdline(command), flush=True)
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
        print(f"  FAILED: FFmpeg exit code {result.returncode}", flush=True)
        print(result.stderr[-6000:], flush=True)
    else:
        print(f"  Wrote {len(images)} consecutive PNG frames.", flush=True)
        print(f"  Images: {output_dir.resolve()}", flush=True)
    print(f"  Log: {log_path.resolve()}", flush=True)
    return result.returncode, log_path


def main() -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Compare QSV consecutive-frame output with the default hardware-frame "
            "pool and an enlarged pool. The decode/filter/capture pipeline is otherwise identical."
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
    parser.add_argument("--async-depth", type=int, choices=(1, 4), default=1)
    parser.add_argument("--preroll-seconds", type=float, default=2.0)
    parser.add_argument(
        "--extra-hw-frames",
        type=int,
        default=32,
        help="Additional decoder hardware frames for the second run (default: 32).",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=Path("output/qsv-surface-pool"),
    )
    args = parser.parse_args()

    media = args.media.expanduser().resolve()
    if not media.is_file():
        parser.error(f"Media file does not exist: {media}")
    if args.extra_hw_frames < 1:
        parser.error("--extra-hw-frames must be at least 1.")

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

    print(f"Input: {media}", flush=True)
    print(f"Video stream: {info.index}; {info.codec}; {info.width}x{info.height}; {info.pixel_format}", flush=True)
    print(f"Requested interval: {requested.label} (movie-relative)", flush=True)
    print(f"QSV async depth: {args.async_depth} for both runs", flush=True)
    print(f"Downloaded format: {download_format}", flush=True)
    print("Frame-rate sampling: DISABLED; every decoded frame will be written.", flush=True)
    print("Only the decoder's extra hardware-frame allocation changes between runs.", flush=True)

    cases = (
        (None, args.output_dir / "default-pool"),
        (args.extra_hw_frames, args.output_dir / f"extra-{args.extra_hw_frames}-frames"),
    )
    failures = 0
    counts: list[int] = []
    for extra, folder in cases:
        code, _ = _capture(
            ffmpeg=args.ffmpeg,
            media=media,
            stream_index=info.index,
            seek=seek,
            duration=duration,
            async_depth=args.async_depth,
            extra_hw_frames=extra,
            download_format=download_format,
            output_dir=folder,
        )
        failures += int(code != 0)
        counts.append(len(list(folder.glob("frame-*.png"))))

    print("\nComparison complete.", flush=True)
    print(f"  Default pool: {counts[0]} PNG frames", flush=True)
    print(f"  Enlarged pool (+{args.extra_hw_frames}): {counts[1]} PNG frames", flush=True)
    print(f"  Output: {args.output_dir.resolve()}", flush=True)
    print(
        "Compare the same frame numbers in both folders, especially whether the "
        "enlarged-pool run delays or eliminates the green/corrupted frames. "
        "If FFmpeg rejects -extra_hw_frames, share the corresponding log; do not "
        "change any other settings.",
        flush=True,
    )
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
