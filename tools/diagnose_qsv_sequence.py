from __future__ import annotations

import argparse
import subprocess
import tempfile
from pathlib import Path

import av

import validate_range_seeking as validation
from aeyes.video.probe import probe_media


def main() -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Capture a continuous QSV decode/hwdownload sequence at 2 FPS, "
            "comparing async depths without restarting FFmpeg for each frame."
        )
    )
    parser.add_argument("media", type=Path)
    parser.add_argument("--ffmpeg", default="ffmpeg")
    parser.add_argument("--ffprobe", default="ffprobe")
    parser.add_argument(
        "--ranges",
        default="00:45:00-00:45:20,01:10:00-01:10:20",
        help="Comma-separated movie-relative ranges, HH:MM:SS-HH:MM:SS.",
    )
    parser.add_argument("--rate", type=int, choices=(1, 2, 4), default=2)
    parser.add_argument("--preroll-seconds", type=float, default=5.0)
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=Path("output/qsv-sequence-validation"),
    )
    args = parser.parse_args()

    media = args.media.expanduser().resolve()
    if not media.is_file():
        parser.error(f"Media file does not exist: {media}")

    info = probe_media(media, ffprobe_path=args.ffprobe).primary_video
    if info is None or not info.is_hdr:
        parser.error("This diagnostic expects an HDR video stream.")

    ranges = validation._parse_ranges(args.ranges)
    origin = validation._timeline_origin(media)
    pixel_format = (info.pixel_format or "").lower()
    download_format = "p010le" if "10" in pixel_format or "12" in pixel_format else "nv12"
    args.output_dir.mkdir(parents=True, exist_ok=True)

    print(f"Input: {media}", flush=True)
    print(f"Source: {info.width}x{info.height}, {info.pixel_format}; download={download_format}")
    print(f"Sampling: {args.rate} FPS; ranges: {', '.join(r.label for r in ranges)}")
    print("Each range/depth uses ONE continuous FFmpeg process; no per-frame restarts.")
    print("Only Stage A is captured: QSV decode -> hwdownload -> lossless NUT.")
    failures = 0

    for requested in ranges:
        start = origin + requested.start
        end = origin + requested.end
        seek = max(0.0, float(requested.start) - args.preroll_seconds)
        duration = float(requested.end) - seek
        for depth in (4, 1):
            stem = f"{requested.label}-depth{depth}"
            with tempfile.TemporaryDirectory(prefix="aeyes-qsv-sequence-") as temp:
                nut_path = Path(temp) / "sequence.nut"
                command = [
                    args.ffmpeg, "-hide_banner", "-loglevel", "warning", "-nostdin",
                    "-init_hw_device", "d3d11va=igpu:,vendor_id=0x8086",
                    "-init_hw_device", "qsv=qs@igpu", "-filter_hw_device", "qs",
                    "-hwaccel", "qsv", "-hwaccel_output_format", "qsv",
                    "-async_depth", str(depth),
                    "-ss", str(seek), "-t", str(duration), "-copyts", "-i", str(media),
                    "-map", f"0:{info.index}", "-an", "-sn", "-dn",
                    "-vf", f"hwdownload,format={download_format},fps={args.rate}",
                    "-fps_mode", "passthrough",
                    "-enc_time_base:v", "demux",
                    "-c:v", "ffv1", "-level", "3", "-pix_fmt", download_format,
                    "-f", "nut", str(nut_path),
                ]
                print(f"\nRunning {stem} (one continuous decode)...", flush=True)
                result = subprocess.run(
                    command, capture_output=True, text=True,
                    encoding="utf-8", errors="replace", check=False,
                )
                if result.returncode or not nut_path.is_file() or nut_path.stat().st_size == 0:
                    print(f"FAIL {stem}: FFmpeg exit {result.returncode}")
                    print(result.stderr.strip())
                    failures += 1
                    continue

                count = 0
                try:
                    with av.open(str(nut_path), mode="r", format="nut") as container:
                        stream = container.streams.video[0]
                        for index, frame in enumerate(container.decode(stream)):
                            image = frame.to_ndarray(format="rgb24")
                            timestamp = (
                                float(frame.pts * frame.time_base)
                                if frame.pts is not None and frame.time_base is not None
                                else None
                            )
                            image_path = args.output_dir / f"{stem}-frame{index + 1:03d}.png"
                            validation._write_png(image_path, image)
                            suspicious = validation._suspicious_green_frame(image)
                            flag = "SUSPECT" if suspicious else "saved"
                            print(
                                f"  {flag} frame {index + 1:03d}, t={timestamp}: {image_path}",
                                flush=True,
                            )
                            count += 1
                except Exception as exc:
                    print(f"FAIL {stem}: could not read NUT sequence: {exc}")
                    failures += 1
                    continue

                if count == 0:
                    print(f"FAIL {stem}: no frames decoded")
                    failures += 1
                else:
                    print(f"Completed {stem}: {count} consecutive samples", flush=True)

    print(f"\nSequence diagnostic complete. Failures: {failures}.")
    print(f"Images: {args.output_dir.resolve()}")
    print("Compare depth 4 and depth 1 at matching frame numbers/timestamps.")
    print("A progressive failure within one run points toward queue/surface lifetime; "
          "corruption already present in the first samples points toward seek/decode or transfer.")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
