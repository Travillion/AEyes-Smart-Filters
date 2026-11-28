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
            "Compare direct QSV hwdownload with QSV-to-D3D11 hwmap followed "
            "by hwdownload, using continuous frame sequences."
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
        default=Path("output/qsv-transfer-validation"),
    )
    args = parser.parse_args()

    media = args.media.expanduser().resolve()
    if not media.is_file():
        parser.error(f"Media file does not exist: {media}")

    info = probe_media(media, ffprobe_path=args.ffprobe).primary_video
    if info is None or not info.is_hdr:
        parser.error("This diagnostic expects an HDR video stream.")

    ranges = validation._parse_ranges(args.ranges)
    pixel_format = (info.pixel_format or "").lower()
    download_format = "p010le" if "10" in pixel_format or "12" in pixel_format else "nv12"
    args.output_dir.mkdir(parents=True, exist_ok=True)

    transfers = {
        "direct": f"hwdownload,format={download_format}",
        # Map the QSV surface to its D3D11 representation before downloading.
        # FFmpeg documents this QSV -> D3D11 -> system-memory route.
        "d3d11map": (
            "hwmap=derive_device=d3d11va,mode=read,format=d3d11,"
            f"hwdownload,format={download_format}"
        ),
    }

    print(f"Input: {media}", flush=True)
    print(f"Source: {info.width}x{info.height}, {info.pixel_format}; download={download_format}")
    print(f"Sampling: {args.rate} FPS; ranges: {', '.join(r.label for r in ranges)}")
    print("Each range/async-depth/transfer combination uses one continuous FFmpeg process.")
    print("No HDR normalization is performed.")
    print("Transfer paths: direct hwdownload; QSV -> D3D11 hwmap -> hwdownload.")
    print("Verbose FFmpeg logs will be saved beside the PNGs.")
    failures = 0

    for requested in ranges:
        seek = max(0.0, float(requested.start) - args.preroll_seconds)
        duration = float(requested.end) - seek

        for depth in (4, 1):
            for transfer_name, transfer_filter in transfers.items():
                stem = f"{requested.label}-depth{depth}-{transfer_name}"
                with tempfile.TemporaryDirectory(prefix="aeyes-qsv-transfer-") as temp:
                    nut_path = Path(temp) / "sequence.nut"
                    command = [
                        args.ffmpeg, "-hide_banner", "-loglevel", "verbose", "-nostdin",
                        "-init_hw_device", "d3d11va=igpu:,vendor_id=0x8086",
                        "-init_hw_device", "qsv=qs@igpu", "-filter_hw_device", "qs",
                        "-hwaccel", "qsv", "-hwaccel_output_format", "qsv",
                        "-async_depth", str(depth),
                        "-ss", str(seek), "-t", str(duration), "-copyts", "-i", str(media),
                        "-map", f"0:{info.index}", "-an", "-sn", "-dn",
                        "-vf", f"{transfer_filter},fps={args.rate}",
                        "-fps_mode", "passthrough",
                        "-enc_time_base:v", "demux",
                        "-c:v", "ffv1", "-level", "3", "-pix_fmt", download_format,
                        "-f", "nut", str(nut_path),
                    ]

                    print(f"\nRunning {stem}...", flush=True)
                    result = subprocess.run(
                        command,
                        capture_output=True,
                        text=True,
                        encoding="utf-8",
                        errors="replace",
                        check=False,
                    )
                    log_path = args.output_dir / f"{stem}.log"
                    log_path.write_text(result.stderr, encoding="utf-8")
                    if result.returncode or not nut_path.is_file() or nut_path.stat().st_size == 0:
                        print(f"FAIL {stem}: FFmpeg exit {result.returncode}")
                        print(result.stderr[-6000:])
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
                                image_path = (
                                    args.output_dir / f"{stem}-frame{index + 1:03d}.png"
                                )
                                validation._write_png(image_path, image)
                                suspicious = validation._suspicious_green_frame(image)
                                flag = "SUSPECT" if suspicious else "saved"
                                print(
                                    f"  {flag} frame {index + 1:03d}, "
                                    f"t={timestamp}: {image_path}",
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
                        print(
                            f"Completed {stem}: {count} frames; log={log_path}",
                            flush=True,
                        )

    print(f"\nTransfer diagnostic complete. Failures: {failures}.")
    print(f"Images and logs: {args.output_dir.resolve()}")
    print(
        "Compare matching timestamps across direct and d3d11map outputs, "
        "then compare depth 4 against depth 1."
    )
    print(
        "If D3D11 mapping is clean while direct download corrupts, the transfer "
        "route is implicated. If both corrupt at the same point, investigate "
        "QSV decode or the shared hardware surfaces."
    )
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
