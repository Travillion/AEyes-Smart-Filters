#!/usr/bin/env python
"""Compare D3D11VA metadata-only selection with software frame selection.

Run from the repository root:
    python tools/validate_d3d11va_metadata.py "E:\\Movies\\Jaws\\Jaws.mkv"

The experiment uses D3D11VA select+showinfo with a null output. It does not
download frames, normalize pixels, or allocate RGB images. It validates the
configured Intel D3D11VA adapter (vendor_id=0x8086), not NVIDIA NVDEC.
"""

from __future__ import annotations

import argparse
import json
import platform
import time
from decimal import Decimal
from hashlib import sha256
from pathlib import Path

from aeyes.video.d3d11va_metadata import iter_d3d11va_scheduled_frame_metadata
from aeyes.video.sampler import iter_scheduled_frame_metadata, iter_scheduled_frames
from aeyes.video.sampling import UniformFpsPolicy
from aeyes.video.timestamps import TimeRange


def signature(frame) -> tuple:
    return (
        frame.requested_timestamp,
        frame.pts,
        frame.time_base,
        frame.width,
        frame.height,
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("media", type=Path, help="Local SDR or HDR test clip")
    parser.add_argument("--start", type=Decimal, default=Decimal("166.007"))
    parser.add_argument("--duration", type=Decimal, default=Decimal(15))
    parser.add_argument("--sample-rate", type=int, choices=(2, 4, 6, 12), default=6)
    parser.add_argument(
        "--output",
        type=Path,
        default=Path("artifacts/d3d11va-metadata-validation/report.json"),
    )
    parser.add_argument(
        "--verify-image-route", action="store_true",
        help="Compare two bounded production D3D11VA image extractions with the metadata route.",
    )
    args = parser.parse_args()

    media = args.media.expanduser().resolve()
    if not media.is_file():
        parser.error(f"Media file does not exist: {media}")
    time_range = TimeRange(args.start, args.start + args.duration)
    schedule = UniformFpsPolicy(args.sample_rate).build_schedule(time_range)

    started = time.perf_counter()
    software = list(iter_scheduled_frames(media, schedule, decoder="software"))
    software_seconds = time.perf_counter() - started

    started = time.perf_counter()
    software_metadata = list(iter_scheduled_frame_metadata(media, schedule, decoder="software"))
    software_metadata_seconds = time.perf_counter() - started

    started = time.perf_counter()
    metadata = list(iter_d3d11va_scheduled_frame_metadata(media, schedule))
    metadata_seconds = time.perf_counter() - started

    expected = [signature(frame) for frame in software]
    software_metadata_signatures = [signature(frame) for frame in software_metadata]
    actual = [signature(frame) for frame in metadata]
    mismatches = []
    if software_metadata_signatures != expected:
        mismatches.append(
            {
                "field": "software_metadata_vs_image_sampling",
                "software_image_count": len(expected),
                "software_metadata_count": len(software_metadata_signatures),
            }
        )
    if len(expected) != len(actual):
        mismatches.append(
            {
                "field": "frame_count",
                "software": len(expected),
                "d3d11va_metadata": len(actual),
            }
        )
    for index, (left, right) in enumerate(zip(expected, actual)):
        if left != right:
            mismatches.append(
                {
                    "index": index,
                    "software": [str(value) for value in left],
                    "d3d11va_metadata": [str(value) for value in right],
                }
            )

    hardware_image_route = None
    if args.verify_image_route:
        observations = []
        for _ in range(2):
            images = list(iter_scheduled_frames(media, schedule, decoder="d3d11va"))
            observations.append([
                (signature(frame), sha256(frame.image.tobytes()).hexdigest()) for frame in images
            ])
        first, second = observations
        metadata_matches = [timing for timing, _ in first] == actual
        replay_matches = first == second
        hardware_image_route = {
            "frames": len(first),
            "metadata_matches": metadata_matches,
            "same_decoder_rgb_replay_matches": replay_matches,
        }
        if not metadata_matches:
            mismatches.append({"field": "d3d11va_image_vs_metadata_selection"})
        if not replay_matches:
            mismatches.append({"field": "d3d11va_image_route_replay"})

    report = {
        "status": "PASS" if not mismatches else "MISMATCH",
        "media": str(media),
        "environment": {
            "platform": platform.platform(),
            "d3d11va_adapter": "Intel D3D11VA (vendor_id=0x8086)",
        },
        "schedule": {
            "start": str(time_range.start),
            "end_exclusive": str(time_range.end),
            "sample_rate": args.sample_rate,
            "target_count": len(schedule.targets),
        },
        "software": {
            "frame_count": len(software),
            "elapsed_seconds": software_seconds,
        },
        "software_metadata_prepass": {
            "frame_count": len(software_metadata),
            "elapsed_seconds": software_metadata_seconds,
            "rgb_downloads": 0,
            "normalization": False,
        },
        "d3d11va_metadata": {
            "frame_count": len(metadata),
            "elapsed_seconds": metadata_seconds,
            "rgb_downloads": 0,
            "normalization": False,
        },
        "d3d11va_image_route": hardware_image_route,
        "source_frame_selection_matches": not mismatches,
        "mismatches": mismatches[:40],
    }

    output = args.output.expanduser().resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(f"Software image sampling: {len(software)} ({software_seconds:.3f}s)")
    print(f"Software metadata prepass: {len(software_metadata)} ({software_metadata_seconds:.3f}s)")
    print(f"D3D11VA metadata prepass: {len(metadata)} ({metadata_seconds:.3f}s)")
    print(f"Exact source-frame metadata parity: {'PASS' if not mismatches else 'FAIL'}")
    print(f"Report: {output}")
    return 0 if not mismatches else 1


if __name__ == "__main__":
    raise SystemExit(main())
