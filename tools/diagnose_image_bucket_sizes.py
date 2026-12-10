from __future__ import annotations

import argparse
import csv
import json
from itertools import pairwise
import sys
import time
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from aeyes.analysis.ollama import (
    DEFAULT_IMAGE_MAX_SIDE,
    DEFAULT_JPEG_QUALITY,
    DEFAULT_MODEL,
    DEFAULT_OLLAMA_URL,
    LocalOllamaAnalyzer,
    _encode_image,
)
from aeyes.analysis.ollama_pass1_v3 import Pass1V3AnalyzerResult
from aeyes.analysis.pass1_evidence_v3 import parse_pass1_v3_analyzer_result
from aeyes.analysis.pass1_manifest_v3 import build_pass1_input_manifest
from aeyes.analysis.pass1_prompts_v3 import (
    PASS1_V3_SYSTEM_PROMPT,
    build_pass1_v3_user_prompt,
)
from aeyes.analysis.windows import AnalysisWindow
from aeyes.video.sampler import iter_sampled_frames
from aeyes.video.timestamps import TimeRange

DEFAULT_BUCKET_SIZES = (4, 8, 12, 16, 20, 24)
CSV_FIELDS = (
    "bucket_size",
    "repeat",
    "target_count",
    "context_count",
    "request_seconds",
    "total_duration_ms",
    "load_duration_ms",
    "prompt_eval_count",
    "prompt_eval_duration_ms",
    "eval_count",
    "eval_duration_ms",
    "base64_image_characters",
    "response_characters",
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


def parse_sizes(value: str) -> tuple[int, ...]:
    try:
        sizes = tuple(int(part.strip()) for part in value.split(","))
    except ValueError as exc:
        raise argparse.ArgumentTypeError("Use comma-separated positive integers.") from exc
    if not sizes or any(size < 2 for size in sizes) or len(set(sizes)) != len(sizes):
        raise argparse.ArgumentTypeError("Bucket sizes must be unique integers of at least 2.")
    return sizes


def nested_spaced(items: tuple, count: int) -> tuple:
    """Select a temporally spread subset that is nested as bucket size grows."""
    if count < 1 or count > len(items):
        raise ValueError(f"Cannot select {count} frames from {len(items)} candidates.")
    if count == 1:
        return (items[len(items) // 2],)
    selected = {0, len(items) - 1}
    while len(selected) < count:
        ordered = sorted(selected)
        gaps = [
            (right - left - 1, left, right)
            for left, right in pairwise(ordered)
            if right - left > 1
        ]
        if not gaps:
            break
        _, left, right = max(gaps, key=lambda gap: (gap[0], -gap[1]))
        selected.add((left + right) // 2)
    return tuple(items[index] for index in sorted(selected))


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
            (
                left + (thumb_width - thumb.width) // 2,
                top + (thumb_height - thumb.height) // 2,
            ),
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
    report = {**metadata, "results": records}
    (output / "bucket-benchmark.json").write_text(
        json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    with (output / "bucket-benchmark.csv").open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=CSV_FIELDS)
        writer.writeheader()
        for record in records:
            writer.writerow({field: record.get(field) for field in CSV_FIELDS})


def main() -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Compare local Ollama inference cost and v3 response validity across "
            "different Pass 1 image-bucket sizes. Uses the production v3 prompt."
        )
    )
    parser.add_argument("--media", required=True, type=Path, help="Local movie file.")
    parser.add_argument(
        "--start", required=True, type=decimal_argument, help="Window start in seconds."
    )
    parser.add_argument("--duration", type=decimal_argument, default=Decimal(15))
    parser.add_argument("--sample-rate", type=int, choices=(2, 4, 6, 12), default=4)
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--ollama-url", default=DEFAULT_OLLAMA_URL)
    parser.add_argument("--timeout", type=float, default=900)
    parser.add_argument("--context-frames", type=positive_int, default=2)
    parser.add_argument("--bucket-sizes", type=parse_sizes, default=DEFAULT_BUCKET_SIZES)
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
    if any(size <= args.context_frames for size in args.bucket_sizes):
        raise SystemExit("Every bucket size must exceed --context-frames.")

    end = args.start + args.duration
    time_range = TimeRange(args.start, end)
    print("AEyes Pass 1 v3 — image bucket-size diagnostic")
    print(f"Media: {media}")
    print(f"Model: {args.model}")
    print(f"Window: [{args.start}, {end}) seconds")
    print(f"Candidate sampling: {args.sample_rate} fps, software decoder")
    print(f"Bucket sizes: {', '.join(map(str, args.bucket_sizes))}")
    print(f"Context images held constant: {args.context_frames}")
    print(f"Repeats per bucket: {args.repeats}")
    print("Local-only: requests go only to the loopback Ollama API.")
    print("No Pass 1 run, manifest, or production configuration will be modified.")

    candidates = tuple(
        iter_sampled_frames(media, time_range, sample_rate=args.sample_rate, decoder="software")
    )
    if len(candidates) <= args.context_frames:
        raise SystemExit(
            f"Only {len(candidates)} candidate frames were decoded; "
            f"need more than {args.context_frames}."
        )
    target_candidates = candidates[: -args.context_frames]
    context_frames = candidates[-args.context_frames :]
    largest_target_count = max(args.bucket_sizes) - args.context_frames
    if largest_target_count > len(target_candidates):
        raise SystemExit(
            f"Largest bucket needs {largest_target_count} targets plus "
            f"{args.context_frames} context frames, but only {len(target_candidates)} "
            "target candidates are available. Increase duration or sample rate."
        )

    output = (
        args.output.expanduser().resolve()
        if args.output
        else PROJECT_ROOT
        / "test-results"
        / f"image-bucket-{datetime.now(UTC).strftime('%Y%m%dT%H%M%SZ')}"
    )
    output.mkdir(parents=True, exist_ok=True)

    # Reuse the project's loopback-only HTTP client and exact image encoder.
    # The v3 prompts/manifest are used directly; this diagnostic intentionally
    # tests capacities above the production cap without changing production code.
    client = LocalOllamaAnalyzer(
        base_url=args.ollama_url,
        model=args.model,
        timeout_seconds=args.timeout,
        max_images=max(args.bucket_sizes),
        image_max_side=DEFAULT_IMAGE_MAX_SIDE,
        jpeg_quality=DEFAULT_JPEG_QUALITY,
    )
    client.check_available()

    metadata = {
        "schema_version": 1,
        "created_at": datetime.now(UTC).isoformat(),
        "media": str(media),
        "model": args.model,
        "window": {"start_seconds": str(args.start), "end_seconds": str(end)},
        "sample_rate_fps": args.sample_rate,
        "decoder": "software",
        "candidate_frame_count": len(candidates),
        "context_frames": args.context_frames,
        "bucket_sizes": list(args.bucket_sizes),
        "repeats": args.repeats,
        "prompt": "Pass 1 v3 production system prompt and user prompt",
        "note": (
            "Benchmark-only request sizes; this deliberately bypasses the current "
            "production v3 12-image cap without changing production code."
        ),
    }
    records: list[dict[str, Any]] = []
    total_runs = len(args.bucket_sizes) * args.repeats
    run_number = 0

    for repeat in range(1, args.repeats + 1):
        sizes = list(args.bucket_sizes)
        offset = (repeat - 1) % len(sizes)
        sizes = sizes[offset:] + sizes[:offset]
        for bucket_size in sizes:
            run_number += 1
            target_count = bucket_size - args.context_frames
            targets = nested_spaced(target_candidates, target_count)
            selected_frames = tuple(
                sorted((*targets, *context_frames), key=lambda frame: frame.timestamp)
            )
            window = AnalysisWindow(index=0, time_range=time_range, frames=selected_frames)
            primary_end = context_frames[0].timestamp
            manifest = build_pass1_input_manifest(window, primary_region_end=primary_end)
            if len(manifest.frames) != bucket_size:
                raise RuntimeError("Manifest attachment count differs from requested bucket size.")

            sheet_path = output / f"bucket-{bucket_size:02d}-repeat-{repeat:02d}.png"
            save_contact_sheet(manifest.frames, sheet_path)
            encoded_images = [
                _encode_image(frame.image, DEFAULT_IMAGE_MAX_SIDE, DEFAULT_JPEG_QUALITY)
                for frame in manifest.frames
            ]
            payload = {
                "model": args.model,
                "stream": False,
                "format": "json",
                "think": False,
                "keep_alive": "10m",
                "options": {"temperature": 0},
                "messages": [
                    {"role": "system", "content": PASS1_V3_SYSTEM_PROMPT},
                    {
                        "role": "user",
                        "content": build_pass1_v3_user_prompt(manifest),
                        "images": encoded_images,
                    },
                ],
            }

            print(
                f"[{run_number}/{total_runs}] bucket={bucket_size} "
                f"(targets={target_count}, context={args.context_frames}) ...",
                flush=True,
            )
            started = time.perf_counter()
            raw_content = ""
            response: dict[str, Any] = {}
            validation = "error"
            assessment_records = qualifying = suspicious = 0
            category_counts: dict[str, int] = {}
            error = None
            try:
                response = client._request_json("POST", "/api/chat", payload)
                elapsed = time.perf_counter() - started
                message = response.get("message")
                if not isinstance(message, dict) or not isinstance(message.get("content"), str):
                    raise TypeError("Ollama response is missing message.content.")
                raw_content = message["content"]
                parsed = parse_pass1_v3_analyzer_result(
                    Pass1V3AnalyzerResult(raw_response=raw_content, manifest=manifest)
                )
                validation = "valid"
                assessment_records = len(parsed.frame_assessments)
                for frame_result in parsed.frame_assessments:
                    for assessment in frame_result.category_assessments:
                        category_counts[assessment.category.value] = (
                            category_counts.get(assessment.category.value, 0) + 1
                        )
                        if assessment.assessment.value == "qualifying":
                            qualifying += 1
                        elif assessment.assessment.value == "suspicious":
                            suspicious += 1
            except Exception as exc:  # noqa: BLE001 - preserve each failure and continue.
                elapsed = time.perf_counter() - started
                error = f"{type(exc).__name__}: {exc}"
                validation = "invalid" if raw_content else "error"
                print(f"  ERROR: {error}", flush=True)

            raw_path = output / f"bucket-{bucket_size:02d}-repeat-{repeat:02d}-response.txt"
            raw_path.write_text(raw_content, encoding="utf-8")
            record = {
                "bucket_size": bucket_size,
                "repeat": repeat,
                "target_count": target_count,
                "context_count": args.context_frames,
                "request_seconds": round(elapsed, 3),
                "total_duration_ms": milliseconds(response.get("total_duration")),
                "load_duration_ms": milliseconds(response.get("load_duration")),
                "prompt_eval_count": response.get("prompt_eval_count"),
                "prompt_eval_duration_ms": milliseconds(response.get("prompt_eval_duration")),
                "eval_count": response.get("eval_count"),
                "eval_duration_ms": milliseconds(response.get("eval_duration")),
                "base64_image_characters": sum(len(value) for value in encoded_images),
                "response_characters": len(raw_content),
                "validation": validation,
                "assessment_records": assessment_records,
                "qualifying_assessments": qualifying,
                "suspicious_assessments": suspicious,
                "category_assessments": category_counts,
                "raw_response_file": raw_path.name,
                "contact_sheet_file": sheet_path.name,
                "error": error,
            }
            records.append(record)
            write_reports(output, records, metadata)
            print(
                f"  {validation}; {elapsed:.1f}s; "
                f"prompt tokens={record['prompt_eval_count']}; "
                f"target assessments={assessment_records}; "
                f"qualifying={qualifying}; suspicious={suspicious}",
                flush=True,
            )

    print()
    print(f"Benchmark complete. Results: {output / 'bucket-benchmark.json'}")
    print(f"CSV summary: {output / 'bucket-benchmark.csv'}")
    print("Contact sheets and raw responses were saved alongside the reports.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
