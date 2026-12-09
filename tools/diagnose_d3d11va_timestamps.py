#!/usr/bin/env python
"""Instrument the production D3D11VA sampling path without changing it.

The diagnostic reproduces the current sampler's seek, hardware device,
decode, download, selection expression, output time-base, and NUT encoding.
It adds showinfo taps immediately before and after select, plus FFmpeg
-debug_ts packet/decoder logging.

Example (15-second range beginning at 120 seconds, sampled at 6 fps):
  python tools/diagnose_d3d11va_timestamps.py --media "E:\\Movies\\Deja Vu\\Deja Vu.mkv" --start 120 --duration 15 --sample-rate 6

The source movie is never modified. The selected NUT, FFmpeg log, and JSON
report are retained under artifacts/d3d11va-diagnostics by default.
"""

from __future__ import annotations

import argparse
import json
from itertools import pairwise
import re
import shutil
import subprocess
import sys
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

import av

from aeyes.video.probe import probe_media
from aeyes.video.sampler import _normalization_filter, _timeline_origin

_SHOWINFO = re.compile(
    r"\bn:\s*(?P<n>\d+)\s+pts:\s*(?P<pts>-?\d+|NOPTS)"
    r"\s+pts_time:\s*(?P<pts_time>\S+).*?"
    r"\bfmt:\s*(?P<format>\S+).*?\bs:\s*(?P<size>\d+x\d+)"
)


def decimal_text(value: Decimal) -> str:
    return format(value, "f")


def parse_showinfo(stderr: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Extract pre-select and post-select frame records from showinfo output."""
    before: list[dict[str, Any]] = []
    after: list[dict[str, Any]] = []
    for line in stderr.splitlines():
        if "showinfo" not in line:
            continue
        match = _SHOWINFO.search(line)
        if not match:
            continue
        raw_time = match.group("pts_time")
        try:
            pts_time = Decimal(raw_time)
        except InvalidOperation:
            pts_time = None
        record = {
            "n": int(match.group("n")),
            "pts": None if match.group("pts") == "NOPTS" else int(match.group("pts")),
            "pts_time": decimal_text(pts_time) if pts_time is not None else raw_time,
            "format": match.group("format"),
            "size": match.group("size"),
        }
        if "preselect" in line:
            before.append(record)
        elif "selected" in line:
            after.append(record)
    return before, after


def parse_nut_frames(path: Path) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    with av.open(str(path), mode="r", format="nut") as container:
        if not container.streams.video:
            raise RuntimeError("Diagnostic NUT contains no video stream.")
        stream = container.streams.video[0]
        for index, frame in enumerate(container.decode(stream)):
            if frame.pts is None or frame.time_base is None:
                timestamp = None
            else:
                timestamp = Decimal(frame.pts) * (
                    Decimal(frame.time_base.numerator) / Decimal(frame.time_base.denominator)
                )
            records.append(
                {
                    "index": index,
                    "pts": frame.pts,
                    "time_base": str(frame.time_base) if frame.time_base else None,
                    "timestamp": decimal_text(timestamp) if timestamp is not None else None,
                    "width": frame.width,
                    "height": frame.height,
                    "pixel_format": frame.format.name,
                }
            )
    return records


def make_filter_graph(
    production_filter: str,
    absolute_start: Decimal,
    absolute_end: Decimal,
    sample_rate: int,
    stream_index: int,
) -> str:
    """Add observation taps around the exact production select/color chain."""
    marker = ",select="
    if marker not in production_filter:
        raise RuntimeError("Could not locate select stage in production filter.")
    download, tail = production_filter.split(marker, 1)
    selection_end = f"*lt(t\\,{absolute_end})"
    end_index = tail.find(selection_end)
    if end_index < 0:
        raise RuntimeError("Could not parse production select expression.")
    selection = "select=" + tail[: end_index + len(selection_end)]
    color_and_metadata = tail[end_index + len(selection_end) :].lstrip(",")
    return (
        f"[0:{stream_index}]{download},split=2[pre][forselect];"
        f"[pre]showinfo@preselect,nullsink;"
        f"[forselect]{selection},showinfo@selected,"
        f"{color_and_metadata}[out]"
    )


def expected_targets(start: Decimal, end: Decimal, sample_rate: int) -> list[Decimal]:
    interval = Decimal(1) / Decimal(sample_rate)
    result: list[Decimal] = []
    target = start
    while target < end:
        result.append(target)
        target += interval
    return result


def first_frame_at_or_after(
    frames: list[dict[str, Any]], target: Decimal, origin: Decimal
) -> dict[str, Any] | None:
    for frame in frames:
        try:
            absolute = Decimal(str(frame["pts_time"]))
        except (InvalidOperation, TypeError):
            continue
        if absolute - origin >= target:
            return frame
    return None


def run_diagnostic(
    media: Path,
    start: Decimal,
    duration: Decimal,
    sample_rate: int,
    output_dir: Path,
    ffmpeg_override: str | None,
    timeout: int,
) -> dict[str, Any]:
    info = probe_media(media).primary_video
    if info is None:
        raise RuntimeError("Input contains no video stream.")

    with av.open(str(media), mode="r") as reference:
        if not reference.streams.video:
            raise RuntimeError("Input contains no video stream.")
        source_stream = reference.streams.video[0]
        if source_stream.time_base is None:
            raise RuntimeError("Input video stream has no time base.")
        source_time_base = source_stream.time_base
        origin = _timeline_origin(reference, source_stream)

    ffmpeg = (
        (
            shutil.which(ffmpeg_override)
            if ffmpeg_override and not Path(ffmpeg_override).is_file()
            else ffmpeg_override
        )
        if ffmpeg_override
        else shutil.which("ffmpeg")
    )
    if not ffmpeg:
        raise RuntimeError("FFmpeg was not found. Install it or pass --ffmpeg.")

    end = start + duration
    absolute_start = origin + start
    absolute_end = origin + end
    production_filter = _normalization_filter(
        info.pixel_format, info.is_hdr, absolute_start, absolute_end, sample_rate
    )
    graph = make_filter_graph(
        production_filter, absolute_start, absolute_end, sample_rate, info.index
    )

    output_dir.mkdir(parents=True, exist_ok=True)
    nut_path = output_dir / "hardware-selected.nut"
    log_path = output_dir / "ffmpeg.log"
    report_path = output_dir / "report.json"

    # These arguments intentionally mirror _iter_d3d11va_sampled_frames().
    command = [
        str(ffmpeg),
        "-hide_banner",
        "-loglevel",
        "info",
        "-debug_ts",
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
        decimal_text(start),
        "-t",
        decimal_text(duration),
        "-copyts",
        "-i",
        str(media),
        "-an",
        "-sn",
        "-dn",
        "-filter_complex",
        graph,
        "-map",
        "[out]",
        "-fps_mode:v",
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
        "-y",
        str(nut_path),
    ]

    try:
        result = subprocess.run(
            command,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        partial = exc.stderr or ""
        if isinstance(partial, bytes):
            partial = partial.decode("utf-8", errors="replace")
        log_path.write_text(partial, encoding="utf-8")
        raise RuntimeError(f"FFmpeg timed out after {timeout}s. Partial log: {log_path}") from exc

    stderr = result.stderr or ""
    log_path.write_text(stderr, encoding="utf-8")
    if result.returncode != 0:
        raise RuntimeError(
            f"FFmpeg D3D11VA diagnostic failed ({result.returncode}). "
            f"See {log_path} for the complete log.\n{stderr[-5000:]}"
        )
    if not nut_path.is_file() or nut_path.stat().st_size == 0:
        raise RuntimeError("FFmpeg completed without producing the diagnostic NUT.")

    preselect, selected = parse_showinfo(stderr)
    nut_frames = parse_nut_frames(nut_path)
    targets = expected_targets(start, end, sample_rate)

    preselect_relative = []
    for frame in preselect:
        try:
            absolute = Decimal(str(frame["pts_time"]))
            relative = absolute - origin
        except (InvalidOperation, TypeError):
            relative = None
        preselect_relative.append(
            {
                **frame,
                "movie_relative_seconds": (
                    decimal_text(relative) if relative is not None else None
                ),
            }
        )

    selected_relative = []
    for frame in selected:
        try:
            absolute = Decimal(str(frame["pts_time"]))
            relative = absolute - origin
        except (InvalidOperation, TypeError):
            relative = None
        selected_relative.append(
            {
                **frame,
                "movie_relative_seconds": (
                    decimal_text(relative) if relative is not None else None
                ),
            }
        )

    target_comparison = []
    for index, target in enumerate(targets):
        expected = first_frame_at_or_after(preselect, target, origin)
        actual = selected[index] if index < len(selected) else None
        expected_time = Decimal(str(expected["pts_time"])) - origin if expected else None
        actual_time = Decimal(str(actual["pts_time"])) - origin if actual else None
        target_comparison.append(
            {
                "target_index": index,
                "requested_movie_seconds": decimal_text(target),
                "first_preselect_frame_at_or_after_target": expected,
                "expected_actual_movie_seconds": (
                    decimal_text(expected_time) if expected_time is not None else None
                ),
                "select_filter_frame": actual,
                "select_filter_movie_seconds": (
                    decimal_text(actual_time) if actual_time is not None else None
                ),
                "matches_expected_preselect_frame": (
                    expected is not None
                    and actual is not None
                    and expected["pts"] == actual["pts"]
                    and expected["pts_time"] == actual["pts_time"]
                ),
            }
        )

    packet_lines = [
        line for line in stderr.splitlines() if "demuxer ->" in line and "type:video" in line
    ]
    decoder_lines = [
        line for line in stderr.splitlines() if "decoder ->" in line and "type:video" in line
    ]
    selected_times = [
        Decimal(str(item["pts_time"])) for item in selected if item["pts_time"] is not None
    ]
    selected_deltas = [decimal_text(right - left) for left, right in pairwise(selected_times)]
    expected_count = len(targets)

    report = {
        "status": "DIAGNOSTIC_COMPLETE",
        "media": str(media),
        "video_stream_index": info.index,
        "codec": info.codec,
        "source_pixel_format": info.pixel_format,
        "detected_mode": "hdr" if info.is_hdr else "sdr",
        "ffmpeg": str(ffmpeg),
        "ffmpeg_exit_code": result.returncode,
        "range": {
            "start_movie_seconds": decimal_text(start),
            "duration_seconds": decimal_text(duration),
            "end_movie_seconds_exclusive": decimal_text(end),
            "sample_rate": sample_rate,
            "interval_seconds": decimal_text(Decimal(1) / Decimal(sample_rate)),
            "expected_sample_count": expected_count,
        },
        "source_timing": {
            "timeline_origin_seconds": decimal_text(origin),
            "source_stream_time_base": str(source_time_base),
        },
        "diagnostic_method": (
            "Production D3D11VA command and select expression reproduced; "
            "showinfo taps observe frames immediately after hwdownload/format "
            "and immediately after select. FFmpeg -debug_ts records demuxer "
            "packet and decoder timestamp diagnostics."
        ),
        "filter_graph": graph,
        "counts": {
            "preselect_decoded_frames": len(preselect),
            "select_filter_output_frames": len(selected),
            "nut_decoded_frames": len(nut_frames),
            "demuxer_video_packet_debug_lines": len(packet_lines),
            "decoder_video_frame_debug_lines": len(decoder_lines),
        },
        "preselect_frames": preselect_relative,
        "selected_frames": selected_relative,
        "nut_frames": nut_frames,
        "selected_frame_timestamp_deltas_seconds": selected_deltas,
        "target_comparison": target_comparison,
        "all_targets_have_a_preselect_candidate": all(
            item["first_preselect_frame_at_or_after_target"] is not None
            for item in target_comparison
        ),
        "select_count_matches_expected": len(selected) == expected_count,
        "nut_count_matches_select_count": len(nut_frames) == len(selected),
        "select_matches_preselect_candidates": all(
            item["matches_expected_preselect_frame"] for item in target_comparison
        )
        and len(selected) == expected_count,
        "files": {
            "nut": nut_path.name,
            "ffmpeg_log": log_path.name,
            "report": report_path.name,
        },
        "notes": [
            "A completed diagnostic is not a PASS/FAIL verdict on hardware decoding.",
            "Compare preselect_frames with selected_frames to locate timestamp/selection divergence.",
            "Compare selected_frames with nut_frames to locate timestamp changes during encoding/muxing.",
            "The full -debug_ts and showinfo output is retained in ffmpeg.log.",
        ],
    }
    report_path.write_text(json.dumps(report, indent=2), encoding="utf-8")

    print(
        json.dumps(
            {
                "status": report["status"],
                "media": str(media),
                "range": report["range"],
                "counts": report["counts"],
                "select_count_matches_expected": report["select_count_matches_expected"],
                "nut_count_matches_select_count": report["nut_count_matches_select_count"],
                "select_matches_preselect_candidates": report[
                    "select_matches_preselect_candidates"
                ],
                "output_directory": str(output_dir),
                "report": str(report_path),
                "ffmpeg_log": str(log_path),
                "nut": str(nut_path),
            },
            indent=2,
        )
    )
    print("\nD3D11VA TIMESTAMP DIAGNOSTIC COMPLETE — inspect report.json and ffmpeg.log.")
    return report


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--media", type=Path, required=True)
    parser.add_argument(
        "--start", type=Decimal, required=True, help="Movie-relative start time in seconds."
    )
    parser.add_argument(
        "--duration", type=Decimal, required=True, help="Duration in seconds; must be positive."
    )
    parser.add_argument("--sample-rate", type=int, default=6, choices=(2, 4, 6, 12))
    parser.add_argument("--ffmpeg", help="Optional FFmpeg executable path.")
    parser.add_argument("--output-dir", type=Path)
    parser.add_argument("--timeout", type=int, default=600)
    args = parser.parse_args()
    if not args.start.is_finite() or args.start < 0:
        parser.error("--start must be a finite, non-negative number.")
    if not args.duration.is_finite() or args.duration <= 0:
        parser.error("--duration must be a finite, positive number.")
    if args.timeout <= 0:
        parser.error("--timeout must be positive.")
    return args


def main() -> int:
    args = parse_args()
    media = args.media.expanduser().resolve()
    if not media.is_file():
        print(f"Media file does not exist: {media}", file=sys.stderr)
        return 2
    output_dir = (
        args.output_dir.expanduser().resolve()
        if args.output_dir
        else Path("artifacts/d3d11va-diagnostics")
        / f"{media.stem}-{args.start}s-{args.duration}s-{args.sample_rate}fps"
    )
    try:
        run_diagnostic(
            media,
            args.start,
            args.duration,
            args.sample_rate,
            output_dir,
            args.ffmpeg,
            args.timeout,
        )
    except Exception as exc:  # noqa: BLE001 -- report any top-level diagnostic failure.
        print(f"D3D11VA DIAGNOSTIC ERROR: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
