from __future__ import annotations

import argparse
import subprocess
from pathlib import Path

import av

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
            "Test whether QSV sequence corruption is introduced when NUT "
            "frames are converted to PNG by comparing PyAV and FFmpeg."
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
        default=Path("output/qsv-png-pipeline-validation"),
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

    stem = f"{requested.label}-depth{args.async_depth}-direct"
    nut_path = args.output_dir / f"{stem}.nut"
    qsv_log = args.output_dir / f"{stem}-qsv.log"
    pyav_dir = args.output_dir / f"{stem}-pyav"
    ffmpeg_dir = args.output_dir / f"{stem}-ffmpeg"
    pyav_dir.mkdir(parents=True, exist_ok=True)
    ffmpeg_dir.mkdir(parents=True, exist_ok=True)

    seek = max(0.0, float(requested.start) - args.preroll_seconds)
    duration = float(requested.end) - seek
    qsv_filter = f"hwdownload,format={download_format},fps={args.rate}"

    command = [
        args.ffmpeg, "-hide_banner", "-loglevel", "verbose", "-nostdin",
        "-init_hw_device", "d3d11va=igpu:,vendor_id=0x8086",
        "-init_hw_device", "qsv=qs@igpu", "-filter_hw_device", "qs",
        "-hwaccel", "qsv", "-hwaccel_output_format", "qsv",
        "-async_depth", str(args.async_depth),
        "-ss", str(seek), "-t", str(duration), "-copyts", "-i", str(media),
        "-map", f"0:{info.index}", "-an", "-sn", "-dn",
        "-vf", qsv_filter,
        "-fps_mode", "passthrough",
        "-enc_time_base:v", "demux",
        "-c:v", "ffv1", "-level", "3", "-pix_fmt", download_format,
        "-y", "-f", "nut", str(nut_path),
    ]

    print(f"Input: {media}", flush=True)
    print(f"Range: {requested.label}; sampling: {args.rate} FPS")
    print(f"QSV async depth: {args.async_depth}; downloaded format: {download_format}")
    print("Stage 1/3: decoding with QSV and preserving downloaded frames in FFV1/NUT.")
    result = _run(command, qsv_log)
    if result.returncode or not nut_path.is_file() or nut_path.stat().st_size == 0:
        print(f"FAIL: QSV/NUT stage exited with {result.returncode}.")
        print(result.stderr[-6000:])
        return 1

    print(f"Preserved intermediate: {nut_path} ({nut_path.stat().st_size:,} bytes)")
    print("Stage 2/3: decoding that exact NUT with PyAV and writing PNGs.")
    pyav_count = 0
    try:
        with av.open(str(nut_path), mode="r", format="nut") as container:
            stream = container.streams.video[0]
            for index, frame in enumerate(container.decode(stream), start=1):
                image = frame.to_ndarray(format="rgb24")
                timestamp = (
                    float(frame.pts * frame.time_base)
                    if frame.pts is not None and frame.time_base is not None
                    else None
                )
                image_path = pyav_dir / f"frame-{index:03d}.png"
                validation._write_png(image_path, image)
                flag = "SUSPECT" if validation._suspicious_green_frame(image) else "saved"
                print(
                    f"  PyAV {flag}: frame {index:03d}, t={timestamp}, {image_path}",
                    flush=True,
                )
                pyav_count += 1
    except Exception as exc:
        print(f"FAIL: PyAV could not decode the preserved NUT: {exc}")
        return 1

    print("Stage 3/3: decoding the same NUT with FFmpeg and writing PNGs.")
    ffmpeg_pattern = str(ffmpeg_dir / "frame-%03d.png")
    png_command = [
        args.ffmpeg, "-hide_banner", "-loglevel", "verbose", "-nostdin",
        "-i", str(nut_path), "-map", "0:v:0", "-an",
        "-fps_mode", "passthrough", "-vf", "format=rgb24",
        "-start_number", "1", "-y", ffmpeg_pattern,
    ]
    png_log = args.output_dir / f"{stem}-ffmpeg-png.log"
    png_result = _run(png_command, png_log)
    ffmpeg_images = sorted(ffmpeg_dir.glob("frame-*.png"))
    if png_result.returncode:
        print(f"FAIL: FFmpeg PNG stage exited with {png_result.returncode}.")
        print(png_result.stderr[-6000:])
        return 1

    print(f"PyAV PNG count: {pyav_count}")
    print(f"FFmpeg PNG count: {len(ffmpeg_images)}")
    print(f"Intermediate NUT: {nut_path}")
    print(f"PyAV images: {pyav_dir}")
    print(f"FFmpeg images: {ffmpeg_dir}")
    print(f"Logs: {qsv_log}, {png_log}")

    if pyav_count == 0 or len(ffmpeg_images) == 0:
        print("FAIL: one of the image paths produced no PNGs.")
        return 1
    if pyav_count != len(ffmpeg_images):
        print("WARNING: PNG counts differ; compare the generated frame sequences carefully.")
    else:
        print("Frame counts match. Compare identically numbered PNGs side by side.")
    print(
        "Interpretation: similar corruption in both sets points upstream of PNG "
        "generation (QSV/download/NUT). Corruption in only one set points to that "
        "decoder/conversion/PNG path. Different color appearance alone is not "
        "evidence of corruption; look for the distinctive spatial artifacts."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
