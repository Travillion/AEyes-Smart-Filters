from __future__ import annotations

import argparse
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
            "Compare direct QSV-to-PNG extraction with a lossless FFV1/NUT "
            "round trip, splitting the same downloaded QSV frames."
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
        default=Path("output/qsv-nut-isolation"),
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
    args.output_dir.mkdir(parents=True, exist_ok=True)

    stem = f"{requested.label}-depth{args.async_depth}"
    nut_path = args.output_dir / f"{stem}.nut"
    direct_dir = args.output_dir / f"{stem}-direct-png"
    roundtrip_dir = args.output_dir / f"{stem}-nut-png"
    direct_dir.mkdir(parents=True, exist_ok=True)
    roundtrip_dir.mkdir(parents=True, exist_ok=True)

    seek = max(0.0, float(requested.start) - args.preroll_seconds)
    duration = float(requested.end) - seek
    direct_pattern = str(direct_dir / "frame-%03d.png")
    roundtrip_pattern = str(roundtrip_dir / "frame-%03d.png")

    # Split only after the QSV frames have been downloaded and sampled. Both
    # outputs therefore receive the same frames from the same decode process.
    filter_graph = (
        f"[0:{info.index}]hwdownload,format={download_format},fps={args.rate},"
        "split=2[direct][archive];"
        "[direct]format=rgb24[direct_rgb]"
    )
    command = [
        args.ffmpeg, "-hide_banner", "-loglevel", "verbose", "-nostdin",
        "-init_hw_device", "d3d11va=igpu:,vendor_id=0x8086",
        "-init_hw_device", "qsv=qs@igpu", "-filter_hw_device", "qs",
        "-hwaccel", "qsv", "-hwaccel_output_format", "qsv",
        "-async_depth", str(args.async_depth),
        "-ss", str(seek), "-t", str(duration), "-copyts", "-i", str(media),
        "-an", "-sn", "-dn",
        "-filter_complex", filter_graph,
        "-map", "[direct_rgb]", "-fps_mode", "passthrough",
        "-c:v", "png", "-pix_fmt", "rgb24", "-start_number", "1",
        "-compression_level", "1", "-y", direct_pattern,
        "-map", "[archive]", "-fps_mode", "passthrough",
        "-enc_time_base:v", "demux",
        "-c:v", "ffv1", "-level", "3", "-pix_fmt", download_format,
        "-y", "-f", "nut", str(nut_path),
    ]

    print(f"Input: {media}", flush=True)
    print(f"Range: {requested.label}; sampling: {args.rate} FPS")
    print(f"QSV async depth: {args.async_depth}; downloaded format: {download_format}")
    print("Stage 1/2: one QSV decode, split into direct PNG and FFV1/NUT outputs.")
    qsv_log = args.output_dir / f"{stem}-qsv-split.log"
    result = _run(command, qsv_log)
    if result.returncode:
        print(f"FAIL: QSV split/output stage exited with {result.returncode}.")
        print(result.stderr[-8000:])
        return 1
    if not nut_path.is_file() or nut_path.stat().st_size == 0:
        print("FAIL: QSV stage did not produce a usable NUT file.")
        return 1

    direct_images = sorted(direct_dir.glob("frame-*.png"))
    print(f"Direct PNG frames: {len(direct_images)}")
    print(f"Preserved NUT: {nut_path} ({nut_path.stat().st_size:,} bytes)")
    if not direct_images:
        print("FAIL: direct PNG output contains no frames.")
        return 1

    print("Stage 2/2: decode the NUT file and write comparison PNGs.")
    roundtrip_command = [
        args.ffmpeg, "-hide_banner", "-loglevel", "verbose", "-nostdin",
        "-i", str(nut_path), "-map", "0:v:0", "-an",
        "-fps_mode", "passthrough", "-vf", "format=rgb24",
        "-c:v", "png", "-pix_fmt", "rgb24", "-start_number", "1",
        "-compression_level", "1", "-y", roundtrip_pattern,
    ]
    roundtrip_log = args.output_dir / f"{stem}-nut-to-png.log"
    roundtrip_result = _run(roundtrip_command, roundtrip_log)
    if roundtrip_result.returncode:
        print(
            f"FAIL: NUT-to-PNG stage exited with {roundtrip_result.returncode}."
        )
        print(roundtrip_result.stderr[-8000:])
        return 1

    roundtrip_images = sorted(roundtrip_dir.glob("frame-*.png"))
    print(f"Direct PNGs: {direct_dir}")
    print(f"NUT-round-trip PNGs: {roundtrip_dir}")
    print(f"Frame counts: direct={len(direct_images)}, NUT round trip={len(roundtrip_images)}")
    print(f"Logs: {qsv_log}, {roundtrip_log}")

    if not roundtrip_images:
        print("FAIL: NUT round trip produced no PNGs.")
        return 1
    if len(direct_images) != len(roundtrip_images):
        print("WARNING: frame counts differ; compare matching timestamps carefully.")
    else:
        print("Frame counts match. Compare identically numbered images side by side.")

    print(
        "Interpretation: if direct PNGs are clean but NUT-round-trip PNGs are "
        "corrupt, investigate FFV1/NUT encoding or decoding. If both show the "
        "same artifacts, the problem is before the split (QSV decode or "
        "hwdownload). Small color differences are possible; look for the same "
        "distinctive spatial corruption."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
