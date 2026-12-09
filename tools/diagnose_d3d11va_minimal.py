#!/usr/bin/env python
"""Minimal D3D11VA diagnostic without a split/showinfo observation branch.

This reproduces the production sampler's input seek, D3D11VA setup, -vf
filtering, selection expression, and NUT output. The only filter additions
are inline showinfo taps; no split, extra sink, or parallel frame consumer is
introduced. This tests whether the earlier diagnostic's split branch
contributed to VC-1 hardware-surface exhaustion.

Example:
  python tools/diagnose_d3d11va_minimal.py --media "E:\\Movies\\Deja Vu\\Deja Vu.mkv" --start 2379.0505 --duration 15 --sample-rate 6

Optional follow-up experiment:
  --extra-hw-frames 32

The optional setting is deliberately off by default. Compare the default run
first; only test a larger pool if the minimal baseline still exhausts it.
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

_SHOWINFO = re.compile(
    r"\bn:\s*(?P<n>\d+)\s+pts:\s*(?P<pts>-?\d+|NOPTS)"
    r"\s+pts_time:\s*(?P<pts_time>\S+).*?"
    r"\bfmt:\s*(?P<format>\S+).*?\bs:\s*(?P<size>\d+x\d+)"
)


def dtext(value: Decimal) -> str:
    return format(value, "f")


def parse_showinfo(stderr: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    downloaded: list[dict[str, Any]] = []
    selected: list[dict[str, Any]] = []
    for line in stderr.splitlines():
        if "showinfo" not in line:
            continue
        match = _SHOWINFO.search(line)
        if not match:
            continue
        raw_time = match.group("pts_time")
        try:
            pts_time: str | None = dtext(Decimal(raw_time))
        except InvalidOperation:
            pts_time = None
        record = {
            "n": int(match.group("n")),
            "pts": None if match.group("pts") == "NOPTS" else int(match.group("pts")),
            "pts_time": pts_time or raw_time,
            "format": match.group("format"),
            "size": match.group("size"),
        }
        if "downloaded" in line:
            downloaded.append(record)
        elif "selected" in line:
            selected.append(record)
    return downloaded, selected


def read_nut(path: Path) -> list[dict[str, Any]]:
    frames: list[dict[str, Any]] = []
    with av.open(str(path), mode="r", format="nut") as container:
        if not container.streams.video:
            raise RuntimeError("Output NUT has no video stream.")
        stream = container.streams.video[0]
        for index, frame in enumerate(container.decode(stream)):
            timestamp = None
            if frame.pts is not None and frame.time_base is not None:
                timestamp = (
                    Decimal(frame.pts)
                    * Decimal(frame.time_base.numerator)
                    / Decimal(frame.time_base.denominator)
                )
            frames.append(
                {
                    "index": index,
                    "pts": frame.pts,
                    "time_base": str(frame.time_base) if frame.time_base else None,
                    "timestamp": dtext(timestamp) if timestamp is not None else None,
                    "pixel_format": frame.format.name,
                    "width": frame.width,
                    "height": frame.height,
                }
            )
    return frames


def observed_filter(production_filter: str) -> str:
    """Insert inline observers without introducing another filter branch."""
    if not production_filter.startswith("hwdownload,"):
        raise RuntimeError("Unexpected production filter: missing hwdownload stage.")
    prefix = "hwdownload,"
    remainder = production_filter[len(prefix) :]
    first_comma = remainder.find(",")
    if first_comma < 0:
        raise RuntimeError("Could not locate download format stage.")
    download_format = remainder[:first_comma]
    remainder = remainder[first_comma + 1 :]
    # The select expression is the first filter after format=<download format>.
    if not remainder.startswith("select="):
        raise RuntimeError("Unexpected production filter: select is not after hwdownload.")
    select_end = remainder.find("*lt(t\\,")
    if select_end < 0:
        raise RuntimeError("Could not locate end of production select expression.")
    close = remainder.find(")", select_end)
    if close < 0:
        raise RuntimeError("Could not parse production select expression.")
    selection = remainder[: close + 1]
    tail = remainder[close + 1 :].lstrip(",")
    return f"hwdownload,{download_format},showinfo@downloaded,{selection},showinfo@selected" + (
        f",{tail}" if tail else ""
    )


def run(
    media: Path,
    start: Decimal,
    duration: Decimal,
    rate: int,
    output_dir: Path,
    ffmpeg_override: str | None,
    timeout: int,
    extra_hw_frames: int | None,
) -> dict[str, Any]:
    info = probe_media(media).primary_video
    if info is None:
        raise RuntimeError("Input contains no video stream.")
    with av.open(str(media), mode="r") as reference:
        stream = reference.streams.video[0]
        if stream.time_base is None:
            raise RuntimeError("Source stream has no time base.")
        source_time_base = stream.time_base
        origin = _timeline_origin(reference, stream)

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
        raise RuntimeError("FFmpeg not found; install it or pass --ffmpeg.")

    end = start + duration
    production = _normalization_filter(
        info.pixel_format, info.is_hdr, origin + start, origin + end, rate
    )
    vf = observed_filter(production)

    output_dir.mkdir(parents=True, exist_ok=True)
    nut_path = output_dir / "hardware-minimal.nut"
    log_path = output_dir / "ffmpeg.log"
    report_path = output_dir / "report.json"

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
    if extra_hw_frames is not None:
        command += ["-extra_hw_frames", str(extra_hw_frames)]
    command += [
        "-ss",
        dtext(start),
        "-t",
        dtext(duration),
        "-copyts",
        "-i",
        str(media),
        "-map",
        f"0:{info.index}",
        "-an",
        "-sn",
        "-dn",
        "-vf",
        vf,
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
        raise RuntimeError(f"FFmpeg timed out; partial log: {log_path}") from exc

    stderr = result.stderr or ""
    log_path.write_text(stderr, encoding="utf-8")
    if result.returncode != 0:
        raise RuntimeError(f"FFmpeg failed ({result.returncode}); see {log_path}\n{stderr[-4000:]}")
    if not nut_path.is_file() or nut_path.stat().st_size == 0:
        raise RuntimeError("FFmpeg completed without producing an output NUT.")

    downloaded, selected = parse_showinfo(stderr)
    nut_frames = read_nut(nut_path)
    packet_lines = [
        line for line in stderr.splitlines() if "demuxer ->" in line and "type:video" in line
    ]
    decoder_lines = [
        line for line in stderr.splitlines() if "decoder ->" in line and "type:video" in line
    ]
    surface_errors = sum(
        1 for line in stderr.splitlines() if "Static surface pool size exceeded" in line
    )
    buffer_errors = sum(1 for line in stderr.splitlines() if "get_buffer() failed" in line)
    interval = Decimal(1) / Decimal(rate)
    expected = 0
    target = start
    while target < end:
        expected += 1
        target += interval

    def relative(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
        result_records = []
        for item in records:
            try:
                movie_time = Decimal(str(item["pts_time"])) - origin
            except (InvalidOperation, TypeError):
                movie_time = None
            result_records.append(
                {
                    **item,
                    "movie_relative_seconds": dtext(movie_time) if movie_time is not None else None,
                }
            )
        return result_records

    report = {
        "status": "DIAGNOSTIC_COMPLETE",
        "media": str(media),
        "codec": info.codec,
        "stream_index": info.index,
        "source_pixel_format": info.pixel_format,
        "detected_mode": "hdr" if info.is_hdr else "sdr",
        "ffmpeg": str(ffmpeg),
        "ffmpeg_exit_code": result.returncode,
        "range": {
            "start_movie_seconds": dtext(start),
            "duration_seconds": dtext(duration),
            "end_movie_seconds_exclusive": dtext(end),
            "sample_rate": rate,
            "expected_sample_count": expected,
        },
        "source_timing": {
            "timeline_origin_seconds": dtext(origin),
            "source_time_base": str(source_time_base),
        },
        "experiment": {
            "filter_graph": vf,
            "split_branch": False,
            "extra_hw_frames": extra_hw_frames,
            "description": (
                "Production-style -vf path with inline showinfo taps only; "
                "no split, extra sink, or parallel filter consumer."
            ),
        },
        "counts": {
            "frames_after_hwdownload": len(downloaded),
            "frames_after_select": len(selected),
            "frames_in_nut": len(nut_frames),
            "demuxer_video_packet_debug_lines": len(packet_lines),
            "decoder_video_frame_debug_lines": len(decoder_lines),
            "static_surface_pool_errors": surface_errors,
            "get_buffer_failures": buffer_errors,
        },
        "downloaded_frames": relative(downloaded),
        "selected_frames": relative(selected),
        "nut_frames": nut_frames,
        "checks": {
            "selected_count_matches_expected": len(selected) == expected,
            "nut_count_matches_selected": len(nut_frames) == len(selected),
            "surface_pool_errors_absent": surface_errors == 0,
            "decoder_buffer_failures_absent": buffer_errors == 0,
        },
        "files": {
            "nut": nut_path.name,
            "log": log_path.name,
            "report": report_path.name,
        },
        "notes": [
            "This is a diagnostic, not a production sampler change.",
            "Compare this run with diagnose_d3d11va_timestamps.py on the same range.",
            "If the split diagnostic fails but this one succeeds, the observer branch is implicated.",
            "If this run also exhausts surfaces, investigate D3D11VA pool allocation/lifetime.",
            "Only test --extra-hw-frames after collecting the default minimal baseline.",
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
                "checks": report["checks"],
                "output_directory": str(output_dir),
                "report": str(report_path),
                "ffmpeg_log": str(log_path),
                "nut": str(nut_path),
            },
            indent=2,
        )
    )
    return report


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--media", type=Path, required=True)
    parser.add_argument("--start", type=Decimal, required=True)
    parser.add_argument("--duration", type=Decimal, required=True)
    parser.add_argument("--sample-rate", type=int, default=6, choices=(2, 4, 6, 12))
    parser.add_argument("--ffmpeg")
    parser.add_argument("--output-dir", type=Path)
    parser.add_argument("--timeout", type=int, default=600)
    parser.add_argument(
        "--extra-hw-frames",
        type=int,
        help="Optional FFmpeg decoder option; leave unset for the minimal baseline.",
    )
    args = parser.parse_args()
    if not args.start.is_finite() or args.start < 0:
        parser.error("--start must be finite and non-negative.")
    if not args.duration.is_finite() or args.duration <= 0:
        parser.error("--duration must be finite and positive.")
    if args.timeout <= 0:
        parser.error("--timeout must be positive.")
    if args.extra_hw_frames is not None and args.extra_hw_frames < 0:
        parser.error("--extra-hw-frames must be non-negative.")
    return args


def main() -> int:
    args = parse_args()
    media = args.media.expanduser().resolve()
    if not media.is_file():
        print(f"Media file does not exist: {media}", file=sys.stderr)
        return 2
    suffix = f"{media.stem}-{args.start}s-{args.duration}s-{args.sample_rate}fps-minimal" + (
        f"-extra{args.extra_hw_frames}" if args.extra_hw_frames is not None else ""
    )
    output = (
        args.output_dir.expanduser().resolve()
        if args.output_dir
        else (Path("artifacts/d3d11va-diagnostics") / suffix)
    )
    try:
        run(
            media,
            args.start,
            args.duration,
            args.sample_rate,
            output,
            args.ffmpeg,
            args.timeout,
            args.extra_hw_frames,
        )
    except Exception as exc:  # noqa: BLE001 -- report any top-level diagnostic failure.
        print(f"D3D11VA MINIMAL DIAGNOSTIC ERROR: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    print("\nMINIMAL D3D11VA DIAGNOSTIC COMPLETE — inspect report.json and ffmpeg.log.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
