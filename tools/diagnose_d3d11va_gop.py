#!/usr/bin/env python
"""Compare D3D11VA and software frame cadence, including GOP/keyframe metadata.

This is an isolated diagnostic. It does not modify the production sampler.

Example:
  python tools/diagnose_d3d11va_gop.py --media "E:\\Movies\\Jaws\\Jaws.mkv" --start 166.007 --duration 15 --sample-rate 6
"""

from __future__ import annotations

import argparse
import json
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

SHOWINFO = re.compile(
    r"\bn:\s*(?P<n>\d+)\s+pts:\s*(?P<pts>-?\d+|NOPTS)"
    r"\s+pts_time:(?P<time>\S+).*?\bfmt:(?P<fmt>\S+)"
    r".*?\bs:(?P<size>\d+x\d+).*?\biskey:(?P<key>\d+)"
    r"\s+type:(?P<pict>\S+)"
)


def dec(value: Decimal) -> str:
    return format(value, "f")


def frame_kind(value: Any) -> str:
    return getattr(value, "name", str(value))


def parse_hardware_frames(
    stderr: str, origin: Decimal
) -> tuple[list[dict], list[dict], list[dict]]:
    decoded: list[dict] = []
    downloaded: list[dict] = []
    selected: list[dict] = []
    for line in stderr.splitlines():
        if not any(
            marker in line
            for marker in ("showinfo@decoded", "showinfo@downloaded", "showinfo@selected")
        ):
            continue
        match = SHOWINFO.search(line)
        if not match:
            continue
        raw_time = match.group("time")
        try:
            absolute = Decimal(raw_time)
            relative = absolute - origin
        except InvalidOperation:
            absolute = relative = None
        item = {
            "n": int(match.group("n")),
            "pts": None if match.group("pts") == "NOPTS" else int(match.group("pts")),
            "absolute_pts_seconds": dec(absolute) if absolute is not None else raw_time,
            "movie_seconds": dec(relative) if relative is not None else None,
            "pixel_format": match.group("fmt"),
            "size": match.group("size"),
            "key_frame": match.group("key") == "1",
            "picture_type": match.group("pict"),
        }
        if "showinfo@decoded" in line:
            decoded.append(item)
        elif "showinfo@downloaded" in line:
            downloaded.append(item)
        elif "showinfo@selected" in line:
            selected.append(item)
    return decoded, downloaded, selected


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
            records.append(
                {
                    "index": len(records),
                    "pts": frame.pts,
                    "time_base": str(frame_tb),
                    "movie_seconds": dec(movie_time),
                    "key_frame": bool(frame.key_frame),
                    "picture_type": frame_kind(frame.pict_type),
                }
            )
    return records, origin, stream_time_base


# FFmpeg evaluates the select expression using double-precision arithmetic.
# Schedule targets are exact Fractions/Decimals and can carry tiny representation
# tails (for example 173.507000...0015). Treat timestamps within 1 microsecond
# of the target as equal so the diagnostic compares the same practical boundary.
TIMESTAMP_TOLERANCE_SECONDS = Decimal("0.000001")


def first_at_or_after(
    records: list[dict],
    target: Decimal,
    tolerance: Decimal = TIMESTAMP_TOLERANCE_SECONDS,
) -> dict | None:
    for record in records:
        value = record.get("movie_seconds")
        if value is not None and Decimal(value) >= target - tolerance:
            return record
    return None


def build_target_comparison(
    start: Decimal,
    end: Decimal,
    rate: int,
    software: list[dict],
    decoded: list[dict],
    selected: list[dict],
) -> list[dict]:
    interval = Decimal(1) / Decimal(rate)
    rows = []
    target = start
    index = 0
    while target < end:
        sw = first_at_or_after(software, target)
        hw = first_at_or_after(decoded, target)
        chosen = selected[index] if index < len(selected) else None
        rows.append(
            {
                "sample_index": index,
                "target_movie_seconds": dec(target),
                "software_first_at_or_after": sw,
                "hardware_decoded_first_at_or_after": hw,
                "hardware_selected": chosen,
                "selected_matches_decoded_hardware_first_at_or_after": (
                    chosen is not None
                    and hw is not None
                    and chosen["movie_seconds"] == hw["movie_seconds"]
                ),
                "selected_matches_software_first_at_or_after": (
                    chosen is not None
                    and sw is not None
                    and chosen["movie_seconds"] == sw["movie_seconds"]
                ),
            }
        )
        target += interval
        index += 1
    return rows


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--media", type=Path, required=True)
    parser.add_argument("--start", type=Decimal, required=True)
    parser.add_argument("--duration", type=Decimal, required=True)
    parser.add_argument("--sample-rate", type=int, default=6, choices=(2, 4, 6, 12))
    parser.add_argument("--ffmpeg")
    parser.add_argument("--timeout", type=int, default=600)
    parser.add_argument("--output-dir", type=Path)
    parser.add_argument(
        "--extra-hw-frames",
        type=int,
        help="Optional D3D11VA decoder surface-pool increase; use 32 for the Deja Vu comparison.",
    )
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
    production_filter = _normalization_filter(
        info.pixel_format, info.is_hdr, origin + args.start, origin + end, args.sample_rate
    )
    download_marker = ",hwdownload,"
    download_index = production_filter.find(download_marker)
    if download_index < 0:
        raise RuntimeError("Could not locate hwdownload in the production filter chain.")
    select_expr = production_filter[:download_index]
    remainder = production_filter[download_index + len(download_marker) :]
    comma = remainder.find(",")
    if comma < 0:
        raise RuntimeError("Could not identify the hardware download pixel format.")
    download_format, tail = remainder[:comma], remainder[comma + 1 :]
    # Observe the complete hardware-decoded sequence before selection, then
    # the selected hardware surfaces, then the frames actually downloaded.
    # This keeps the GOP reference independent of the selection under test.
    observed = (
        f"showinfo@decoded,{select_expr},showinfo@selected,"
        f"hwdownload,{download_format},showinfo@downloaded" + (f",{tail}" if tail else "")
    )

    output = (
        args.output_dir.expanduser().resolve()
        if args.output_dir
        else (
            Path("artifacts/d3d11va-diagnostics")
            / (
                f"{media.stem}-{dec(args.start)}s-{dec(args.duration)}s-{args.sample_rate}fps-gop"
                + (f"-extra{args.extra_hw_frames}" if args.extra_hw_frames is not None else "")
            )
        )
    )
    output.mkdir(parents=True, exist_ok=True)
    nut_path = output / "hardware-gop.nut"
    log_path = output / "ffmpeg.log"
    report_path = output / "report.json"

    command = [
        str(ffmpeg),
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
    ]
    if args.extra_hw_frames is not None:
        command += ["-extra_hw_frames", str(args.extra_hw_frames)]
    command += [
        "-ss",
        dec(args.start),
        "-t",
        dec(args.duration),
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
    decoded, downloaded, selected = parse_hardware_frames(stderr, origin)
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
                    "movie_seconds": dec(absolute - origin),
                    "pts": frame.pts,
                    "time_base": str(frame.time_base),
                }
            )

    targets = build_target_comparison(
        args.start, end, args.sample_rate, software, decoded, selected
    )
    report = {
        "status": "DIAGNOSTIC_COMPLETE",
        "media": str(media),
        "codec": info.codec,
        "stream_index": info.index,
        "detected_mode": "hdr" if info.is_hdr else "sdr",
        "experiment": {"extra_hw_frames": args.extra_hw_frames},
        "range": {
            "start_movie_seconds": dec(args.start),
            "end_movie_seconds_exclusive": dec(end),
            "sample_rate": args.sample_rate,
            "expected_sample_count": len(targets),
        },
        "source_timing": {
            "timeline_origin_seconds": dec(origin),
            "source_time_base": source_tb,
            "software_reference_time_base": software_tb,
        },
        "counts": {
            "software_decoded_frames": len(software),
            "hardware_decoded_frames_before_selection": len(decoded),
            "hardware_frames_after_hwdownload": len(downloaded),
            "hardware_selected_frames": len(selected),
            "hardware_nut_frames": len(nut_frames),
            "hardware_keyframes_decoded": sum(x["key_frame"] for x in decoded),
            "hardware_keyframes_downloaded": sum(x["key_frame"] for x in downloaded),
            "hardware_keyframes_selected": sum(x["key_frame"] for x in selected),
            "software_keyframes": sum(x["key_frame"] for x in software),
        },
        "software_frames": software,
        "hardware_decoded_frames": decoded,
        "hardware_downloaded_frames": downloaded,
        "hardware_selected_frames": selected,
        "hardware_nut_frames": nut_frames,
        "target_comparison": targets,
        "checks": {
            "selected_count_matches_expected": len(selected) == len(targets),
            "nut_count_matches_selected": len(nut_frames) == len(selected),
            "selected_matches_first_decoded_hardware_frame_at_or_after_each_target": all(
                row["selected_matches_decoded_hardware_first_at_or_after"]
                for row in targets
                if row["hardware_selected"] is not None
            ),
            "selected_matches_software_first_at_or_after_each_target": all(
                row["selected_matches_software_first_at_or_after"] for row in targets
            ),
        },
        "interpretation_guide": [
            "If hardware-selected frames are almost all keyframes while software-selected frames are not, investigate GOP/keyframe handling.",
            "The decoded hardware reference is captured before the select filter; it is independent of the selected-frame sequence.",
            "The production filter selects on D3D11VA surfaces before hwdownload; selected and downloaded frame counts should therefore match.",
            "Target matching allows a 1-microsecond tolerance to account for FFmpeg double-precision evaluation of exact schedule boundaries.",
            "Compare hardware-selected timestamps with the software first-frame-at-or-after timestamps to validate source-frame identity at each target.",
            "If selected timestamps are correct but NUT timestamps differ, investigate encoder/mux timestamp handling.",
            "If selected timestamps are correct but NUT timestamps differ, investigate encoder/mux timestamp handling.",
            "Picture types I/P/B and key_frame flags are recorded separately; an I picture is not automatically equivalent to every random-access point.",
        ],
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
                "checks": report["checks"],
                "output_directory": str(output),
                "report": str(report_path),
                "ffmpeg_log": str(log_path),
            },
            indent=2,
        )
    )
    print("\nGOP DIAGNOSTIC COMPLETE — inspect report.json and ffmpeg.log.")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:  # noqa: BLE001 -- report any top-level diagnostic failure.
        print(f"D3D11VA GOP DIAGNOSTIC ERROR: {type(exc).__name__}: {exc}", file=sys.stderr)
        raise SystemExit(1)
