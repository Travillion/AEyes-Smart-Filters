#!/usr/bin/env python
"""Compare scheduled software and D3D11VA frame selection on SDR/HDR clips.

Run from the repository root with the project virtual environment active:
    python tools/validate_scheduled_d3d11va.py

The D3D11VA sampler currently selects the Intel adapter (vendor_id=0x8086).
This script validates that configured path; it does not test NVIDIA NVDEC.

Selection equivalence is gated on source PTS/time-base and frame metadata.
RGB hashes are reported diagnostically, but are not required to match because
the software (PyAV) and D3D11VA (FFmpeg filter) paths normalize colors through
different implementations.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import platform
import subprocess
import traceback
from decimal import Decimal
from pathlib import Path

from aeyes.video.sampler import iter_scheduled_frames
from aeyes.video.sampling import ExplicitTimestampPolicy, UniformFpsPolicy
from aeyes.video.timestamps import TimeRange

CASES = {
    "ant-man": Path(r"E:\Movies\Ant-Man\Marvel's Ant-Man - Lossless.mkv"),
    "jaws": Path(r"E:\Movies\Jaws\Jaws.mkv"),
}
START = Decimal("166.007")
DURATION = Decimal(15)
SAMPLE_RATE = 6
EXPLICIT_OFFSETS = (
    Decimal("0.1"),
    Decimal("0.85"),
    Decimal("3.244"),
    Decimal("9.996"),
    Decimal("14.593"),
)


def frame_signature(frame) -> dict:
    return {
        "requested_timestamp": str(frame.requested_timestamp),
        "timestamp": str(frame.timestamp),
        "pts": frame.pts,
        "time_base": str(frame.time_base),
        "width": frame.width,
        "height": frame.height,
        "rgb_sha256": hashlib.sha256(frame.image.tobytes()).hexdigest(),
    }


def compare_frames(software: list, hardware: list) -> dict:
    software_rows = [frame_signature(frame) for frame in software]
    hardware_rows = [frame_signature(frame) for frame in hardware]
    selection_fields = (
        "requested_timestamp",
        "pts",
        "time_base",
        "width",
        "height",
    )
    selection_mismatches = []
    rgb_mismatch_count = 0
    timestamp_format_differences = 0

    if len(software_rows) != len(hardware_rows):
        selection_mismatches.append(
            {
                "field": "frame_count",
                "software": len(software_rows),
                "d3d11va": len(hardware_rows),
            }
        )

    for index, (left, right) in enumerate(zip(software_rows, hardware_rows)):
        for field in selection_fields:
            if left[field] != right[field]:
                selection_mismatches.append(
                    {
                        "index": index,
                        "field": field,
                        "software": left[field],
                        "d3d11va": right[field],
                    }
                )
        if left["rgb_sha256"] != right["rgb_sha256"]:
            rgb_mismatch_count += 1
        if left["timestamp"] != right["timestamp"]:
            # PTS and time_base above are the authoritative exact timestamp
            # representation. Decimal string formatting can differ harmlessly.
            timestamp_format_differences += 1

    selection_pass = not selection_mismatches
    return {
        "status": "PASS" if selection_pass else "MISMATCH",
        "selection_status": "PASS" if selection_pass else "MISMATCH",
        "software_frame_count": len(software_rows),
        "d3d11va_frame_count": len(hardware_rows),
        "source_frame_selection_matches": selection_pass,
        "rgb_hashes_match": rgb_mismatch_count == 0,
        "rgb_hash_mismatch_count": rgb_mismatch_count,
        "timestamp_string_format_difference_count": timestamp_format_differences,
        "selection_mismatches": selection_mismatches[:40],
        "software_frames": software_rows,
        "d3d11va_frames": hardware_rows,
    }


def command_output(command: list[str]) -> str | None:
    try:
        result = subprocess.run(
            command,
            capture_output=True,
            text=True,
            check=False,
            encoding="utf-8",
            errors="replace",
        )
        return (result.stdout or result.stderr).strip()
    except (OSError, subprocess.SubprocessError):
        return None


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--case",
        action="append",
        choices=tuple(CASES),
        help="Clip to test; repeat to select both. Defaults to both clips.",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=Path("artifacts/d3d11va-schedule-validation/report.json"),
    )
    args = parser.parse_args()

    selected_cases = args.case or list(CASES)
    output_path = args.output.expanduser().resolve()
    output_path.parent.mkdir(parents=True, exist_ok=True)
    time_range = TimeRange(START, START + DURATION)
    explicit_targets = tuple(START + offset for offset in EXPLICIT_OFFSETS)

    schedules = {
        "uniform_6fps": UniformFpsPolicy(SAMPLE_RATE).build_schedule(time_range),
        "irregular_explicit": ExplicitTimestampPolicy(explicit_targets).build_schedule(time_range),
    }

    report = {
        "environment": {
            "platform": platform.platform(),
            "python": platform.python_version(),
            "ffmpeg": command_output(["ffmpeg", "-version"]),
            "nvidia_smi": command_output(["nvidia-smi"]),
            "d3d11va_adapter": "Intel D3D11VA (vendor_id=0x8086), as configured by sampler",
            "rgb_hashes_are_gating": False,
            "rgb_hash_note": (
                "PyAV and FFmpeg D3D11VA use different normalization paths; "
                "hash differences are diagnostic, not selection failures."
            ),
        },
        "range": {
            "start_movie_seconds": str(START),
            "end_movie_seconds_exclusive": str(time_range.end),
            "duration_seconds": str(DURATION),
        },
        "cases": {},
    }
    overall_pass = True

    for case_name in selected_cases:
        media_path = CASES[case_name]
        case_result = {"media": str(media_path), "schedules": {}}
        report["cases"][case_name] = case_result

        if not media_path.is_file():
            case_result["status"] = "INPUT_ERROR"
            case_result["error"] = "Media file does not exist."
            overall_pass = False
            continue

        for schedule_name, schedule in schedules.items():
            result = {"status": "ERROR"}
            try:
                software_frames = list(
                    iter_scheduled_frames(media_path, schedule, decoder="software")
                )
                d3d11va_frames = list(
                    iter_scheduled_frames(media_path, schedule, decoder="d3d11va")
                )
                result = compare_frames(software_frames, d3d11va_frames)
            except Exception as exc:  # noqa: BLE001 -- report each decoder comparison independently.
                result = {
                    "status": "ERROR",
                    "error_type": type(exc).__name__,
                    "error": str(exc),
                    "traceback": traceback.format_exc(),
                }
            case_result["schedules"][schedule_name] = result
            if result["status"] != "PASS":
                overall_pass = False

        case_result["status"] = (
            "PASS"
            if all(row["status"] == "PASS" for row in case_result["schedules"].values())
            else "FAIL"
        )

    report["status"] = "PASS" if overall_pass else "FAIL"
    output_path.write_text(json.dumps(report, indent=2), encoding="utf-8")

    for case_name, case_result in report["cases"].items():
        print(f"{case_name}: {case_result['status']}")
        for schedule_name, result in case_result["schedules"].items():
            print(
                f"  {schedule_name}: {result['status']} "
                f"(software={result.get('software_frame_count', 'n/a')}, "
                f"D3D11VA={result.get('d3d11va_frame_count', 'n/a')}, "
                f"RGB hash differences={result.get('rgb_hash_mismatch_count', 'n/a')})"
            )
            for mismatch in result.get("selection_mismatches", [])[:3]:
                print(f"    selection mismatch: {mismatch}")
            if result.get("error"):
                print(f"    error: {result['error']}")
    print(f"\nD3D11VA SCHEDULE VALIDATION: {report['status']}")
    print(f"Report: {output_path}")
    return 0 if overall_pass else 1


if __name__ == "__main__":
    raise SystemExit(main())
