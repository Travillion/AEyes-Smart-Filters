#!/usr/bin/env python
"""Benchmark baseline sampling against production bounded selective transfer.

Example:
    python tools/benchmark_selective_transfer.py "E:\\Movies\\Jaws\\Jaws.mkv"

The diagnostic compares the current all-candidate D3D11VA image pass with:
D3D11VA metadata-only pass -> exact per-window plan -> selective D3D11VA image
pass -> bounded chronological image batches -> per-window routing. The selective
path uses the same batch helper as the production D3D11VA Pass 1 orchestrator.
"""

from __future__ import annotations

import argparse
import json
import platform
import time
import traceback
from decimal import Decimal
from pathlib import Path

from aeyes.analysis.sampling_plan import (
    FrameKey,
    plan_initial_frame_transfer,
    select_evenly_spaced_indices,
)
from aeyes.analysis.selective_transfer import (
    DEFAULT_MAX_INITIAL_IMAGES_PER_BATCH,
    iter_selective_analysis_windows,
)
from aeyes.analysis.windows import iter_analysis_windows
from aeyes.video.d3d11va_metadata import iter_d3d11va_scheduled_frame_metadata
from aeyes.video.probe import probe_media
from aeyes.video.sampler import (
    MAX_EXPLICIT_D3D11VA_TARGETS,
    iter_scheduled_frames,
)
from aeyes.video.sampling import UniformFpsPolicy
from aeyes.video.timestamps import TimeRange


def keys(frames) -> tuple[FrameKey, ...]:
    return tuple(FrameKey(frame.pts, frame.time_base) for frame in frames)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("media", type=Path, help="Local SDR or HDR movie file")
    parser.add_argument("--start", type=Decimal, default=Decimal("166.007"))
    parser.add_argument("--duration", type=Decimal, default=Decimal(15))
    parser.add_argument("--sample-rate", type=int, choices=(2, 4, 6, 12), default=6)
    parser.add_argument("--window-seconds", type=Decimal, default=Decimal(15))
    parser.add_argument("--overlap-seconds", type=Decimal, default=Decimal(3))
    parser.add_argument("--image-budget", type=int, default=12)
    parser.add_argument(
        "--max-initial-images-per-batch",
        type=int,
        default=DEFAULT_MAX_INITIAL_IMAGES_PER_BATCH,
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=Path("artifacts/selective-transfer-benchmark/report.json"),
    )
    args = parser.parse_args()

    media = args.media.expanduser().resolve()
    if not media.is_file():
        parser.error(f"Media file does not exist: {media}")
    info = probe_media(media)
    if info.duration is None:
        parser.error("FFprobe could not determine the movie duration.")
    end = args.start + args.duration
    if args.start < 0 or end > info.duration:
        parser.error("The requested test range must fall inside the movie.")
    time_range = TimeRange(args.start, end)
    candidate_schedule = UniformFpsPolicy(args.sample_rate).build_schedule(time_range)

    video_info = info.primary_video
    report = {
        "media": str(media),
        "source": {
            "duration_seconds": str(info.duration),
            "primary_video": None
            if video_info is None
            else {
                "stream_index": video_info.index,
                "codec": video_info.codec,
                "width": video_info.width,
                "height": video_info.height,
                "frame_rate": str(video_info.frame_rate) if video_info.frame_rate else None,
                "pixel_format": video_info.pixel_format,
                "color_transfer": video_info.color_transfer,
                "color_primaries": video_info.color_primaries,
                "color_space": video_info.color_space,
                "bits_per_raw_sample": video_info.bits_per_raw_sample,
                "is_hdr": video_info.is_hdr,
            },
        },
        "environment": {
            "platform": platform.platform(),
            "d3d11va_adapter": "Intel D3D11VA (vendor_id=0x8086)",
            "decoder": "d3d11va",
        },
        "configuration": {
            "start": str(args.start),
            "end_exclusive": str(end),
            "sample_rate": args.sample_rate,
            "window_seconds": str(args.window_seconds),
            "overlap_seconds": str(args.overlap_seconds),
            "image_budget": args.image_budget,
            "candidate_count": len(candidate_schedule.targets),
            "max_selective_schedule_targets": MAX_EXPLICIT_D3D11VA_TARGETS,
            "max_initial_images_per_batch": args.max_initial_images_per_batch,
        },
    }

    try:
        # Baseline: current behavior normalizes/transfers every candidate frame.
        started = time.perf_counter()
        baseline_frames = list(iter_scheduled_frames(media, candidate_schedule, decoder="d3d11va"))
        baseline_seconds = time.perf_counter() - started
        baseline_windows = tuple(
            iter_analysis_windows(
                baseline_frames,
                movie_duration=info.duration,
                window_seconds=args.window_seconds,
                overlap_seconds=args.overlap_seconds,
                start_seconds=args.start,
                end_seconds=end,
            )
        )
        baseline_selected = []
        for window in baseline_windows:
            ordered = tuple(sorted(window.frames, key=lambda frame: frame.timestamp))
            indices = select_evenly_spaced_indices(len(ordered), args.image_budget)
            baseline_selected.append(tuple(ordered[index] for index in indices))
        baseline_keys = tuple(keys(frames) for frames in baseline_selected)

        # Candidate: metadata-only discovery, exact per-window plan, then bounded
        # chronological image batches using the production helper.
        started = time.perf_counter()
        metadata = tuple(iter_d3d11va_scheduled_frame_metadata(media, candidate_schedule))
        metadata_seconds = time.perf_counter() - started
        metadata_windows = tuple(
            iter_analysis_windows(
                metadata,
                movie_duration=info.duration,
                window_seconds=args.window_seconds,
                overlap_seconds=args.overlap_seconds,
                start_seconds=args.start,
                end_seconds=end,
            )
        )
        plan = plan_initial_frame_transfer(metadata_windows, image_budget=args.image_budget)
        report["configuration"]["analysis_window_count"] = len(metadata_windows)
        report["configuration"]["selective_schedule_target_count"] = len(plan.schedule.targets)

        started = time.perf_counter()
        routed_windows = tuple(
            iter_selective_analysis_windows(
                media,
                metadata_windows,
                decoder="d3d11va",
                image_budget=args.image_budget,
                max_images_per_batch=args.max_initial_images_per_batch,
            )
        )
        selective_image_seconds = time.perf_counter() - started
        routed_keys = tuple(keys(window.frames) for window in routed_windows)

        parity = baseline_keys == routed_keys
        baseline_rgb_bytes = sum(frame.image.nbytes for frame in baseline_frames)
        # The same image object is shared by windows within one batch. A source
        # frame re-read at a batch boundary has a distinct image object and is
        # therefore counted as another actual image transfer.
        transferred_images = {
            id(frame.image): frame for window in routed_windows for frame in window.frames
        }
        selective_rgb_bytes = sum(frame.image.nbytes for frame in transferred_images.values())
        baseline_unique_selected = {key for window_keys in baseline_keys for key in window_keys}
        candidate_unique_selected = {frame.key for frame in plan.frames}

        report.update(
            {
                "status": "PASS" if parity else "MISMATCH",
                "per_window_source_frame_parity": parity,
                "baseline": {
                    "elapsed_seconds": round(baseline_seconds, 4),
                    "candidate_frames_normalized": len(baseline_frames),
                    "per_window_selected_counts": [len(row) for row in baseline_keys],
                    "unique_initial_images": len(baseline_unique_selected),
                    "normalized_rgb_bytes": baseline_rgb_bytes,
                },
                "selective": {
                    "metadata_elapsed_seconds": round(metadata_seconds, 4),
                    "image_pass_elapsed_seconds": round(selective_image_seconds, 4),
                    "total_elapsed_seconds": round(metadata_seconds + selective_image_seconds, 4),
                    "metadata_frames": len(metadata),
                    "unique_initial_images": len(candidate_unique_selected),
                    "transferred_image_count": len(transferred_images),
                    "max_initial_images_per_batch": args.max_initial_images_per_batch,
                    "per_window_selected_counts": [len(window.frames) for window in routed_windows],
                    "normalized_rgb_bytes": selective_rgb_bytes,
                },
                "improvement": {
                    "elapsed_seconds_saved": round(
                        baseline_seconds - metadata_seconds - selective_image_seconds, 4
                    ),
                    "elapsed_percent_saved": round(
                        100
                        * (baseline_seconds - metadata_seconds - selective_image_seconds)
                        / baseline_seconds,
                        2,
                    )
                    if baseline_seconds
                    else None,
                    "normalized_rgb_bytes_saved": baseline_rgb_bytes - selective_rgb_bytes,
                    "normalized_rgb_bytes_percent_saved": round(
                        100 * (baseline_rgb_bytes - selective_rgb_bytes) / baseline_rgb_bytes,
                        2,
                    )
                    if baseline_rgb_bytes
                    else None,
                    "faster_end_to_end": metadata_seconds + selective_image_seconds
                    < baseline_seconds,
                },
                "baseline_per_window_keys": [
                    [[key.pts, str(key.time_base)] for key in row] for row in baseline_keys
                ],
                "selective_per_window_keys": [
                    [[key.pts, str(key.time_base)] for key in row] for row in routed_keys
                ],
            }
        )
    except Exception as exc:  # noqa: BLE001 -- persist unexpected benchmark failures.
        report.update(
            {
                "status": "ERROR",
                "error_type": type(exc).__name__,
                "error": str(exc),
                "traceback": traceback.format_exc(),
            }
        )

    output = args.output.expanduser().resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, indent=2), encoding="utf-8")

    print(f"Selective-transfer benchmark: {report['status']}")
    if report["status"] == "PASS":
        baseline = report["baseline"]
        selective = report["selective"]
        improvement = report["improvement"]
        print(
            f"Baseline: {baseline['elapsed_seconds']:.3f}s, "
            f"{baseline['candidate_frames_normalized']} candidate images"
        )
        print(
            f"Selective: {selective['total_elapsed_seconds']:.3f}s "
            f"(metadata {selective['metadata_elapsed_seconds']:.3f}s + "
            f"image pass {selective['image_pass_elapsed_seconds']:.3f}s), "
            f"{selective['unique_initial_images']} unique images"
        )
        print(
            f"End-to-end time saved: {improvement['elapsed_seconds_saved']:.3f}s "
            f"({improvement['elapsed_percent_saved']:.1f}%)"
        )
        print(
            "Normalized RGB payload saved: "
            f"{improvement['normalized_rgb_bytes_percent_saved']:.1f}%"
        )
        if not improvement["faster_end_to_end"]:
            print("NOTE: Source-frame parity passed, but the two-pass path was not faster.")
    else:
        print(report.get("error", "Per-window source-frame parity failed."))
    print(f"Report: {output}")
    return 0 if report["status"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
