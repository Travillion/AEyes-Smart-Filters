from __future__ import annotations

import argparse
import csv
import json
import time
from collections.abc import Iterable
from decimal import Decimal
from pathlib import Path

from aeyes.analysis.ollama import LocalOllamaAnalyzer
from aeyes.analysis.selection import (
    diversity_aware_frames,
    evenly_spaced_frames,
    sharpness_aware_frames,
)
from aeyes.analysis.windows import AnalysisWindow
from aeyes.video.sampler import iter_sampled_frames
from aeyes.video.timestamps import TimeRange

WINDOW_SECONDS = (15, 12, 9)
SELECTORS = {
    "even": evenly_spaced_frames,
    "sharpness": sharpness_aware_frames,
    "diversity": diversity_aware_frames,
}


def _load_completed(path: Path) -> set[tuple[str, int, str]]:
    if not path.exists():
        return set()
    completed: set[tuple[str, int, str]] = set()
    with path.open("r", encoding="utf-8") as source:
        for line in source:
            if not line.strip():
                continue
            record = json.loads(line)
            completed.add(
                (record["case_id"], int(record["window_seconds"]), record["selector"])
            )
    return completed


def _finding_data(findings: Iterable) -> list[dict[str, object]]:
    return [
        {
            "category": finding.category,
            "subcategory": finding.subcategory,
            "start": str(finding.time_range.start),
            "end": str(finding.time_range.end),
            "confidence": str(finding.confidence),
            "description": finding.description,
            "evidence_frames": [
                {
                    "sample_index": frame.sample_index,
                    "timestamp": str(frame.timestamp),
                }
                for frame in finding.evidence_frames
            ],
        }
        for finding in findings
    ]


def _write_summary(results_path: Path, summary_path: Path) -> None:
    columns = (
        "case_id",
        "expected",
        "window_seconds",
        "selector",
        "model",
        "sample_rate",
        "candidate_count",
        "selected_count",
        "selected_timestamps",
        "elapsed_seconds",
        "status",
        "finding_count",
        "categories",
        "error",
    )
    with results_path.open("r", encoding="utf-8") as source, summary_path.open(
        "w", encoding="utf-8", newline=""
    ) as destination:
        writer = csv.DictWriter(destination, fieldnames=columns)
        writer.writeheader()
        for line in source:
            if not line.strip():
                continue
            record = json.loads(line)
            findings = record.get("findings", [])
            writer.writerow(
                {
                    "case_id": record["case_id"],
                    "expected": record["expected"],
                    "window_seconds": record["window_seconds"],
                    "selector": record["selector"],
                    "model": record["model"],
                    "sample_rate": record["sample_rate"],
                    "candidate_count": record.get("candidate_count", ""),
                    "selected_count": len(record.get("selected_timestamps", [])),
                    "selected_timestamps": ";".join(record.get("selected_timestamps", [])),
                    "elapsed_seconds": record.get("elapsed_seconds", ""),
                    "status": record["status"],
                    "finding_count": len(findings),
                    "categories": ";".join(
                        sorted({finding["category"] for finding in findings})
                    ),
                    "error": record.get("error", ""),
                }
            )


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Compare AEyes window durations and local frame-selection strategies."
    )
    parser.add_argument(
        "--manifest",
        type=Path,
        default=Path("experiments/window-frame-selection/cases.json"),
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=Path("artifacts/window-frame-selection-benchmark"),
    )
    parser.add_argument("--model", default="gemma4:12b")
    parser.add_argument("--sample-rate", type=int, default=None)
    parser.add_argument("--decoder", choices=("d3d11va", "software"), default="d3d11va")
    parser.add_argument("--timeout", type=float, default=300)
    parser.add_argument(
        "--num-ctx",
        type=int,
        default=8192,
        help="Ollama context window in tokens (default: 8192).",
    )
    parser.add_argument("--case-id", action="append", dest="case_ids")
    parser.add_argument(
        "--fresh",
        action="store_true",
        help="Discard the existing JSONL results and start a new experiment.",
    )
    args = parser.parse_args()

    manifest = json.loads(args.manifest.read_text(encoding="utf-8"))
    sample_rate = args.sample_rate or int(manifest.get("sample_rate", 6))
    cases = manifest["cases"]
    if args.case_ids:
        requested = set(args.case_ids)
        cases = [case for case in cases if case["id"] in requested]
        missing = requested - {case["id"] for case in cases}
        if missing:
            parser.error(f"Unknown case IDs: {', '.join(sorted(missing))}")

    args.output_dir.mkdir(parents=True, exist_ok=True)
    results_path = args.output_dir / "results.jsonl"
    summary_path = args.output_dir / "summary.csv"
    if args.fresh and results_path.exists():
        results_path.unlink()

    completed = _load_completed(results_path)
    analyzers = {
        name: LocalOllamaAnalyzer(
            model=args.model,
            timeout_seconds=args.timeout,
            max_images=12,
            image_max_side=1280,
            jpeg_quality=90,
            frame_selector=selector,
            context_length=args.num_ctx,
        )
        for name, selector in SELECTORS.items()
    }
    next(iter(analyzers.values())).check_available()

    total = len(cases) * len(WINDOW_SECONDS) * len(SELECTORS)
    run_number = 0
    with results_path.open("a", encoding="utf-8") as output:
        for case_index, case in enumerate(cases):
            media_path = Path(case["media_path"])
            anchor = Decimal(str(case["anchor_timestamp"]))
            longest = TimeRange(anchor - Decimal("7.5"), anchor + Decimal("7.5"))
            print(f"\n[{case['id']}] Sampling {media_path} around {anchor}s ...")
            try:
                sampled_frames = tuple(
                    iter_sampled_frames(
                        media_path,
                        longest,
                        sample_rate=sample_rate,
                        decoder=args.decoder,
                    )
                )
            except Exception as exc:
                print(f"  Sampling failed: {exc}")
                for duration in WINDOW_SECONDS:
                    for selector_name in SELECTORS:
                        key = (case["id"], duration, selector_name)
                        if key in completed:
                            continue
                        record = {
                            "case_id": case["id"],
                            "expected": case["expected"],
                            "window_seconds": duration,
                            "selector": selector_name,
                            "model": args.model,
                            "sample_rate": sample_rate,
                            "status": "sampling_error",
                            "error": str(exc),
                        }
                        output.write(json.dumps(record) + "\n")
                        output.flush()
                        completed.add(key)
                continue

            for window_index, duration in enumerate(WINDOW_SECONDS):
                half = Decimal(duration) / Decimal(2)
                start, end = anchor - half, anchor + half
                candidates = tuple(
                    frame
                    for frame in sampled_frames
                    if start <= frame.timestamp < end
                )
                window = AnalysisWindow(
                    index=0,
                    time_range=TimeRange(start, end),
                    frames=candidates,
                )
                selector_order = list(SELECTORS)
                rotation = (case_index + window_index) % len(selector_order)
                selector_order = selector_order[rotation:] + selector_order[:rotation]

                for selector_name in selector_order:
                    key = (case["id"], duration, selector_name)
                    if key in completed:
                        continue
                    run_number += 1
                    selector = analyzers[selector_name]
                    selected = selector.frame_selector(candidates, selector.max_images)
                    started = time.perf_counter()
                    status = "ok"
                    error = None
                    findings = ()
                    try:
                        findings = selector.analyze(window)
                    except Exception as exc:
                        status = "error"
                        error = f"{type(exc).__name__}: {exc}"
                    elapsed = time.perf_counter() - started
                    record = {
                        "case_id": case["id"],
                        "expected": case["expected"],
                        "reference": case["reference"],
                        "window_seconds": duration,
                        "window_start": str(start),
                        "window_end": str(end),
                        "selector": selector_name,
                        "model": args.model,
                        "sample_rate": sample_rate,
                        "candidate_count": len(candidates),
                        "selected_sample_indices": [frame.index for frame in selected],
                        "selected_timestamps": [str(frame.timestamp) for frame in selected],
                        "elapsed_seconds": round(elapsed, 3),
                        "status": status,
                        "findings": _finding_data(findings),
                        "error": error,
                    }
                    output.write(json.dumps(record) + "\n")
                    output.flush()
                    completed.add(key)
                    print(
                        f"  {run_number}/{total}: {duration}s / {selector_name}: "
                        f"{status}, {len(findings)} finding(s), {elapsed:.1f}s"
                    )

    _write_summary(results_path, summary_path)
    print(f"\nResults: {results_path}")
    print(f"Summary: {summary_path}")
    print("Review findings against the case reference and the AEyes taxonomy; do not")
    print("treat the manifest's expected labels as an automatic model-quality score.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
