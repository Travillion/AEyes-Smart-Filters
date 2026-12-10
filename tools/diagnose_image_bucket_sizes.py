from __future__ import annotations

import argparse
import base64
import csv
import ctypes
import json
import shutil
import subprocess
import sys
import threading
import time
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from aeyes.analysis.ollama import (  # noqa: E402
    DEFAULT_IMAGE_MAX_SIDE,
    DEFAULT_JPEG_QUALITY,
    DEFAULT_MODEL,
    DEFAULT_OLLAMA_URL,
    LocalOllamaAnalyzer,
    _encode_image,
)
from aeyes.analysis.ollama_pass1_v3 import Pass1V3AnalyzerResult  # noqa: E402
from aeyes.analysis.pass1_evidence_v3 import parse_pass1_v3_analyzer_result  # noqa: E402
from aeyes.analysis.pass1_manifest_v3 import build_pass1_input_manifest  # noqa: E402
from aeyes.analysis.pass1_prompts_v3 import (  # noqa: E402
    PASS1_V3_SYSTEM_PROMPT,
    build_pass1_v3_user_prompt,
)
from aeyes.analysis.selection_planner import SelectionRate, SelectionSchedule  # noqa: E402
from aeyes.analysis.window_budget import (  # noqa: E402
    Pass1ImageBudget,
    derive_non_overlapping_pass1_window_plan,
)
from aeyes.analysis.windows import AnalysisWindow  # noqa: E402
from aeyes.video.sampler import iter_scheduled_frames  # noqa: E402
from aeyes.video.sampling import SamplingSchedule  # noqa: E402
from aeyes.video.timestamps import TimeRange  # noqa: E402

DEFAULT_BUDGETS = ((16, 4), (12, 2), (8, 2))
CSV_FIELDS = (
    "image_bucket_size",
    "follow_up_reserve",
    "initial_assessment_capacity",
    "selection_rate",
    "window_start_seconds",
    "window_end_seconds",
    "target_count",
    "repeat",
    "decode_seconds",
    "encode_seconds",
    "request_seconds",
    "total_duration_ms",
    "load_duration_ms",
    "prompt_eval_count",
    "prompt_eval_duration_ms",
    "eval_count",
    "eval_duration_ms",
    "encoded_image_bytes",
    "response_characters",
    "gpu_memory_before_mb",
    "gpu_memory_peak_mb",
    "gpu_memory_delta_mb",
    "gpu_utilization_peak_percent",
    "system_memory_before_mb",
    "system_memory_peak_mb",
    "system_memory_delta_mb",
    "validation",
    "assessment_records",
    "qualifying_assessments",
    "suspicious_assessments",
    "category_assessments",
    "error",
)


def decimal_argument(value: str) -> Decimal:
    try:
        result = Decimal(value)
    except InvalidOperation as exc:
        raise argparse.ArgumentTypeError("Expected a decimal number of seconds.") from exc
    if not result.is_finite():
        raise argparse.ArgumentTypeError("Value must be finite.")
    return result


def positive_int(value: str) -> int:
    try:
        result = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("Expected a positive integer.") from exc
    if result < 1:
        raise argparse.ArgumentTypeError("Value must be positive.")
    return result


def parse_selection_rate(value: str) -> SelectionRate:
    try:
        frames_text, seconds_text = value.split(":", maxsplit=1)
        rate = SelectionRate(int(frames_text), int(seconds_text))
    except (ValueError, TypeError) as exc:
        raise argparse.ArgumentTypeError(
            "Use a selection rate such as 1:1, 2:1, or 12:15."
        ) from exc
    return rate


def parse_budgets(value: str) -> tuple[Pass1ImageBudget, ...]:
    budgets = []
    try:
        for item in value.split(","):
            bucket_text, reserve_text = item.strip().split(":", maxsplit=1)
            budgets.append(Pass1ImageBudget(int(bucket_text), int(reserve_text)))
    except (ValueError, TypeError) as exc:
        raise argparse.ArgumentTypeError(
            "Use comma-separated IMAGE_BUCKET:FOLLOW_UP_RESERVE pairs, e.g. 16:4,12:2."
        ) from exc
    if not budgets:
        raise argparse.ArgumentTypeError("At least one image-budget configuration is required.")
    if len({(item.image_bucket_size, item.follow_up_reserve) for item in budgets}) != len(budgets):
        raise argparse.ArgumentTypeError("Image-budget configurations must be unique.")
    return tuple(budgets)


def _system_memory_used_mb() -> float | None:
    """Return Windows system memory use, or None when the platform API is unavailable."""
    if sys.platform != "win32":
        return None

    class MEMORYSTATUSEX(ctypes.Structure):
        _fields_ = [
            ("dwLength", ctypes.c_ulong),
            ("dwMemoryLoad", ctypes.c_ulong),
            ("ullTotalPhys", ctypes.c_ulonglong),
            ("ullAvailPhys", ctypes.c_ulonglong),
            ("ullTotalPageFile", ctypes.c_ulonglong),
            ("ullAvailPageFile", ctypes.c_ulonglong),
            ("ullTotalVirtual", ctypes.c_ulonglong),
            ("ullAvailVirtual", ctypes.c_ulonglong),
            ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
        ]

    status = MEMORYSTATUSEX()
    status.dwLength = ctypes.sizeof(status)
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
        return None
    return round((status.ullTotalPhys - status.ullAvailPhys) / (1024 * 1024), 1)


def _gpu_snapshot() -> dict[str, float] | None:
    executable = shutil.which("nvidia-smi")
    if executable is None:
        return None
    try:
        completed = subprocess.run(
            [
                executable,
                "--query-gpu=memory.used,utilization.gpu",
                "--format=csv,noheader,nounits",
            ],
            check=True,
            capture_output=True,
            text=True,
            timeout=3,
        )
        first_gpu = completed.stdout.strip().splitlines()[0]
        memory_text, utilization_text = (part.strip() for part in first_gpu.split(",", 1))
        return {
            "memory_used_mb": float(memory_text),
            "utilization_percent": float(utilization_text),
        }
    except (OSError, subprocess.SubprocessError, ValueError, IndexError):
        return None


@dataclass
class ResourcePeak:
    gpu_memory_before_mb: float | None = None
    gpu_memory_peak_mb: float | None = None
    gpu_utilization_peak_percent: float | None = None
    system_memory_before_mb: float | None = None
    system_memory_peak_mb: float | None = None

    @property
    def gpu_memory_delta_mb(self) -> float | None:
        if self.gpu_memory_before_mb is None or self.gpu_memory_peak_mb is None:
            return None
        return round(self.gpu_memory_peak_mb - self.gpu_memory_before_mb, 1)

    @property
    def system_memory_delta_mb(self) -> float | None:
        if self.system_memory_before_mb is None or self.system_memory_peak_mb is None:
            return None
        return round(self.system_memory_peak_mb - self.system_memory_before_mb, 1)


class ResourceSampler:
    """Sample host RAM and NVIDIA GPU counters while a synchronous request runs."""

    def __init__(self, interval_seconds: float = 0.25) -> None:
        self.interval_seconds = interval_seconds
        self.peak = ResourcePeak()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def __enter__(self) -> ResourceSampler:
        gpu = _gpu_snapshot()
        self.peak.gpu_memory_before_mb = None if gpu is None else gpu["memory_used_mb"]
        self.peak.gpu_memory_peak_mb = self.peak.gpu_memory_before_mb
        self.peak.gpu_utilization_peak_percent = (
            None if gpu is None else gpu["utilization_percent"]
        )
        self.peak.system_memory_before_mb = _system_memory_used_mb()
        self.peak.system_memory_peak_mb = self.peak.system_memory_before_mb
        self._thread = threading.Thread(target=self._sample, daemon=True)
        self._thread.start()
        return self

    def _sample(self) -> None:
        while not self._stop.wait(self.interval_seconds):
            gpu = _gpu_snapshot()
            if gpu is not None:
                current = gpu["memory_used_mb"]
                previous = self.peak.gpu_memory_peak_mb
                self.peak.gpu_memory_peak_mb = (
                    current if previous is None else max(previous, current)
                )
                utilization = gpu["utilization_percent"]
                previous_utilization = self.peak.gpu_utilization_peak_percent
                self.peak.gpu_utilization_peak_percent = (
                    utilization
                    if previous_utilization is None
                    else max(previous_utilization, utilization)
                )
            system_memory = _system_memory_used_mb()
            if system_memory is not None:
                previous_system = self.peak.system_memory_peak_mb
                self.peak.system_memory_peak_mb = (
                    system_memory
                    if previous_system is None
                    else max(previous_system, system_memory)
                )

    def __exit__(self, *_: object) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=max(1.0, self.interval_seconds * 4))


def save_contact_sheet(frames: tuple, destination: Path) -> None:
    thumb_width, thumb_height, label_height = 400, 225, 36
    columns = 3 if len(frames) <= 12 else 4
    rows = (len(frames) + columns - 1) // columns
    cell_height = thumb_height + label_height
    sheet = Image.new("RGB", (columns * thumb_width, rows * cell_height), (24, 24, 24))
    draw = ImageDraw.Draw(sheet)
    for position, frame in enumerate(frames):
        column, row = position % columns, position // columns
        left, top = column * thumb_width, row * cell_height
        thumb = Image.fromarray(frame.image)
        thumb.thumbnail((thumb_width, thumb_height), Image.Resampling.LANCZOS)
        sheet.paste(
            thumb,
            (left + (thumb_width - thumb.width) // 2, top + (thumb_height - thumb.height) // 2),
        )
        draw.text(
            (left + 7, top + thumb_height + 7),
            f"{position:02d}  {frame.timestamp}s",
            fill=(255, 255, 255),
        )
    destination.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(destination, format="PNG")


def milliseconds(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return round(value / 1_000_000, 3)


def write_reports(output: Path, records: list[dict[str, Any]], metadata: dict[str, Any]) -> None:
    output.mkdir(parents=True, exist_ok=True)
    (output / "bucket-benchmark.json").write_text(
        json.dumps({**metadata, "results": records}, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
    with (output / "bucket-benchmark.csv").open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=CSV_FIELDS)
        writer.writeheader()
        writer.writerows({field: record.get(field) for field in CSV_FIELDS} for record in records)


def _first_window_frames(
    media: Path,
    time_range: TimeRange,
    budget: Pass1ImageBudget,
    rate: SelectionRate,
) -> tuple[AnalysisWindow, float, dict[str, Any]]:
    schedule = SelectionSchedule(time_range=time_range, rate=rate)
    plan = derive_non_overlapping_pass1_window_plan(schedule, budget=budget)
    first = plan.windows[0]
    sampling_schedule = SamplingSchedule(
        time_range=first.analysis_range,
        targets=first.target_timestamps,
        strategy="pass1_explicit_selection_rate",
    )
    started = time.perf_counter()
    frames = tuple(iter_scheduled_frames(media, sampling_schedule, decoder="software"))
    decode_seconds = time.perf_counter() - started
    if len(frames) != len(first.selection_indices):
        raise RuntimeError(
            f"Decoder returned {len(frames)} frames for {len(first.selection_indices)} "
            "explicit target timestamps."
        )
    for frame, requested in zip(frames, sampling_schedule.requested_timestamps, strict=True):
        if frame.requested_timestamp != requested:
            raise RuntimeError("Decoder returned a frame for an unexpected requested timestamp.")
    window = AnalysisWindow(index=first.index, time_range=first.analysis_range, frames=frames)
    details = {
        "window_start_seconds": str(first.analysis_range.start),
        "window_end_seconds": str(first.analysis_range.end),
        "target_count": len(frames),
        "plan": plan.to_dict(),
    }
    return window, decode_seconds, details


def main() -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Benchmark Pass 1 v3 image-bucket resource cost using explicit timestamp "
            "selection, all-target manifests, and non-overlapping production windows."
        )
    )
    parser.add_argument("--media", required=True, type=Path, help="Local movie file.")
    parser.add_argument("--start", required=True, type=decimal_argument, help="Start in seconds.")
    parser.add_argument("--duration", type=decimal_argument, default=Decimal(15))
    parser.add_argument(
        "--selection-rate", type=parse_selection_rate, default=SelectionRate(12, 15)
    )
    parser.add_argument(
        "--budgets",
        type=parse_budgets,
        default=tuple(Pass1ImageBudget(*item) for item in DEFAULT_BUDGETS),
        help="Comma-separated image-bucket:follow-up-reserve pairs (default: 16:4,12:2,8:2).",
    )
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--ollama-url", default=DEFAULT_OLLAMA_URL)
    parser.add_argument("--timeout", type=float, default=900)
    parser.add_argument(
        "--num-ctx",
        type=positive_int,
        default=16384,
        help="Ollama context size (default: 16384).",
    )
    parser.add_argument("--repeats", type=positive_int, default=1)
    parser.add_argument("--output", type=Path, help="Output directory.")
    args = parser.parse_args()

    media = args.media.expanduser().resolve()
    if not media.is_file():
        raise SystemExit(f"Media file not found: {media}")
    if args.start < 0 or args.duration <= 0:
        raise SystemExit("--start must be non-negative and --duration must be positive.")
    if args.timeout <= 0:
        raise SystemExit("--timeout must be positive.")

    time_range = TimeRange(args.start, args.start + args.duration)
    output = (
        args.output.expanduser().resolve()
        if args.output
        else PROJECT_ROOT / "test-results" / f"image-bucket-{datetime.now(UTC):%Y%m%dT%H%M%SZ}"
    )
    output.mkdir(parents=True, exist_ok=True)

    print("AEyes Pass 1 v3 — resource diagnostic")
    print(f"Media: {media}")
    print(f"Model: {args.model}")
    print(f"Ollama context: {args.num_ctx} tokens")
    print(f"Requested range: [{time_range.start}, {time_range.end}) seconds")
    print(
        f"Selection rate: {args.selection_rate} "
        f"({float(args.selection_rate.frames_per_second):.3f} fps)"
    )
    print("Decoder: software; explicit timestamps; non-overlapping windows")
    print("Manifest: every attached image is an assessment target")
    print("Local-only: requests go only to the loopback Ollama API")
    print("Resource peaks: NVIDIA nvidia-smi and Windows system RAM when available")
    print(f"Output: {output}")

    client = LocalOllamaAnalyzer(
        base_url=args.ollama_url,
        model=args.model,
        timeout_seconds=args.timeout,
        max_images=max(budget.initial_assessment_capacity for budget in args.budgets),
        image_max_side=DEFAULT_IMAGE_MAX_SIDE,
        jpeg_quality=DEFAULT_JPEG_QUALITY,
    )
    client.check_available()

    metadata = {
        "schema_version": 2,
        "created_at": datetime.now(UTC).isoformat(),
        "media": str(media),
        "model": args.model,
        "num_ctx": args.num_ctx,
        "requested_range": {
            "start_seconds": str(time_range.start),
            "end_seconds": str(time_range.end),
        },
        "selection_rate": args.selection_rate.to_dict(),
        "selection_rate_label": str(args.selection_rate),
        "decoder": "software",
        "window_policy": "non_overlapping",
        "manifest_policy": "all_attached_images_are_targets",
        "budgets": [
            {
                **budget.to_dict(),
                "follow_up_reserve_is_ceiling": True,
            }
            for budget in args.budgets
        ],
        "repeats": args.repeats,
        "image_encoding": {
            "max_side": DEFAULT_IMAGE_MAX_SIDE,
            "jpeg_quality": DEFAULT_JPEG_QUALITY,
        },
        "resource_measurement": {
            "gpu": "nvidia-smi global device memory/utilization sampled every 250ms",
            "system_memory": "Windows GlobalMemoryStatusEx sampled every 250ms",
            "warning": "Global usage includes other processes; short peaks may be missed.",
        },
        "scope": (
            "Measures the first planned production window for each budget configuration. "
            "Follow-up reserve is accounted for in the total bucket but follow-up inference "
            "is not executed by this diagnostic."
        ),
    }
    records: list[dict[str, Any]] = []
    total_runs = len(args.budgets) * args.repeats
    run_number = 0

    for repeat in range(1, args.repeats + 1):
        for budget in args.budgets:
            run_number += 1
            print(
                f"[{run_number}/{total_runs}] bucket={budget.image_bucket_size}, "
                f"reserve={budget.follow_up_reserve}, "
                f"initial_targets={budget.initial_assessment_capacity} ...",
                flush=True,
            )
            record: dict[str, Any] = {
                "image_bucket_size": budget.image_bucket_size,
                "follow_up_reserve": budget.follow_up_reserve,
                "initial_assessment_capacity": budget.initial_assessment_capacity,
                "selection_rate": str(args.selection_rate),
                "repeat": repeat,
                "validation": "error",
                "assessment_records": 0,
                "qualifying_assessments": 0,
                "suspicious_assessments": 0,
                "category_assessments": {},
                "error": None,
            }
            try:
                window, decode_seconds, details = _first_window_frames(
                    media, time_range, budget, args.selection_rate
                )
                record.update(details)
                record["decode_seconds"] = round(decode_seconds, 3)
                manifest = build_pass1_input_manifest(window, primary_region_end=window.end)
                if len(manifest.frames) > budget.initial_assessment_capacity:
                    raise RuntimeError(
                        "First planned window exceeds its initial assessment capacity: "
                        f"{len(manifest.frames)} > {budget.initial_assessment_capacity}."
                    )

                sheet_path = output / (
                    f"bucket-{budget.image_bucket_size:02d}-reserve-{budget.follow_up_reserve:02d}"
                    f"-repeat-{repeat:02d}.png"
                )
                save_contact_sheet(manifest.frames, sheet_path)
                encode_started = time.perf_counter()
                encoded_images = [
                    _encode_image(frame.image, DEFAULT_IMAGE_MAX_SIDE, DEFAULT_JPEG_QUALITY)
                    for frame in manifest.frames
                ]
                encode_seconds = time.perf_counter() - encode_started
                record["encode_seconds"] = round(encode_seconds, 3)
                encoded_bytes = sum(len(base64.b64decode(value)) for value in encoded_images)
                record["encoded_image_bytes"] = encoded_bytes
                record["contact_sheet_file"] = sheet_path.name

                payload = {
                    "model": args.model,
                    "stream": False,
                    "format": "json",
                    "think": False,
                    "keep_alive": "10m",
                    "options": {"temperature": 0, "num_ctx": args.num_ctx},
                    "messages": [
                        {"role": "system", "content": PASS1_V3_SYSTEM_PROMPT},
                        {
                            "role": "user",
                            "content": build_pass1_v3_user_prompt(manifest),
                            "images": encoded_images,
                        },
                    ],
                }
                raw_content = ""
                response: dict[str, Any] = {}
                request_started = time.perf_counter()
                with ResourceSampler() as resources:
                    response = client._request_json("POST", "/api/chat", payload)
                request_seconds = time.perf_counter() - request_started
                record["request_seconds"] = round(request_seconds, 3)
                record.update(asdict(resources.peak))
                record["gpu_memory_delta_mb"] = resources.peak.gpu_memory_delta_mb
                record["system_memory_delta_mb"] = resources.peak.system_memory_delta_mb

                message = response.get("message")
                if not isinstance(message, dict) or not isinstance(message.get("content"), str):
                    raise TypeError("Ollama response is missing message.content.")
                raw_content = message["content"]
                raw_path = output / (
                    f"bucket-{budget.image_bucket_size:02d}-reserve-{budget.follow_up_reserve:02d}"
                    f"-repeat-{repeat:02d}-response.txt"
                )
                raw_path.write_text(raw_content, encoding="utf-8")
                record["raw_response_file"] = raw_path.name
                record["response_characters"] = len(raw_content)
                record["validation"] = "invalid"
                for source_key, target_key in (
                    ("total_duration", "total_duration_ms"),
                    ("load_duration", "load_duration_ms"),
                    ("prompt_eval_duration", "prompt_eval_duration_ms"),
                    ("eval_duration", "eval_duration_ms"),
                ):
                    value = response.get(source_key)
                    record[target_key] = (
                        round(value / 1_000_000, 3)
                        if isinstance(value, (int, float)) and not isinstance(value, bool)
                        else None
                    )
                record["prompt_eval_count"] = response.get("prompt_eval_count")
                record["eval_count"] = response.get("eval_count")
                parsed = parse_pass1_v3_analyzer_result(
                    Pass1V3AnalyzerResult(raw_response=raw_content, manifest=manifest)
                )
                record["validation"] = "valid"
                record["assessment_records"] = len(parsed.frame_assessments)
                categories: dict[str, int] = {}
                qualifying = suspicious = 0
                for frame_result in parsed.frame_assessments:
                    for assessment in frame_result.category_assessments:
                        categories[assessment.category.value] = (
                            categories.get(assessment.category.value, 0) + 1
                        )
                        if assessment.assessment.value == "qualifying":
                            qualifying += 1
                        elif assessment.assessment.value == "suspicious":
                            suspicious += 1
                record["category_assessments"] = categories
                record["qualifying_assessments"] = qualifying
                record["suspicious_assessments"] = suspicious
            except Exception as exc:  # noqa: BLE001 - preserve each scenario and continue.
                record["error"] = f"{type(exc).__name__}: {exc}"
                print(f"  ERROR: {record['error']}", flush=True)

            records.append(record)
            write_reports(output, records, metadata)
            print(
                f"  {record['validation']}; decode={record.get('decode_seconds')}s; "
                f"request={record.get('request_seconds')}s; "
                f"prompt tokens={record.get('prompt_eval_count')}; "
                f"GPU peak={record.get('gpu_memory_peak_mb')} MB; "
                f"RAM peak={record.get('system_memory_peak_mb')} MB",
                flush=True,
            )

    print()
    print(f"Benchmark complete: {output / 'bucket-benchmark.json'}")
    print(f"CSV summary: {output / 'bucket-benchmark.csv'}")
    print("Contact sheets and raw responses are saved alongside the reports.")
    print("Note: follow-up reserve is budgeted but follow-up inference is not part of this run.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
