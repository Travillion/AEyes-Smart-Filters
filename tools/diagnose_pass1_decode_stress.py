#!/usr/bin/env python
"""Stress the production D3D11VA selective-transfer path without model inference.

The diagnostic performs the same metadata prepass and bounded selective image
transfer used by movie Pass 1. It deliberately does not call Ollama, create
artifacts, or modify an existing run. It records parent-process memory plus
FFmpeg/FFprobe child-process memory samples, CPU time, and exit codes.

Run from the repository root on Windows:
    python tools/diagnose_pass1_decode_stress.py "D:\\Temp Projects\\ALIEN\\Alien.mkv"

By default, the script exercises 200 consecutive 12-second windows at 2 fps
(about 33 minutes of movie time), with the production 2-second overlap and
32-image transfer batch limit. Use --max-windows 500 for a longer stress run.
"""
from __future__ import annotations

import argparse
import ctypes
import json
import os
import time
import traceback
from ctypes import wintypes
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

from aeyes.analysis.iterative import INITIAL_IMAGE_BUDGET
from aeyes.analysis.selective_transfer import (
    DEFAULT_MAX_INITIAL_IMAGES_PER_BATCH,
    iter_selective_analysis_windows,
)
from aeyes.analysis.windows import iter_analysis_windows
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



class FILETIME(ctypes.Structure):
    _fields_ = [("dwLowDateTime", wintypes.DWORD), ("dwHighDateTime", wintypes.DWORD)]


class ChildProcessMonitor:
    """Sample FFmpeg/FFprobe child memory and capture exit codes."""

    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    PROCESS_VM_READ = 0x0010
    SYNCHRONIZE = 0x00100000
    WAIT_OBJECT_0 = 0

    def __init__(
        self, started_clock: float, log_path: Path, sample_interval: float = 0.2
    ) -> None:
        import threading

        self._started_clock = started_clock
        self._log_path = log_path
        self._log_file = None
        self._sample_interval = sample_interval
        self._kernel32 = ctypes.WinDLL("Kernel32.dll")
        self._psapi = ctypes.WinDLL("Psapi.dll")
        self._open_process = self._kernel32.OpenProcess
        self._open_process.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        self._open_process.restype = wintypes.HANDLE
        self._close_handle = self._kernel32.CloseHandle
        self._close_handle.argtypes = [wintypes.HANDLE]
        self._close_handle.restype = wintypes.BOOL
        self._wait = self._kernel32.WaitForSingleObject
        self._wait.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        self._wait.restype = wintypes.DWORD
        self._get_exit_code = self._kernel32.GetExitCodeProcess
        self._get_exit_code.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        self._get_exit_code.restype = wintypes.BOOL
        self._get_times = self._kernel32.GetProcessTimes
        self._get_times.argtypes = [
            wintypes.HANDLE, ctypes.POINTER(FILETIME), ctypes.POINTER(FILETIME),
            ctypes.POINTER(FILETIME), ctypes.POINTER(FILETIME),
        ]
        self._get_times.restype = wintypes.BOOL
        self._get_memory = self._psapi.GetProcessMemoryInfo
        self._get_memory.argtypes = [
            wintypes.HANDLE, ctypes.POINTER(PROCESS_MEMORY_COUNTERS_EX), wintypes.DWORD,
        ]
        self._get_memory.restype = wintypes.BOOL
        self._entries: list[dict] = []
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._thread = None
        self._original_popen = None

    @staticmethod
    def _filetime_seconds(value: FILETIME) -> float:
        ticks = (value.dwHighDateTime << 32) | value.dwLowDateTime
        return ticks / 10_000_000

    def _write_event(self, event: str, entry: dict) -> None:
        if self._log_file is None:
            return
        record = {
            key: value
            for key, value in entry.items()
            if key not in {"handle", "_started_clock"}
        }
        record["event"] = event
        record["elapsed_seconds"] = round(time.perf_counter() - self._started_clock, 3)
        self._log_file.write(json.dumps(record, ensure_ascii=False) + "\\n")
        self._log_file.flush()

    def _sample(self, entry: dict) -> None:
        handle = entry["handle"]
        counters = PROCESS_MEMORY_COUNTERS_EX()
        counters.cb = ctypes.sizeof(counters)
        if self._get_memory(handle, ctypes.byref(counters), counters.cb):
            entry["sample_count"] += 1
            entry["current_private_bytes"] = int(counters.PrivateUsage)
            entry["peak_observed_private_bytes"] = max(
                entry["peak_observed_private_bytes"], int(counters.PrivateUsage)
            )
            entry["current_working_set_bytes"] = int(counters.WorkingSetSize)
            entry["peak_working_set_bytes"] = max(
                entry["peak_working_set_bytes"], int(counters.PeakWorkingSetSize)
            )
            entry["peak_pagefile_usage_bytes"] = max(
                entry["peak_pagefile_usage_bytes"], int(counters.PeakPagefileUsage)
            )
        creation, exit_time, kernel, user = FILETIME(), FILETIME(), FILETIME(), FILETIME()
        if self._get_times(
            handle, ctypes.byref(creation), ctypes.byref(exit_time),
            ctypes.byref(kernel), ctypes.byref(user),
        ):
            entry["cpu_time_seconds"] = round(
                self._filetime_seconds(kernel) + self._filetime_seconds(user), 3
            )
        if entry["sample_count"]:
            self._write_event("sample", entry)

        if self._wait(handle, 0) == self.WAIT_OBJECT_0:
            code = wintypes.DWORD()
            if self._get_exit_code(handle, ctypes.byref(code)):
                entry["exit_code"] = int(code.value)
            entry["status"] = "exited"
            entry["duration_seconds"] = round(
                time.perf_counter() - entry["_started_clock"], 3
            )
            self._write_event("exited", entry)
            self._close_handle(handle)
            entry["handle"] = None

    def register(self, pid: int, command) -> None:
        if not isinstance(command, (list, tuple)) or not command:
            return
        executable = Path(str(command[0])).name.lower()
        if executable not in {"ffmpeg", "ffmpeg.exe", "ffprobe", "ffprobe.exe"}:
            return
        handle = self._open_process(
            self.PROCESS_QUERY_LIMITED_INFORMATION | self.PROCESS_VM_READ | self.SYNCHRONIZE,
            False,
            pid,
        )
        entry = {
            "pid": pid,
            "executable": executable,
            "command": [str(part) for part in command],
            "started_at_elapsed_seconds": round(time.perf_counter() - self._started_clock, 3),
            "_started_clock": time.perf_counter(),
            "handle": handle,
            "status": "running" if handle else "monitor_open_failed",
            "exit_code": None,
            "duration_seconds": None,
            "cpu_time_seconds": None,
            "sample_count": 0,
            "current_private_bytes": None,
            "peak_observed_private_bytes": 0,
            "current_working_set_bytes": None,
            "peak_working_set_bytes": 0,
            "peak_pagefile_usage_bytes": 0,
        }
        with self._lock:
            self._entries.append(entry)
            self._write_event("started", entry)
            if handle:
                self._sample(entry)

    def _run(self) -> None:
        while not self._stop_event.wait(self._sample_interval):
            with self._lock:
                for entry in self._entries:
                    if entry["handle"]:
                        self._sample(entry)

    def start(self) -> None:
        import threading

        self._log_path.parent.mkdir(parents=True, exist_ok=True)
        self._log_file = self._log_path.open("w", encoding="utf-8")
        self._thread = threading.Thread(
            target=self._run, name="aeyes-child-process-monitor", daemon=True
        )
        self._thread.start()
        original_popen = subprocess.Popen
        self._original_popen = original_popen
        monitor = self

        class MonitoredPopen(original_popen):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                command = kwargs.get("args", args[0] if args else self.args)
                monitor.register(self.pid, command)

        subprocess.Popen = MonitoredPopen

    def stop(self) -> None:
        if self._thread is not None:
            self._stop_event.set()
            self._thread.join()
        with self._lock:
            for entry in self._entries:
                if entry["handle"]:
                    self._sample(entry)
                    if entry["handle"]:
                        entry["status"] = "running_at_diagnostic_end"
                        self._write_event("still_running_at_diagnostic_end", entry)
                        self._close_handle(entry["handle"])
                        entry["handle"] = None
        if self._log_file is not None:
            self._log_file.close()
            self._log_file = None
        if self._original_popen is not None:
            subprocess.Popen = self._original_popen

    def snapshot(self) -> list[dict]:
        private_keys = {"handle", "_started_clock"}
        with self._lock:
            return [
                {key: value for key, value in entry.items() if key not in private_keys}
                for entry in self._entries
            ]

    def summary(self) -> dict:
        entries = self.snapshot()
        return {
            "process_count": len(entries),
            "ffmpeg_count": sum(item["executable"].startswith("ffmpeg") for item in entries),
            "ffprobe_count": sum(item["executable"].startswith("ffprobe") for item in entries),
            "nonzero_exit_codes": [
                {
                    "pid": item["pid"],
                    "executable": item["executable"],
                    "exit_code": item["exit_code"],
                }
                for item in entries if item["exit_code"] not in (None, 0)
            ],
            "unobserved_exit_status_count": sum(
                item["exit_code"] is None for item in entries
            ),
            "max_observed_private_bytes": max(
                (item["peak_observed_private_bytes"] for item in entries), default=0
            ),
            "max_peak_working_set_bytes": max(
                (item["peak_working_set_bytes"] for item in entries), default=0
            ),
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
    parser.add_argument("--start", type=Decimal, default=Decimal(0))
    parser.add_argument(
        "--end",
        type=Decimal,
        default=None,
        help="Exclusive end timestamp; defaults to the range needed for --max-windows",
    )
    parser.add_argument("--sample-rate", type=int, choices=(2, 4, 6, 12), default=2)
    parser.add_argument("--window-seconds", type=Decimal, default=Decimal(12))
    parser.add_argument("--overlap-seconds", type=Decimal, default=Decimal(2))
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
    started_at = datetime.now(UTC).isoformat()
    started_clock = time.perf_counter()
    report = {
        "diagnostic": "pass1-selective-transfer-stress-v2",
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
            "child_process_sample_interval_seconds": 0.2,
            "decoder": "d3d11va",
            "model_inference": False,
        },
        "metadata_prepass_seconds": None,
        "metadata_frame_count": 0,
        "planned_window_count": 0,
        "processed_window_count": 0,
        "baseline_memory": None,
        "memory_checkpoints": [],
        "child_processes": [],
        "child_process_summary": None,
        "child_process_log": str(output.with_name(f"{output.stem}.children.jsonl")),
        "windows": [],
        "error": None,
    }
    write_report(output, report)

    monitor = ChildProcessMonitor(started_clock, output.with_name(f"{output.stem}.children.jsonl"))
    try:
        monitor.start()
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
        report["child_processes"] = monitor.snapshot()
        report["child_process_summary"] = monitor.summary()
        write_report(output, report)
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
                report["child_processes"] = monitor.snapshot()
                report["child_process_summary"] = monitor.summary()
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
    except Exception as exc:  # noqa: BLE001 - Persist unexpected diagnostic failures in the report.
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
        monitor.stop()
        report["child_processes"] = monitor.snapshot()
        report["child_process_summary"] = monitor.summary()
        report["finished_at"] = datetime.now(UTC).isoformat()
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
    if report.get("child_process_summary"):
        child_summary = report["child_process_summary"]
        print(
            "Decoder subprocesses: "
            f"{child_summary['ffmpeg_count']} FFmpeg, "
            f"{child_summary['ffprobe_count']} FFprobe"
        )
        print(
            "Nonzero child exits: "
            f"{len(child_summary['nonzero_exit_codes'])}; "
            "unobserved exit statuses: "
            f"{child_summary['unobserved_exit_status_count']}"
        )
        print(
            "Largest sampled child private memory: "
            f"{mib(child_summary['max_observed_private_bytes']):.1f} MiB"
        )
    print(f"Report: {output}")
    if report.get("error"):
        print(report["error"]["message"])
    return return_code


if __name__ == "__main__":
    raise SystemExit(main())
