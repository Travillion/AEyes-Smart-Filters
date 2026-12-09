#!/usr/bin/env python
"""Compare the actual production D3D11VA sampler with software sampling.

This diagnostic deliberately calls iter_sampled_frames() rather than rebuilding
its FFmpeg command. It records requested/actual timestamps and source PTS for
both decoders so a discrepancy can be localized to the production sampling
path. It does not modify sampler behavior.

Built-in test cases:
  deja-vu  VC-1 SDR, the known surface-pool exhaustion range
  jaws     HEVC Dolby Vision, the known timing-discrepancy range
  ant-man  H.264 SDR, a representative common SDR codec
  dunkirk  HDR10, a non-Dolby-Vision HDR source

Example:
  python tools/diagnose_d3d11va_production.py --case jaws --case ant-man --case dunkirk --case deja-vu
  python tools/diagnose_d3d11va_production.py --case jaws --output-dir artifacts/d3d11va-production/jaws-rerun

The Deja Vu case exercises the unmodified production default. It does not add
-extra_hw_frames; compare its result with diagnose_d3d11va_minimal.py
--extra-hw-frames 32 to test the previously observed workaround separately.
"""
from __future__ import annotations

import argparse
import json
import traceback
from decimal import Decimal
from fractions import Fraction
from pathlib import Path

import av

from aeyes.video.probe import probe_media
from aeyes.video.sampler import iter_sampled_frames
from aeyes.video.timestamps import TimeRange

CASES = {
    "deja-vu": {
        "media": r"E:\Movies\Deja Vu\Deja Vu.mkv",
        "start": Decimal("2379.0505"),
        "duration": Decimal(15),
        "sample_rate": 6,
        "expected_codec_family": "VC-1",
        "expected_dynamic_range": "SDR",
    },
    "jaws": {
        "media": r"E:\Movies\Jaws\Jaws.mkv",
        "start": Decimal("166.007"),
        "duration": Decimal(15),
        "sample_rate": 6,
        "expected_codec_family": "HEVC",
        "expected_dynamic_range": "Dolby Vision (HDR)",
    },
    "ant-man": {
        "media": r"E:\Movies\Ant-Man\Marvel's Ant-Man - Lossless.mkv",
        "start": Decimal("166.007"),
        "duration": Decimal(15),
        "sample_rate": 6,
        "expected_codec_family": "H.264/AVC",
        "expected_dynamic_range": "SDR",
    },
    "dunkirk": {
        "media": r"E:\Movies\Dunkirk\Dunkirk.mkv",
        "start": Decimal("166.007"),
        "duration": Decimal(15),
        "sample_rate": 6,
        "expected_codec_family": "HEVC (verify from probe)",
        "expected_dynamic_range": "HDR10",
    },
}


def fraction_seconds(pts: int, time_base: Fraction) -> Decimal:
    value = Fraction(pts) * time_base
    return Decimal(value.numerator) / Decimal(value.denominator)


def frame_record(frame, timeline_origin: Decimal) -> dict:
    absolute_pts = fraction_seconds(frame.pts, frame.time_base)
    pts_movie_time = absolute_pts - timeline_origin
    return {
        "index": frame.index,
        "requested_seconds": str(frame.requested_timestamp),
        "actual_seconds": str(frame.timestamp),
        "timestamp_error_seconds": str(frame.timestamp_error),
        "source_pts": frame.pts,
        "source_time_base": str(frame.time_base),
        "pts_movie_seconds": str(pts_movie_time),
        "pts_matches_reported_timestamp": pts_movie_time == frame.timestamp,
        "width": frame.width,
        "height": frame.height,
        "image_shape": list(frame.image.shape),
        "image_dtype": str(frame.image.dtype),
        "image_is_rgb_uint8": (
            frame.image.ndim == 3
            and frame.image.shape[2] == 3
            and frame.image.dtype.name == "uint8"
        ),
    }


def run_decoder(media: Path, time_range: TimeRange, sample_rate: int, decoder: str):
    try:
        frames = list(
            iter_sampled_frames(
                media,
                time_range,
                sample_rate=sample_rate,
                decoder=decoder,
            )
        )
        return {
            "status": "PASS",
            "frame_count": len(frames),
            "frames": frames,
        }
    except Exception as exc:  # noqa: BLE001 -- include unexpected decoder failures in the report.
        return {
            "status": "ERROR",
            "error_type": type(exc).__name__,
            "error": str(exc),
            "traceback": traceback.format_exc(),
            "frame_count": 0,
            "frames": [],
        }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--case",
        action="append",
        choices=tuple(CASES),
        required=True,
        help="Built-in media case; repeat to run multiple cases.",
    )
    parser.add_argument("--output-dir", type=Path)
    args = parser.parse_args()

    root = args.output_dir.expanduser().resolve() if args.output_dir else (
        Path("artifacts/d3d11va-production")
    )
    root.mkdir(parents=True, exist_ok=True)
    summaries = []
    overall_status = "PASS"

    for case_name in args.case:
        config = CASES[case_name]
        media = Path(config["media"]).expanduser().resolve()
        case_dir = root / case_name
        case_dir.mkdir(parents=True, exist_ok=True)
        if not media.is_file():
            summary = {
                "case": case_name,
                "media": str(media),
                "status": "INPUT_ERROR",
                "error": "Media file does not exist.",
            }
            (case_dir / "report.json").write_text(
                json.dumps(summary, indent=2), encoding="utf-8"
            )
            summaries.append(summary)
            overall_status = "ERROR"
            continue

        info = probe_media(media)
        video = info.primary_video
        if video is None:
            summary = {
                "case": case_name,
                "media": str(media),
                "status": "INPUT_ERROR",
                "error": "No primary video stream was found.",
            }
            (case_dir / "report.json").write_text(
                json.dumps(summary, indent=2), encoding="utf-8"
            )
            summaries.append(summary)
            overall_status = "ERROR"
            continue

        start = config["start"]
        end = start + config["duration"]
        rate = config["sample_rate"]
        time_range = TimeRange(start, end)
        expected = []
        requested = start
        interval = Decimal(1) / Decimal(rate)
        while requested < end:
            expected.append(requested)
            requested += interval

        with av.open(str(media), mode="r") as container:
            stream = container.streams.video[0]
            if container.start_time is not None:
                origin = Decimal(container.start_time) / Decimal(av.time_base)
            elif stream.start_time is not None and stream.time_base:
                origin = (
                    Decimal(stream.start_time)
                    * Decimal(stream.time_base.numerator)
                    / Decimal(stream.time_base.denominator)
                )
            else:
                origin = Decimal(0)
            source_time_base = str(stream.time_base) if stream.time_base else None

        software = run_decoder(media, time_range, rate, "software")
        hardware = run_decoder(media, time_range, rate, "d3d11va")

        software_frames = software.pop("frames")
        hardware_frames = hardware.pop("frames")
        software_records = [frame_record(frame, origin) for frame in software_frames]
        hardware_records = [frame_record(frame, origin) for frame in hardware_frames]

        comparisons = []
        for index, target in enumerate(expected):
            sw = software_frames[index] if index < len(software_frames) else None
            hw = hardware_frames[index] if index < len(hardware_frames) else None
            delta = None
            pts_equal = None
            if sw is not None and hw is not None:
                delta = hw.timestamp - sw.timestamp
                pts_equal = (
                    Fraction(hw.pts) * hw.time_base
                    == Fraction(sw.pts) * sw.time_base
                )
            comparisons.append({
                "sample_index": index,
                "requested_seconds": str(target),
                "software_actual_seconds": str(sw.timestamp) if sw else None,
                "hardware_reported_requested_seconds": (
                    str(hw.requested_timestamp) if hw else None
                ),
                "hardware_actual_seconds": str(hw.timestamp) if hw else None,
                "hardware_minus_software_seconds": str(delta) if delta is not None else None,
                "source_pts_exact_match": pts_equal,
            })

        checks = {
            "software_returned_expected_count": len(software_frames) == len(expected),
            "hardware_returned_expected_count": len(hardware_frames) == len(expected),
            "software_pts_reconstruct_reported_timestamp": all(
                row["pts_matches_reported_timestamp"] for row in software_records
            ),
            "hardware_pts_reconstruct_reported_timestamp": all(
                row["pts_matches_reported_timestamp"] for row in hardware_records
            ),
            "hardware_and_software_pts_match_by_sample_index": (
                len(software_frames) == len(expected)
                and len(hardware_frames) == len(expected)
                and all(row["source_pts_exact_match"] for row in comparisons)
            ),
            "hardware_rgb_uint8": all(
                row["image_is_rgb_uint8"] for row in hardware_records
            ),
        }
        case_status = (
            "PASS"
            if software["status"] == "PASS"
            and hardware["status"] == "PASS"
            and all(checks.values())
            else "DIFFERENCE_OR_ERROR"
        )
        if case_status != "PASS":
            overall_status = "DIFFERENCE_OR_ERROR"

        report = {
            "status": case_status,
            "case": case_name,
            "media": str(media),
            "video": {
                "codec": video.codec,
                "stream_index": video.index,
                "pixel_format": video.pixel_format,
                "width": video.width,
                "height": video.height,
                "color_transfer": video.color_transfer,
                "is_hdr": video.is_hdr,
                "source_time_base": source_time_base,
                "timeline_origin_seconds": str(origin),
            },
            "expected_profile": {
                "codec_family": config["expected_codec_family"],
                "dynamic_range": config["expected_dynamic_range"],
            },
            "range": {
                "start_movie_seconds": str(start),
                "end_movie_seconds_exclusive": str(end),
                "duration_seconds": str(config["duration"]),
                "sample_rate": rate,
                "expected_sample_count": len(expected),
            },
            "software": {
                **software,
                "frames": software_records,
            },
            "hardware_production_sampler": {
                **hardware,
                "frames": hardware_records,
            },
            "sample_comparison": comparisons,
            "checks": checks,
            "interpretation": [
                "This invokes the actual production iter_sampled_frames() implementation for both decoders.",
                "A hardware error on Deja Vu is the production-default result; the separate +32-frame workaround is not injected into production.",
                "If the hardware sample count is short, compare its first differing source PTS with the software row at the same requested index.",
                "If hardware PTS matches software but the displayed timestamp differs, investigate timestamp reconstruction; if PTS differs, investigate selection/decode.",
            ],
        }
        report_path = case_dir / "report.json"
        report_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
        summary = {
            "case": case_name,
            "status": case_status,
            "codec": video.codec,
            "is_hdr": video.is_hdr,
            "expected": len(expected),
            "software": len(software_frames),
            "hardware_production": len(hardware_frames),
            "software_status": software["status"],
            "hardware_status": hardware["status"],
            "checks": checks,
            "output_directory": str(case_dir),
            "report": str(report_path),
        }
        summaries.append(summary)
        print(json.dumps(summary, indent=2))

    combined = {
        "status": overall_status,
        "cases": summaries,
    }
    combined_path = root / "summary.json"
    combined_path.write_text(json.dumps(combined, indent=2), encoding="utf-8")
    print(f"\nPRODUCTION SAMPLER DIAGNOSTIC: {overall_status}")
    print(f"Combined summary: {combined_path}")
    return 0 if overall_status == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
