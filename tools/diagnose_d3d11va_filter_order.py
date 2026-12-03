#!/usr/bin/env python
"""Compare D3D11VA frame-selection and download filter ordering.

Diagnostic only: this script does not modify the production sampler. It runs
four filter graphs against each built-in clip:

  B  download every decoded frame, then discard output (current ordering)
  C  select on D3D11 frames, then download selected frames
  D  download every decoded frame, then select (current raw ordering)
  F  current download -> select -> production SDR/HDR normalization
  E  candidate select -> download -> production SDR/HDR normalization

B/C isolate the download/selection portion. E/F provide the correctness gate:
selected PTS and exact normalized RGB frame hashes must match.

Examples (PowerShell, repository root, active .venv):
  python tools/diagnose_d3d11va_filter_order.py --case ant-man --case jaws
  python tools/diagnose_d3d11va_filter_order.py --case ant-man --case jaws --runs 3 --warmups 1
  python tools/diagnose_d3d11va_filter_order.py --case jaws --output-dir artifacts/d3d11va-filter-order/jaws

The diagnostic uses the production Intel D3D11VA device selection
(vendor_id=0x8086), decoder options, timeline origin, and normalization chain.
Record the actual adapter/driver used on the test machine separately.
"""
from __future__ import annotations

import argparse
from decimal import Decimal
from fractions import Fraction
import hashlib
import json
import platform
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import time
import traceback

import av

from aeyes.video.probe import probe_media
from aeyes.video.sampler import (
    _d3d11va_decoder_options,
    _normalization_filter,
    _timeline_origin,
)
from aeyes.video.timestamps import TimeRange


CASES = {
    "ant-man": {
        "media": r"E:\Movies\Ant-Man\Marvel's Ant-Man - Lossless.mkv",
        "start": Decimal("166.007"),
        "duration": Decimal("15"),
        "sample_rate": 6,
    },
    "jaws": {
        "media": r"E:\Movies\Jaws\Jaws.mkv",
        "start": Decimal("166.007"),
        "duration": Decimal("15"),
        "sample_rate": 6,
    },
}

SHOWINFO_PATTERN = re.compile(
    r"showinfo@([A-Za-z0-9_]+).*?\bn:\s*(\d+).*?\bpts:\s*(-?\d+).*?"
    r"\bpts_time:\s*([-+0-9.eE]+)"
)


def command_output(command: list[str]) -> str | None:
    try:
        result = subprocess.run(
            command, capture_output=True, text=True, check=False,
            encoding="utf-8", errors="replace",
        )
        return result.stdout.strip() or result.stderr.strip()
    except (OSError, subprocess.SubprocessError):
        return None


def parse_showinfo(stderr: str) -> dict[str, list[dict]]:
    stages: dict[str, list[dict]] = {}
    for line in stderr.splitlines():
        match = SHOWINFO_PATTERN.search(line)
        if not match:
            continue
        stage, number, pts, pts_time = match.groups()
        stages.setdefault(stage, []).append({
            "index": int(number),
            "pts": int(pts),
            "pts_time": pts_time,
        })
    return stages


def read_normalized_output(path: Path) -> dict:
    frames = []
    with av.open(str(path), mode="r", format="nut") as container:
        if not container.streams.video:
            raise RuntimeError("Normalized output contains no video stream.")
        stream = container.streams.video[0]
        for index, frame in enumerate(container.decode(stream)):
            if frame.pts is None or frame.time_base is None:
                raise RuntimeError(f"Normalized frame {index} has no PTS/time base.")
            image = frame.to_ndarray(format="rgb24")
            pts_seconds = Fraction(frame.pts) * Fraction(frame.time_base)
            frames.append({
                "index": index,
                "pts": frame.pts,
                "time_base": str(frame.time_base),
                "pts_seconds": (
                    str(Decimal(pts_seconds.numerator) / Decimal(pts_seconds.denominator))
                ),
                "width": frame.width,
                "height": frame.height,
                "rgb_sha256": hashlib.sha256(image.tobytes()).hexdigest(),
            })
    return {"frame_count": len(frames), "frames": frames}


def build_graphs(
    production_filter: str,
    download_format: str,
    selection: str,
) -> dict[str, dict]:
    prefix = f"hwdownload,format={download_format},"
    if not production_filter.startswith(prefix):
        raise RuntimeError(
            "Production normalization filter no longer starts with the expected "
            "hwdownload/format prefix; update this diagnostic deliberately."
        )
    marker = f",{selection},"
    if marker not in production_filter:
        raise RuntimeError(
            "Could not locate the production selection expression in the "
            "normalization filter; update this diagnostic deliberately."
        )
    _, tail = production_filter.split(marker, 1)

    # B and C intentionally stop before color conversion. The null output
    # consumes software frames, allowing the download/selection stage to be
    # timed without paying for RGB normalization or writing a video file.
    current_download_all = (
        f"hwdownload,format={download_format},showinfo@downloaded"
    )
    candidate_select_then_download = (
        f"{selection},hwdownload,format={download_format},"
        "showinfo@selected_downloaded"
    )
    current_download_then_select = (
        f"hwdownload,format={download_format},showinfo@downloaded,"
        f"{selection},showinfo@selected"
    )

    # F is the current production order. E changes only the position of select.
    current_normalized = production_filter.replace(
        prefix, prefix + "showinfo@downloaded,", 1
    ).replace(
        marker, f",{selection},showinfo@selected,", 1
    )
    # The production filter has the shape:
    # hwdownload,format=FMT,SELECT,COLOR,METADATA
    # Move only SELECT; preserve COLOR and METADATA verbatim.
    candidate_normalized = (
        f"{selection},hwdownload,format={download_format},"
        f"showinfo@selected_downloaded,{tail}"
    )
    candidate_normalized = candidate_normalized.replace(
        ",sidedata=", ",showinfo@normalized,sidedata=", 1
    ) if ",sidedata=" in candidate_normalized else (
        candidate_normalized + ",showinfo@normalized"
    )
    current_normalized += ",showinfo@normalized"

    return {
        "B": {
            "description": "download every decoded frame; no selection/normalization",
            "filter": current_download_all,
            "output": "null",
        },
        "C": {
            "description": "select on hardware frames, then download selected frames",
            "filter": candidate_select_then_download,
            "output": "null",
        },
        "D": {
            "description": "download every decoded frame, then select",
            "filter": current_download_then_select,
            "output": "null",
        },
        "F": {
            "description": "current production order: download, select, normalize",
            "filter": current_normalized,
            "output": "nut",
        },
        "E": {
            "description": "candidate order: select, download, normalize",
            "filter": candidate_normalized,
            "output": "nut",
        },
    }


def run_graph(
    *,
    ffmpeg: str,
    source: Path,
    stream_index: int,
    codec: str | None,
    time_range: TimeRange,
    graph: dict,
    output_dir: Path,
    label: str,
    run_number: int,
    origin: Decimal,
) -> dict:
    log_path = output_dir / f"{label}-run-{run_number:02d}.log"
    output_path = None
    temporary = None

    command = [
        ffmpeg,
        "-hide_banner", "-loglevel", "info", "-nostdin",
        "-benchmark",
        "-init_hw_device", "d3d11va=igpu:,vendor_id=0x8086",
        "-filter_hw_device", "igpu",
        "-hwaccel", "d3d11va",
        "-hwaccel_output_format", "d3d11",
        *_d3d11va_decoder_options(codec),
        "-ss", str(time_range.start),
        "-t", str(time_range.end - time_range.start),
        "-copyts", "-i", str(source),
        "-map", f"0:{stream_index}",
        "-an", "-sn", "-dn",
        "-vf", graph["filter"],
        "-fps_mode", "passthrough",
    ]

    if graph["output"] == "nut":
        temporary = tempfile.TemporaryDirectory(prefix="aeyes-filter-order-")
        output_path = Path(temporary.name) / "normalized.nut"
        command += [
            "-enc_time_base:v", "demux",
            "-c:v", "ffv1", "-level", "3", "-pix_fmt", "rgb24",
            "-f", "nut", "-y", str(output_path),
        ]
    else:
        command += ["-f", "null", "NUL"]

    started = time.perf_counter()
    try:
        result = subprocess.run(
            command, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, check=False
        )
        ffmpeg_elapsed = time.perf_counter() - started
        stderr = result.stderr.decode("utf-8", errors="replace")
        log_path.write_text(stderr, encoding="utf-8")
        if result.returncode:
            return {
                "status": "ERROR",
                "return_code": result.returncode,
                "ffmpeg_elapsed_seconds": round(ffmpeg_elapsed, 4),
                "error_tail": stderr[-10000:],
                "log": str(log_path),
                "command": command,
            }

        stages = parse_showinfo(stderr)
        output = None
        readback_elapsed = 0.0
        if output_path is not None:
            read_started = time.perf_counter()
            output = read_normalized_output(output_path)
            readback_elapsed = time.perf_counter() - read_started

        return {
            "status": "PASS",
            "ffmpeg_elapsed_seconds": round(ffmpeg_elapsed, 4),
            "readback_elapsed_seconds": round(readback_elapsed, 4),
            "stages": stages,
            "stage_counts": {name: len(rows) for name, rows in stages.items()},
            "output": output,
            "log": str(log_path),
            "command": command,
            "benchmark_lines": [
                line.strip() for line in stderr.splitlines()
                if "bench:" in line or "speed=" in line
            ],
        }
    except Exception as exc:
        return {
            "status": "ERROR",
            "error_type": type(exc).__name__,
            "error": str(exc),
            "traceback": traceback.format_exc(),
            "log": str(log_path),
            "command": command,
        }
    finally:
        if temporary is not None:
            temporary.cleanup()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--case", action="append", choices=tuple(CASES), required=True,
        help="Built-in clip; repeat to run multiple cases.",
    )
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument("--warmups", type=int, default=1)
    parser.add_argument(
        "--output-dir", type=Path,
        default=Path("artifacts/d3d11va-filter-order"),
    )
    args = parser.parse_args()

    if args.runs < 1 or args.warmups < 0:
        parser.error("--runs must be >= 1 and --warmups must be >= 0")

    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise SystemExit("FFmpeg was not found on PATH.")

    root = args.output_dir.expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)
    reports = []
    overall_pass = True

    for case_name in args.case:
        config = CASES[case_name]
        source = Path(config["media"]).expanduser().resolve()
        case_dir = root / case_name
        case_dir.mkdir(parents=True, exist_ok=True)
        if not source.is_file():
            report = {
                "case": case_name, "status": "INPUT_ERROR",
                "media": str(source), "error": "Media file does not exist.",
            }
            (case_dir / "report.json").write_text(
                json.dumps(report, indent=2), encoding="utf-8"
            )
            reports.append(report)
            overall_pass = False
            continue

        info = probe_media(source).primary_video
        if info is None:
            report = {
                "case": case_name, "status": "INPUT_ERROR",
                "media": str(source), "error": "No primary video stream found.",
            }
            (case_dir / "report.json").write_text(
                json.dumps(report, indent=2), encoding="utf-8"
            )
            reports.append(report)
            overall_pass = False
            continue

        with av.open(str(source), mode="r") as container:
            stream = container.streams.video[0]
            if not stream.time_base:
                raise SystemExit(f"{case_name}: source stream has no time base.")
            source_time_base = Fraction(stream.time_base)
            origin = _timeline_origin(container, stream)

        time_range = TimeRange(
            config["start"], config["start"] + config["duration"]
        )
        absolute_start = origin + time_range.start
        absolute_end = origin + time_range.end
        rate = config["sample_rate"]
        production_filter = _normalization_filter(
            info.pixel_format, info.is_hdr, absolute_start, absolute_end, rate
        )
        source_format = (info.pixel_format or "").lower()
        download_format = (
            "p010le" if "10" in source_format or "12" in source_format else "nv12"
        )
        interval = Decimal(1) / Decimal(rate)
        selection = (
            f"select=gte(t\\,{absolute_start}+selected_n*{interval})"
            f"*lt(t\\,{absolute_end})"
        )
        graphs = build_graphs(production_filter, download_format, selection)

        expected_count = 0
        target = time_range.start
        while target < time_range.end:
            expected_count += 1
            target += interval

        # Alternate graph order to reduce systematic cache/order bias.
        schedule = ["B", "C", "D", "F", "E"]
        run_results: dict[str, list[dict]] = {name: [] for name in graphs}
        warmup_results: dict[str, list[dict]] = {name: [] for name in graphs}

        for warmup_index in range(args.warmups):
            order = schedule if warmup_index % 2 == 0 else list(reversed(schedule))
            for name in order:
                result = run_graph(
                    ffmpeg=ffmpeg, source=source, stream_index=info.index,
                    codec=info.codec, time_range=time_range, graph=graphs[name],
                    output_dir=case_dir, label=f"{name}-warmup",
                    run_number=warmup_index + 1, origin=origin,
                )
                warmup_results[name].append(result)

        for run_index in range(args.runs):
            order = schedule if run_index % 2 == 0 else list(reversed(schedule))
            for name in order:
                result = run_graph(
                    ffmpeg=ffmpeg, source=source, stream_index=info.index,
                    codec=info.codec, time_range=time_range, graph=graphs[name],
                    output_dir=case_dir, label=name, run_number=run_index + 1,
                    origin=origin,
                )
                run_results[name].append(result)

        def successful(name: str) -> list[dict]:
            return [row for row in run_results[name] if row.get("status") == "PASS"]

        def median_time(name: str, field: str) -> float | None:
            values = [row[field] for row in successful(name) if field in row]
            if not values:
                return None
            values.sort()
            middle = len(values) // 2
            if len(values) % 2:
                return values[middle]
            return (values[middle - 1] + values[middle]) / 2

        def normalized_signatures(name: str) -> list[list[dict]]:
            return [
                row["output"]["frames"]
                for row in successful(name)
                if row.get("output") is not None
            ]

        current_signatures = normalized_signatures("F")
        candidate_signatures = normalized_signatures("E")
        def stage_pts(name: str, stage: str) -> list[list[int]]:
            return [
                [row["pts"] for row in result.get("stages", {}).get(stage, [])]
                for result in successful(name)
            ]

        b_download_counts = [
            len(result.get("stages", {}).get("downloaded", []))
            for result in successful("B")
        ]
        c_selected_counts = [
            len(result.get("stages", {}).get("selected_downloaded", []))
            for result in successful("C")
        ]
        d_selected_counts = [
            len(result.get("stages", {}).get("selected", []))
            for result in successful("D")
        ]
        f_selected_counts = [
            len(result.get("stages", {}).get("selected", []))
            for result in successful("F")
        ]
        e_selected_counts = [
            len(result.get("stages", {}).get("selected_downloaded", []))
            for result in successful("E")
        ]
        correctness = {
            "all_five_graphs_all_runs_pass": all(
                len(successful(name)) == args.runs for name in graphs
            ),
            "current_download_observes_more_frames_than_selected": (
                len(b_download_counts) == args.runs
                and all(count > expected_count for count in b_download_counts)
            ),
            "candidate_pre_download_selection_count_matches_expected": (
                len(c_selected_counts) == args.runs
                and all(count == expected_count for count in c_selected_counts)
            ),
            "current_raw_post_download_selection_count_matches_expected": (
                len(d_selected_counts) == args.runs
                and all(count == expected_count for count in d_selected_counts)
            ),
            "current_post_download_selection_count_matches_expected": (
                len(f_selected_counts) == args.runs
                and all(count == expected_count for count in f_selected_counts)
            ),
            "candidate_normalized_selection_count_matches_expected": (
                len(e_selected_counts) == args.runs
                and all(count == expected_count for count in e_selected_counts)
            ),
            "current_and_candidate_raw_selected_pts_match": (
                len(stage_pts("D", "selected")) == args.runs
                and len(stage_pts("C", "selected_downloaded")) == args.runs
                and all(
                    left == right
                    for left, right in zip(
                        stage_pts("D", "selected"),
                        stage_pts("C", "selected_downloaded"),
                    )
                )
            ),
            "candidate_unnormalized_and_normalized_pts_match": (
                len(stage_pts("C", "selected_downloaded")) == args.runs
                and len(stage_pts("E", "selected_downloaded")) == args.runs
                and all(
                    left == right
                    for left, right in zip(
                        stage_pts("C", "selected_downloaded"),
                        stage_pts("E", "selected_downloaded"),
                    )
                )
            ),
            "current_and_candidate_selected_pts_match": (
                len(stage_pts("F", "selected")) == args.runs
                and len(stage_pts("E", "selected_downloaded")) == args.runs
                and all(
                    left == right
                    for left, right in zip(
                        stage_pts("F", "selected"),
                        stage_pts("E", "selected_downloaded"),
                    )
                )
            ),
            "current_frame_count_matches_expected": bool(current_signatures) and all(
                len(frames) == expected_count for frames in current_signatures
            ),
            "candidate_frame_count_matches_expected": bool(candidate_signatures) and all(
                len(frames) == expected_count for frames in candidate_signatures
            ),
            "current_and_candidate_pts_match": (
                bool(current_signatures) and bool(candidate_signatures)
                and all(
                    [f["pts_seconds"] for f in current] ==
                    [f["pts_seconds"] for f in candidate]
                    for current in current_signatures
                    for candidate in candidate_signatures
                )
            ),
            "current_and_candidate_rgb_hashes_match": (
                bool(current_signatures) and bool(candidate_signatures)
                and all(
                    [f["rgb_sha256"] for f in current] ==
                    [f["rgb_sha256"] for f in candidate]
                    for current in current_signatures
                    for candidate in candidate_signatures
                )
            ),
        }
        status = (
            "PASS"
            if all(correctness.values())
            else "DIFFERENCE_OR_ERROR"
        )
        if status != "PASS":
            overall_pass = False

        report = {
            "status": status,
            "case": case_name,
            "media": str(source),
            "environment": {
                "platform": platform.platform(),
                "python": platform.python_version(),
                "pyav": av.__version__,
                "ffmpeg_version": command_output([ffmpeg, "-version"]),
                "ffprobe_version": command_output(
                    [shutil.which("ffprobe") or "ffprobe", "-version"]
                ),
                "decode_device": "D3D11VA vendor_id=0x8086 (Intel)",
                "nvidia_smi": command_output(["nvidia-smi"]),
            },
            "video": {
                "codec": info.codec,
                "stream_index": info.index,
                "pixel_format": info.pixel_format,
                "width": info.width,
                "height": info.height,
                "is_hdr": info.is_hdr,
                "color_transfer": getattr(info, "color_transfer", None),
                "source_time_base": str(source_time_base),
                "timeline_origin_seconds": str(origin),
                "download_format": download_format,
            },
            "range": {
                "start_movie_seconds": str(time_range.start),
                "end_movie_seconds_exclusive": str(time_range.end),
                "duration_seconds": str(config["duration"]),
                "sample_rate": rate,
                "expected_selected_frames": expected_count,
            },
            "graphs": {
                name: {
                    "description": graph["description"],
                    "filter": graph["filter"],
                    "output": graph["output"],
                }
                for name, graph in graphs.items()
            },
            "timing_medians_seconds": {
                name: {
                    "ffmpeg": median_time(name, "ffmpeg_elapsed_seconds"),
                    "readback": median_time(name, "readback_elapsed_seconds"),
                }
                for name in graphs
            },
            "warmups": warmup_results,
            "runs": run_results,
            "correctness": correctness,
            "interpretation": [
                "B vs C compares full decoded-frame download with selection before download; neither removes inter-frame decode dependencies.",
                "F vs E is the production correctness comparison and includes the exact production SDR/HDR normalization chain.",
                "A candidate graph failure is a real compatibility result; do not force an implicit conversion into the graph.",
                "Timing includes FFmpeg startup and input seeking; compare medians from the same machine and source.",
                "RGB hashes are exact. A mismatch blocks adoption and requires separate visual/numeric investigation.",
                "The script reports the Intel D3D11VA device configured by production; nvidia-smi does not identify Intel decode activity.",
            ],
        }
        report_path = case_dir / "report.json"
        report_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
        summary = {
            "case": case_name,
            "status": status,
            "codec": info.codec,
            "is_hdr": info.is_hdr,
            "expected_frames": expected_count,
            "timing_medians_seconds": report["timing_medians_seconds"],
            "correctness": correctness,
            "report": str(report_path),
        }
        reports.append(summary)
        print(json.dumps(summary, indent=2))

    combined = {"status": "PASS" if overall_pass else "DIFFERENCE_OR_ERROR", "cases": reports}
    combined_path = root / "summary.json"
    combined_path.write_text(json.dumps(combined, indent=2), encoding="utf-8")
    print(f"\nD3D11VA FILTER-ORDER DIAGNOSTIC: {combined['status']}")
    print(f"Combined summary: {combined_path}")
    return 0 if overall_pass else 1


if __name__ == "__main__":
    raise SystemExit(main())
