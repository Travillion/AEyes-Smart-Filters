#!/usr/bin/env python
"""Stress the production D3D11VA selective-transfer path without model inference.

The diagnostic performs the same metadata prepass and bounded selective image
transfer used by movie Pass 1. It deliberately does not call Ollama, create
artifacts, or modify an existing run. Memory checkpoints help distinguish
bounded working-set variation from sustained growth in the Python process.

Run from the repository root on Windows:
    python tools/diagnose_pass1_decode_stress.py "D:\\Temp Projects\\ALIEN\\Alien.mkv"

By default, the script exercises 200 consecutive 12-second windows at 2 fps
(about 33 minutes of movie time), with the production 2-second overlap and
32-image transfer batch limit. Use --max-windows 500 for a longer stress run.
"""
from __future__ import annotations

import argparse
import ctypes
from ctypes import wintypes
from datetime import datetime, timezone
from decimal import Decimal
import json
import os
from pathlib import Path
import time
import traceback

from aeyes.analysis.iterative import INITIAL_IMAGE_BUDGET
from aeyes.analysis.selective_transfer import (
    DEFAULT_MAX_INITIAL_IMAGES_PER_BATCH,
    iter_selective_analysis_windows,
)
from aeyes.analysis.windows import (
    DEFAULT_OVERLAP_SECONDS,
    DEFAULT_WINDOW_SECONDS,
    iter_analysis_windows,
)
from aeyes.video.probe import probe_media
from aeyes.video.sampler import iter_scheduled_frame_metadata
from aeyes.video.sampling import UniformFpsPolicy
from aeyes.video.timestamps import TimeRange


class PROCESS_MEMORY_COUNTERS_EX(ctypes.Structure):
    _fields_ = [
        ("cb", wintypes.DWORD),
        ("PageFaultCount", wintypes.DWORD),
        ("PeakWorkingSetSize", ctypes.c_size_t),
        ("WorkingSetSize", ctypes.c_size_t),
        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
        ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
        ("PagefileUsage", ctypes.c_size_t),
        ("PeakPagefileUsage", ctypes.c_size_t),
        ("PrivateUsage", ctypes.c_size_t),
    ]


def process_memory() -> dict[str, int]:
    """Return this process's working set and private committed bytes."""
    if os.name != "nt":
        raise RuntimeError("This diagnostic currently requires Windows.")
    psapi = ctypes.WinDLL("Psapi.dll")
    kernel32 = ctypes.WinDLL("Kernel32.dll")
    get_process_memory = psapi.GetProcessMemoryInfo
    get_process_memory.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(PROCESS_MEMORY_COUNTERS_EX),
        wintypes.DWORD,
    ]
    get_process_memory.restype = wintypes.BOOL
    get_current_process = kernel32.GetCurrentProcess
    get_current_process.restype = wintypes.HANDLE
    counters = PROCESS_MEMORY_COUNTERS_EX()
    counters.cb = ctypes.sizeof(counters)
    if not get_process_memory(
        get_current_process(),
        ctypes.byref(counters),
        counters.cb,
    ):
        raise ctypes.WinError()
    return {
        "working_set_bytes": int(counters.WorkingSetSize),
        "peak_working_set_bytes": int(counters.PeakWorkingSetSize),
        "private_bytes": int(counters.PrivateUsage),
        "page_faults": int(counters.PageFaultCount),
    }


def mib(value: int) -> float:
    return round(value / (1024 * 1024), 2)


def write_report(path: Path, report: dict) -> None:
    """Atomically checkpoint the report so it survives an interrupted run."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text(
        json.dumps(report, indent=2, ensure_ascii=False, allow_nan=False) + "\n",
        encoding="utf-8",
    )
    os.replace(temporary, path)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("media", type=Path, help="Local movie file")
    parser.add_argument("--start", type=Decimal, default=Decimal("0"))
    parser.add_argument(
        "--end",
        type=Decimal,
        default=None,
        help="Exclusive end timestamp; defaults to the range needed for --max-windows",
    )
    parser.add_argument("--sample-rate", type=int, choices=(2, 4, 6, 12), default=2)
    parser.add_argument("--window-seconds", type=Decimal, default=DEFAULT_WINDOW_SECONDS)
    parser.add_argument("--overlap-seconds", type=Decimal, default=DEFAULT_OVERLAP_SECONDS)
    parser.add_argument("--max-windows", type=int, default=200)
    parser.add_argument(
        "--max-images-per-batch",
        type=int,
        default=DEFAULT_MAX_INITIAL_IMAGES_PER_BATCH,
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=Path("artifacts/pass1-decode-stress/report.json"),
    )
    args = parser.parse_args()

    if args.max_windows < 1:
        parser.error("--max-windows must be at least 1.")
    if args.start < 0:
        parser.error("--start must be non-negative.")
    if args.window_seconds <= 0:
        parser.error("--window-seconds must be positive.")
    if args.overlap_seconds < 0 or args.overlap_seconds >= args.window_seconds:
        parser.error("--overlap-seconds must be non-negative and less than window size.")
    if args.max_images_per_batch < 1:
        parser.error("--max-images-per-batch must be positive.")

    media_path = args.media.expanduser().resolve()
    if not media_path.is_file():
        parser.error(f"Media file does not exist: {media_path}")

    media = probe_media(media_path)
    if media.primary_video is None or media.duration is None:
        parser.error("Could not identify a primary video stream and duration.")
    if args.end is None:
        stride = args.window_seconds - args.overlap_seconds
        end = args.start + args.window_seconds + (args.max_windows - 1) * stride
        end = min(end, media.duration)
    else:
        end = args.end
    if end <= args.start or end > media.duration:
        parser.error("--end must be greater than --start and no later than movie duration.")

    analysis_range = TimeRange(args.start, end)
    schedule = UniformFpsPolicy(args.sample_rate).build_schedule(analysis_range)
    output = args.output.expanduser().resolve()
    started_at = datetime.now(timezone.utc).isoformat()
    started_clock = time.perf_counter()
    report = {
        "diagnostic": "pass1-selective-transfer-stress-v1",
        "status": "running",
        "started_at": started_at,
        "finished_at": None,
        "media": str(media_path),
        "movie_duration_seconds": str(media.duration),
        "configuration": {
            "start_seconds": str(analysis_range.start),
            "end_seconds": str(analysis_range.end),
            "sample_rate": args.sample_rate,
            "window_seconds": str(args.window_seconds),
            "overlap_seconds": str(args.overlap_seconds),
            "image_budget": INITIAL_IMAGE_BUDGET,
            "max_images_per_batch": args.max_images_per_batch,
            "max_windows": args.max_windows,
            "decoder": "d3d11va",
            "model_inference": False,
        },
        "metadata_prepass_seconds": None,
        "metadata_frame_count": 0,
        "planned_window_count": 0,
        "processed_window_count": 0,
        "baseline_memory": None,
        "memory_checkpoints": [],
        "windows": [],
        "error": None,
    }
    write_report(output, report)

    try:
        baseline_memory = process_memory()
        report["baseline_memory"] = baseline_memory
        metadata_started = time.perf_counter()
        metadata_frames = tuple(iter_scheduled_frame_metadata(
            media_path, schedule, decoder="d3d11va"
        ))
        report["metadata_prepass_seconds"] = round(
            time.perf_counter() - metadata_started, 3
        )
        report["metadata_frame_count"] = len(metadata_frames)
        metadata_windows = tuple(iter_analysis_windows(
            metadata_frames,
            movie_duration=media.duration,
            window_seconds=args.window_seconds,
            overlap_seconds=args.overlap_seconds,
            start_seconds=analysis_range.start,
            end_seconds=analysis_range.end,
        ))[:args.max_windows]
        report["planned_window_count"] = len(metadata_windows)
        if not metadata_windows:
            raise RuntimeError("The selected range produced no analysis windows.")

        transfer_started = time.perf_counter()
        windows = iter_selective_analysis_windows(
            media_path,
            metadata_windows,
            decoder="d3d11va",
            image_budget=INITIAL_IMAGE_BUDGET,
            max_images_per_batch=args.max_images_per_batch,
        )
        last_checkpoint = time.perf_counter()
        for index, window in enumerate(windows, start=1):
            yielded_at = time.perf_counter()
            unique_images = {id(frame.image): frame.image for frame in window.frames}
            image_bytes = sum(image.nbytes for image in unique_images.values())
            record = {
                "window_index": window.index,
                "start_seconds": str(window.start),
                "end_seconds": str(window.end),
                "selected_frame_count": len(window.frames),
                "unique_image_count": len(unique_images),
                "unique_rgb_bytes": image_bytes,
                "time_waiting_for_window_seconds": round(
                    yielded_at - last_checkpoint, 3
                ),
            }
            report["windows"].append(record)
            report["processed_window_count"] = index

            # Drop the consumer's references exactly as the production pipeline
            # advances beyond a processed window. The generator retains only
            # the remainder of its current bounded batch.
            del unique_images, window
            if index == 1 or index % 10 == 0:
                memory = process_memory()
                report["memory_checkpoints"].append({
                    "processed_windows": index,
                    "elapsed_seconds": round(time.perf_counter() - started_clock, 3),
                    **memory,
                    "working_set_mib": mib(memory["working_set_bytes"]),
                    "private_mib": mib(memory["private_bytes"]),
                })
                write_report(output, report)
            last_checkpoint = time.perf_counter()
            if index >= args.max_windows:
                break

        report["transfer_elapsed_seconds"] = round(
            time.perf_counter() - transfer_started, 3
        )
        final_memory = process_memory()
        report["final_memory"] = final_memory
        report["memory_delta_bytes"] = {
            key: final_memory[key] - baseline_memory[key]
            for key in ("working_set_bytes", "private_bytes")
        }
        report["status"] = (
            "PASS"
            if report["processed_window_count"] == report["planned_window_count"]
            else "INCOMPLETE"
        )
    except Exception as exc:
        report["status"] = "ERROR"
        report["error"] = {
            "type": type(exc).__name__,
            "message": str(exc),
            "traceback": traceback.format_exc(),
        }
        return_code = 1
    else:
        return_code = 0
    finally:
        report["finished_at"] = datetime.now(timezone.utc).isoformat()
        report["total_elapsed_seconds"] = round(time.perf_counter() - started_clock, 3)
        write_report(output, report)

    print(f"Pass 1 decode stress: {report['status']}")
    print(
        f"Windows processed: {report['processed_window_count']} / "
        f"{report['planned_window_count']}"
    )
    print(f"Metadata prepass: {report['metadata_prepass_seconds']} seconds")
    print(f"Total elapsed: {report['total_elapsed_seconds']} seconds")
    if report.get("baseline_memory") and report.get("final_memory"):
        print(
            "Private memory: "
            f"{mib(report['baseline_memory']['private_bytes']):.1f} MiB -> "
            f"{mib(report['final_memory']['private_bytes']):.1f} MiB"
        )
        print(
            "Working set: "
            f"{mib(report['baseline_memory']['working_set_bytes']):.1f} MiB -> "
            f"{mib(report['final_memory']['working_set_bytes']):.1f} MiB"
        )
    print(f"Report: {output}")
    if report.get("error"):
        print(report["error"]["message"])
    return return_code


if __name__ == "__main__":
    raise SystemExit(main())
