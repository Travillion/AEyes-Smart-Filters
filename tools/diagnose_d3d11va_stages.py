#!/usr/bin/env python
"""Stage-by-stage D3D11VA production-pipeline diagnostic (Ant-Man first).

Runs the production FFmpeg command shape on the Ant-Man H.264 SDR sample range.
The production filter chain is obtained from sampler._normalization_filter()
and only instrumented with showinfo filters. No production sampler behavior is
changed. The report captures showinfo at download, selection, and normalization,
plus exact PTS from the encoded NUT frames read back by PyAV.

Example:
  python tools/diagnose_d3d11va_stages.py
  python tools/diagnose_d3d11va_stages.py --output-dir artifacts/d3d11va-stages/ant-man-rerun
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
from decimal import Decimal
from fractions import Fraction
from pathlib import Path

import av

from aeyes.video.probe import probe_media
from aeyes.video.sampler import _normalization_filter, _timeline_origin
from aeyes.video.timestamps import TimeRange

MEDIA = Path(r"E:\Movies\Ant-Man\Marvel's Ant-Man - Lossless.mkv")
START = Decimal("166.007")
DURATION = Decimal(15)
SAMPLE_RATE = 6


def decimal_fraction(value: Fraction) -> str:
    return str(Decimal(value.numerator) / Decimal(value.denominator))


def parse_showinfo(stderr: str) -> dict[str, list[dict]]:
    """Extract showinfo frame records grouped by the named filter instance."""
    stages: dict[str, list[dict]] = {
        "downloaded": [],
        "selected": [],
        "normalized": [],
    }
    pattern = re.compile(
        r"showinfo@(downloaded|selected|normalized).*?"
        r"\bn:\s*(\d+).*?\bpts:\s*(-?\d+).*?"
        r"\bpts_time:\s*([-+0-9.eE]+)"
    )
    for line in stderr.splitlines():
        match = pattern.search(line)
        if not match:
            continue
        stage, number, pts, pts_time = match.groups()
        stages[stage].append(
            {
                "stage_frame_number": int(number),
                "pts": int(pts),
                "pts_time": pts_time,
                "log_line": line.strip(),
            }
        )
    return stages


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, default=Path("artifacts/d3d11va-stages/ant-man"))
    args = parser.parse_args()

    source = MEDIA.expanduser().resolve()
    if not source.is_file():
        raise SystemExit(f"Ant-Man source file not found: {source}")

    info = probe_media(source).primary_video
    if info is None:
        raise SystemExit("No primary video stream found.")

    time_range = TimeRange(START, START + DURATION)
    with av.open(str(source), mode="r") as reference:
        source_stream = reference.streams.video[0]
        if not source_stream.time_base:
            raise SystemExit("Source video stream has no time base.")
        source_time_base = Fraction(source_stream.time_base)
        origin = _timeline_origin(reference, source_stream)

    absolute_start = origin + time_range.start
    absolute_end = origin + time_range.end
    production_filter = _normalization_filter(
        info.pixel_format, info.is_hdr, absolute_start, absolute_end, SAMPLE_RATE
    )

    # Insert showinfo without changing or rebuilding any production filter.
    source_format = (info.pixel_format or "").lower()
    download_format = "p010le" if "10" in source_format or "12" in source_format else "nv12"
    download_prefix = f"hwdownload,format={download_format},"
    if not production_filter.startswith(download_prefix):
        raise SystemExit("Production filter layout changed; update diagnostic instrumentation.")
    instrumented_filter = production_filter.replace(
        download_prefix,
        download_prefix + "showinfo@downloaded,",
        1,
    )

    interval = Decimal(1) / Decimal(SAMPLE_RATE)
    selection = f"select=gte(t\\,{absolute_start}+selected_n*{interval})*lt(t\\,{absolute_end})"
    if selection not in instrumented_filter:
        raise SystemExit(
            "Production selection expression changed; update diagnostic instrumentation."
        )
    instrumented_filter = instrumented_filter.replace(
        selection,
        f"{selection},showinfo@selected",
        1,
    )
    instrumented_filter += ",showinfo@normalized"

    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise SystemExit("FFmpeg was not found on PATH.")

    command = [
        ffmpeg,
        "-hide_banner",
        "-loglevel",
        "info",
        "-nostdin",
        "-init_hw_device",
        "d3d11va=igpu:,vendor_id=0x8086",
        "-filter_hw_device",
        "igpu",
        "-hwaccel",
        "d3d11va",
        "-hwaccel_output_format",
        "d3d11",
        "-ss",
        str(time_range.start),
        "-t",
        str(time_range.end - time_range.start),
        "-copyts",
        "-i",
        str(source),
        "-map",
        f"0:{info.index}",
        "-an",
        "-sn",
        "-dn",
        "-vf",
        instrumented_filter,
        "-fps_mode",
        "passthrough",
        "-enc_time_base:v",
        "demux",
        "-c:v",
        "ffv1",
        "-level",
        "3",
        "-pix_fmt",
        "rgb24",
        "-f",
        "nut",
    ]

    output_dir = args.output_dir.expanduser().resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    output_path = output_dir / "ant-man-instrumented.nut"
    log_path = output_dir / "ffmpeg.log"
    report_path = output_dir / "report.json"

    result = subprocess.run(
        command + ["-y", str(output_path)],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        check=False,
    )
    stderr = result.stderr.decode("utf-8", errors="replace")
    log_path.write_text(stderr, encoding="utf-8")
    if result.returncode:
        report = {
            "status": "FFMPEG_ERROR",
            "return_code": result.returncode,
            "error_tail": stderr[-12000:],
            "command": command + ["-y", str(output_path)],
        }
        report_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
        print(f"FFmpeg failed ({result.returncode}); details: {log_path}")
        return 1

    stages = parse_showinfo(stderr)
    nut_frames = []
    with av.open(str(output_path), mode="r", format="nut") as normalized:
        if not normalized.streams.video:
            raise SystemExit("Instrumented FFmpeg output contains no video stream.")
        output_stream = normalized.streams.video[0]
        for index, frame in enumerate(normalized.decode(output_stream)):
            if frame.pts is None or frame.time_base is None:
                nut_frames.append({"index": index, "error": "missing PTS/time_base"})
                continue
            pts_time = Fraction(frame.pts) * Fraction(frame.time_base)
            movie_time = Decimal(pts_time.numerator) / Decimal(pts_time.denominator) - origin
            source_pts = pts_time / source_time_base
            nut_frames.append(
                {
                    "index": index,
                    "pts": frame.pts,
                    "time_base": str(frame.time_base),
                    "pts_seconds_absolute": decimal_fraction(pts_time),
                    "movie_timestamp_seconds": str(movie_time),
                    "source_pts_exact": (
                        source_pts.numerator if source_pts.denominator == 1 else None
                    ),
                    "source_time_base": str(source_time_base),
                    "width": frame.width,
                    "height": frame.height,
                    "format": frame.format.name,
                }
            )

    expected = []
    target = START
    while target < START + DURATION:
        expected.append(str(target))
        target += interval

    report = {
        "status": "PASS" if len(nut_frames) == len(expected) else "FRAME_COUNT_DIFFERENCE",
        "case": "ant-man",
        "media": str(source),
        "video": {
            "codec": info.codec,
            "stream_index": info.index,
            "pixel_format": info.pixel_format,
            "width": info.width,
            "height": info.height,
            "is_hdr": info.is_hdr,
            "source_time_base": str(source_time_base),
            "timeline_origin_seconds": str(origin),
        },
        "range": {
            "start_movie_seconds": str(START),
            "end_movie_seconds_exclusive": str(START + DURATION),
            "sample_rate": SAMPLE_RATE,
            "expected_samples": len(expected),
            "requested_timestamps_seconds": expected,
        },
        "production_filter": production_filter,
        "instrumented_filter": instrumented_filter,
        "stage_counts": {name: len(rows) for name, rows in stages.items()},
        "stages": stages,
        "nut_frame_count": len(nut_frames),
        "nut_frames": nut_frames,
        "command": command + ["-y", str(output_path)],
        "log_file": str(log_path),
        "interpretation_hints": [
            "downloaded count/PTS describes frames entering selection after hwdownload.",
            "selected count/PTS describes frames emitted by the production select expression.",
            "normalized count/PTS checks whether color conversion or metadata filters alter timing/count.",
            "NUT count/PTS checks the encoded intermediate and PyAV readback.",
            "showinfo is observational; all production filters and FFmpeg command options are retained.",
        ],
    }
    report_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(
        json.dumps(
            {
                "status": report["status"],
                "stage_counts": report["stage_counts"],
                "nut_frame_count": len(nut_frames),
                "expected": len(expected),
                "report": str(report_path),
                "log": str(log_path),
            },
            indent=2,
        )
    )
    return 0 if report["status"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
