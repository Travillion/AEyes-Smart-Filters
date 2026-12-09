#!/usr/bin/env python
"""Measure D3D11VA sampling timing over a long range against software decode.

The diagnostic does not modify the production sampler. It records every
source-decoded hardware frame, every selected hardware frame, and a software
reference decode, then compares the first frame at or after each requested
sampling target.

Example (five minutes at 6 samples/second):
  python tools/diagnose_d3d11va_timing.py --media "E:\\Movies\\Jaws\\Jaws.mkv" --start 166.007 --duration 300 --sample-rate 6

For the VC-1 Deja Vu surface-pool experiment:
  python tools/diagnose_d3d11va_timing.py --media "E:\\Movies\\Deja Vu\\Deja Vu.mkv" --start 2379.0505 --duration 300 --sample-rate 6 --extra-hw-frames 32

The report includes frame-by-frame timestamp deltas, affected-frame percentage,
minimum/maximum signed and absolute differences, drift trend, missing samples,
hardware select-filter mismatches, and decoder frame-gap statistics.
"""

from __future__ import annotations

import argparse
import json
from itertools import pairwise
import re
import shutil
import statistics
import subprocess
import sys
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

import av

from aeyes.video.probe import probe_media
from aeyes.video.sampler import _normalization_filter, _timeline_origin

SHOWINFO = re.compile(
    r"\bn:\s*(?P<n>\d+)\s+pts:\s*(?P<pts>-?\d+|NOPTS)"
    r"\s+pts_time:(?P<time>\S+).*?\bfmt:(?P<fmt>\S+)"
    r".*?\bs:(?P<size>\d+x\d+).*?\biskey:(?P<key>\d+)"
    r"\s+type:(?P<pict>\S+)"
)


def dtext(value: Decimal | None) -> str | None:
    return format(value, "f") if value is not None else None


def parse_hardware_frames(
    stderr: str, origin: Decimal, source_time_base: str
) -> tuple[list[dict], list[dict]]:
    downloaded: list[dict] = []
    selected: list[dict] = []
    for line in stderr.splitlines():
        if "showinfo@downloaded" not in line and "showinfo@selected" not in line:
            continue
        match = SHOWINFO.search(line)
        if not match:
            continue
        raw_time = match.group("time")
        pts = None if match.group("pts") == "NOPTS" else int(match.group("pts"))
        tb_num, tb_den = (int(part) for part in source_time_base.split("/"))
        try:
            # showinfo's pts_time is formatted for humans and may be rounded.
            # Integer PTS plus the source stream time base is the authoritative clock.
            absolute = (
                Decimal(pts) * Decimal(tb_num) / Decimal(tb_den)
                if pts is not None
                else Decimal(raw_time)
            )
            relative = absolute - origin
        except InvalidOperation:
            absolute = relative = None
        record = {
            "n": int(match.group("n")),
            "pts": pts,
            "time_base": source_time_base,
            "showinfo_pts_time": raw_time,
            "absolute_pts_seconds": dtext(absolute),
            "movie_seconds": dtext(relative),
            "pixel_format": match.group("fmt"),
            "size": match.group("size"),
            "key_frame": match.group("key") == "1",
            "picture_type": match.group("pict"),
        }
        (downloaded if "showinfo@downloaded" in line else selected).append(record)
    return downloaded, selected


def software_frames(media: Path, start: Decimal, end: Decimal) -> tuple[list[dict], Decimal, str]:
    records: list[dict] = []
    with av.open(str(media), mode="r") as container:
        stream = container.streams.video[0]
        if stream.time_base is None:
            raise RuntimeError("Software reference stream has no time base.")
        origin = _timeline_origin(container, stream)
        stream_time_base = str(stream.time_base)
        tb = Decimal(stream.time_base.numerator) / Decimal(stream.time_base.denominator)
        seek_pts = int((start + origin) / tb)
        if stream.start_time is not None:
            seek_pts = max(seek_pts, stream.start_time)
        container.seek(seek_pts, stream=stream, backward=True, any_frame=False)
        for frame in container.decode(stream):
            if frame.pts is None:
                continue
            frame_tb = frame.time_base or stream.time_base
            absolute = (
                Decimal(frame.pts) * Decimal(frame_tb.numerator) / Decimal(frame_tb.denominator)
            )
            movie_time = absolute - origin
            if movie_time >= end:
                break
            if movie_time < start:
                continue
            records.append(
                {
                    "index": len(records),
                    "pts": frame.pts,
                    "time_base": str(frame_tb),
                    "movie_seconds": dtext(movie_time),
                    "key_frame": bool(frame.key_frame),
                    "picture_type": getattr(frame.pict_type, "name", str(frame.pict_type)),
                }
            )
    return records, origin, stream_time_base


def first_at_or_after(records: list[dict], target: Decimal) -> dict | None:
    # Do not assume decode/log order is presentation order. Select the earliest
    # presentation timestamp satisfying the target.
    candidates = [
        r
        for r in records
        if r.get("movie_seconds") is not None and Decimal(r["movie_seconds"]) >= target
    ]
    return min(candidates, key=lambda r: Decimal(r["movie_seconds"])) if candidates else None


def gap_stats(records: list[dict]) -> dict[str, Any]:
    times = sorted(
        Decimal(x["movie_seconds"]) for x in records if x.get("movie_seconds") is not None
    )
    gaps = [b - a for a, b in pairwise(times)]
    if not gaps:
        return {"gap_count": 0, "min_seconds": None, "max_seconds": None, "mean_seconds": None}
    return {
        "gap_count": len(gaps),
        "min_seconds": dtext(min(gaps)),
        "max_seconds": dtext(max(gaps)),
        "mean_seconds": dtext(sum(gaps) / Decimal(len(gaps))),
        "gaps_over_250ms": sum(g > Decimal("0.250") for g in gaps),
        "gaps_over_500ms": sum(g > Decimal("0.500") for g in gaps),
    }


def summarize_deltas(rows: list[dict]) -> dict[str, Any]:
    deltas = [
        Decimal(r["hardware_minus_software_seconds"])
        for r in rows
        if r["hardware_minus_software_seconds"] is not None
    ]
    if not deltas:
        return {"compared_frames": 0, "affected_frames": 0, "affected_percent": None}
    affected = [x for x in deltas if x != 0]
    signed_min = min(affected) if affected else Decimal(0)
    signed_max = max(affected) if affected else Decimal(0)
    abs_values = [abs(x) for x in affected]
    # Least-squares slope of signed timestamp delta against elapsed movie time.
    points = [
        (
            float(Decimal(r["target_movie_seconds"])),
            float(Decimal(r["hardware_minus_software_seconds"])),
        )
        for r in rows
        if r["hardware_minus_software_seconds"] is not None
    ]
    slope = None
    if len(points) >= 2:
        mean_x = statistics.mean(x for x, _ in points)
        mean_y = statistics.mean(y for _, y in points)
        denom = sum((x - mean_x) ** 2 for x, _ in points)
        if denom:
            slope = sum((x - mean_x) * (y - mean_y) for x, y in points) / denom
    return {
        "compared_frames": len(deltas),
        "affected_frames": len(affected),
        "affected_percent": round(100 * len(affected) / len(deltas), 3),
        "exact_matches": len(deltas) - len(affected),
        "signed_min_seconds": dtext(signed_min),
        "signed_max_seconds": dtext(signed_max),
        "absolute_min_seconds": dtext(min(abs_values)) if abs_values else "0",
        "absolute_max_seconds": dtext(max(abs_values)) if abs_values else "0",
        "mean_absolute_seconds": dtext(sum(abs_values) / Decimal(len(abs_values)))
        if abs_values
        else "0",
        "first_delta_seconds": dtext(deltas[0]),
        "last_delta_seconds": dtext(deltas[-1]),
        "net_delta_change_seconds": dtext(deltas[-1] - deltas[0]),
        "linear_drift_slope_ms_per_minute": round(slope * 60_000, 6) if slope is not None else None,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--media", type=Path, required=True)
    parser.add_argument("--start", type=Decimal, required=True)
    parser.add_argument("--duration", type=Decimal, default=Decimal(300))
    parser.add_argument("--sample-rate", type=int, default=6, choices=(2, 4, 6, 12))
    parser.add_argument("--ffmpeg")
    parser.add_argument("--timeout", type=int, default=3600)
    parser.add_argument("--output-dir", type=Path)
    parser.add_argument("--extra-hw-frames", type=int)
    args = parser.parse_args()

    media = args.media.expanduser().resolve()
    if not media.is_file():
        parser.error(f"Media file does not exist: {media}")
    if (
        not args.start.is_finite()
        or args.start < 0
        or not args.duration.is_finite()
        or args.duration <= 0
    ):
        parser.error("Start must be non-negative and duration must be positive.")
    if args.timeout <= 0:
        parser.error("--timeout must be positive.")
    if args.extra_hw_frames is not None and args.extra_hw_frames < 0:
        parser.error("--extra-hw-frames must be non-negative.")

    info = probe_media(media).primary_video
    if info is None:
        raise RuntimeError("Input contains no video stream.")
    with av.open(str(media), mode="r") as ref:
        stream = ref.streams.video[0]
        origin = _timeline_origin(ref, stream)
        source_tb = str(stream.time_base)

    ffmpeg = args.ffmpeg or shutil.which("ffmpeg")
    if ffmpeg and not Path(ffmpeg).is_file():
        ffmpeg = shutil.which(ffmpeg)
    if not ffmpeg:
        raise RuntimeError("FFmpeg not found.")
    end = args.start + args.duration
    expected_count = int((args.duration * args.sample_rate).__ceil__())
    production_filter = _normalization_filter(
        info.pixel_format, info.is_hdr, origin + args.start, origin + end, args.sample_rate
    )
    if not production_filter.startswith("hwdownload,"):
        raise RuntimeError("Unexpected production filter chain.")
    remainder = production_filter[len("hwdownload,") :]
    comma = remainder.find(",")
    download_format, remainder = remainder[:comma], remainder[comma + 1 :]
    select_end = remainder.find("*lt(t\\,")
    close = remainder.find(")", select_end)
    if select_end < 0 or close < 0:
        raise RuntimeError("Could not isolate production select expression.")
    select_expr = remainder[: close + 1]
    tail = remainder[close + 1 :].lstrip(",")
    observed = (
        f"hwdownload,{download_format},showinfo@downloaded,{select_expr},"
        f"showinfo@selected" + (f",{tail}" if tail else "")
    )

    suffix = (
        f"{media.stem}-{dtext(args.start)}s-{dtext(args.duration)}s-{args.sample_rate}fps-timing"
    )
    if args.extra_hw_frames is not None:
        suffix += f"-extra{args.extra_hw_frames}"
    output = (
        args.output_dir.expanduser().resolve()
        if args.output_dir
        else (Path("artifacts/d3d11va-diagnostics") / suffix)
    )
    output.mkdir(parents=True, exist_ok=True)
    nut_path = output / "hardware-timing.nut"
    log_path = output / "ffmpeg.log"
    report_path = output / "report.json"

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
    ]
    if args.extra_hw_frames is not None:
        command += ["-extra_hw_frames", str(args.extra_hw_frames)]
    command += [
        "-ss",
        dtext(args.start),
        "-t",
        dtext(args.duration),
        "-copyts",
        "-i",
        str(media),
        "-map",
        f"0:{info.index}",
        "-an",
        "-sn",
        "-dn",
        "-vf",
        observed,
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
        "-y",
        str(nut_path),
    ]
    result = subprocess.run(
        command,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=args.timeout,
        check=False,
    )
    stderr = result.stderr or ""
    log_path.write_text(stderr, encoding="utf-8")
    if result.returncode:
        raise RuntimeError(f"FFmpeg failed ({result.returncode}); inspect {log_path}")
    downloaded, selected = parse_hardware_frames(stderr, origin, source_tb)
    software, software_origin, software_tb = software_frames(media, args.start, end)
    if software_origin != origin:
        raise RuntimeError("Software and hardware timeline origins disagree.")

    nut_frames = []
    with av.open(str(nut_path), mode="r", format="nut") as container:
        for i, frame in enumerate(container.decode(video=0)):
            absolute = (
                Decimal(frame.pts)
                * Decimal(frame.time_base.numerator)
                / Decimal(frame.time_base.denominator)
            )
            nut_frames.append(
                {
                    "index": i,
                    "movie_seconds": dtext(absolute - origin),
                    "pts": frame.pts,
                    "time_base": str(frame.time_base),
                }
            )

    rows = []
    for index in range(expected_count):
        target = args.start + Decimal(index) / Decimal(args.sample_rate)
        sw = first_at_or_after(software, target)
        hw = first_at_or_after(downloaded, target)
        chosen = selected[index] if index < len(selected) else None
        delta = (
            Decimal(hw["movie_seconds"]) - Decimal(sw["movie_seconds"])
            if sw is not None and hw is not None
            else None
        )
        select_delta = (
            Decimal(chosen["movie_seconds"]) - Decimal(hw["movie_seconds"])
            if chosen is not None and hw is not None
            else None
        )
        rows.append(
            {
                "sample_index": index,
                "target_movie_seconds": dtext(target),
                "software_frame": sw,
                "hardware_first_at_or_after": hw,
                "hardware_selected_by_filter": chosen,
                "hardware_minus_software_seconds": dtext(delta),
                "hardware_selection_minus_expected_seconds": dtext(select_delta),
                "hardware_selected_matches_first_at_or_after": (
                    chosen is not None
                    and hw is not None
                    and Decimal(chosen["movie_seconds"]) == Decimal(hw["movie_seconds"])
                ),
            }
        )

    valid = [r for r in rows if r["hardware_minus_software_seconds"] is not None]
    missing_sw = sum(r["software_frame"] is None for r in rows)
    missing_hw = sum(r["hardware_first_at_or_after"] is None for r in rows)
    missing_selected = sum(r["hardware_selected_by_filter"] is None for r in rows)
    selection_mismatches = sum(not r["hardware_selected_matches_first_at_or_after"] for r in rows)
    delta_summary = summarize_deltas(valid)
    report = {
        "status": "DIAGNOSTIC_COMPLETE",
        "media": str(media),
        "codec": info.codec,
        "stream_index": info.index,
        "detected_mode": "hdr" if info.is_hdr else "sdr",
        "experiment": {"extra_hw_frames": args.extra_hw_frames},
        "range": {
            "start_movie_seconds": dtext(args.start),
            "duration_seconds": dtext(args.duration),
            "end_movie_seconds_exclusive": dtext(end),
            "sample_rate": args.sample_rate,
            "expected_sample_count": expected_count,
        },
        "source_timing": {
            "timeline_origin_seconds": dtext(origin),
            "source_time_base": source_tb,
            "software_reference_time_base": software_tb,
            "hardware_timestamp_method": "integer showinfo PTS multiplied by source stream time base; pts_time retained for diagnostics only",
        },
        "counts": {
            "software_decoded_frames_in_range": len(software),
            "hardware_frames_after_hwdownload": len(downloaded),
            "hardware_selected_frames": len(selected),
            "hardware_nut_frames": len(nut_frames),
            "missing_software_targets": missing_sw,
            "missing_hardware_targets": missing_hw,
            "missing_hardware_selected_targets": missing_selected,
            "hardware_selection_mismatches": selection_mismatches,
        },
        "software_vs_hardware": delta_summary,
        "frame_gap_statistics": {
            "software": gap_stats(software),
            "hardware_downloaded": gap_stats(downloaded),
            "hardware_selected": gap_stats(selected),
        },
        "hardware_decoder_errors": {
            "surface_pool_exceeded_lines": stderr.count("Static surface pool size exceeded"),
            "get_buffer_failed_lines": stderr.count("get_buffer() failed"),
            "decoder_buffer_error_lines": stderr.count("Failed to submit packet to decoder"),
        },
        "target_comparison": rows,
        "hardware_downloaded_frames": downloaded,
        "hardware_selected_frames": selected,
        "hardware_nut_frames": nut_frames,
        "checks": {
            "software_reference_covers_all_targets": missing_sw == 0,
            "hardware_selected_count_matches_expected": len(selected) == expected_count,
            "nut_count_matches_selected": len(nut_frames) == len(selected),
            "all_targets_have_software_and_hardware_candidates": missing_sw == 0
            and missing_hw == 0,
            "hardware_selection_matches_first_at_or_after_for_all_targets": selection_mismatches
            == 0,
        },
        "files": {"ffmpeg_log": log_path.name, "nut": nut_path.name, "report": report_path.name},
    }
    report_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(
        json.dumps(
            {
                "status": report["status"],
                "media": str(media),
                "range": report["range"],
                "counts": report["counts"],
                "software_vs_hardware": delta_summary,
                "frame_gap_statistics": report["frame_gap_statistics"],
                "hardware_decoder_errors": report["hardware_decoder_errors"],
                "checks": report["checks"],
                "output_directory": str(output),
                "report": str(report_path),
                "ffmpeg_log": str(log_path),
            },
            indent=2,
        )
    )
    print("\nD3D11VA TIMING DIAGNOSTIC COMPLETE — inspect report.json and ffmpeg.log.")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:  # noqa: BLE001 -- report any top-level diagnostic failure.
        print(f"D3D11VA TIMING DIAGNOSTIC ERROR: {type(exc).__name__}: {exc}", file=sys.stderr)
        raise SystemExit(1)
