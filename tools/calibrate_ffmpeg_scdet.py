from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from aeyes.analysis.ffmpeg_scdet_runner import run_scdet
from aeyes.analysis.scdet_calibration import compare_timestamps_one_to_one


def _decimal(value: Decimal) -> str:
    return format(value, "f")


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Compare FFmpeg scdet hard-cut candidates against a timestamp reference."
    )
    parser.add_argument("--movie", required=True, type=Path, help="Local source movie.")
    parser.add_argument(
        "--reference",
        type=Path,
        default=ROOT / "tests" / "fixtures" / "hard-cut-reference.json",
        help="JSON reference containing hard_cuts[].timestamp.",
    )
    parser.add_argument("--start", type=Decimal, default=Decimal("4919"))
    parser.add_argument("--duration", type=Decimal, default=Decimal("62"))
    parser.add_argument(
        "--threshold",
        type=Decimal,
        action="append",
        dest="thresholds",
        help="Threshold to test; repeat this option. Defaults to 2, 3, and 5.",
    )
    parser.add_argument("--tolerance", type=Decimal, default=Decimal("0.250"))
    parser.add_argument("--max-frame-gap", type=int, default=2)
    parser.add_argument(
        "--output",
        type=Path,
        default=Path("artifacts") / "scdet-calibration",
        help="Directory for the JSON report.",
    )
    parser.add_argument("--ffmpeg", help="Optional path to ffmpeg.exe.")
    parser.add_argument("--ffprobe", help="Optional path to ffprobe.exe.")
    parser.add_argument("--stream-index", type=int)
    parser.add_argument("--timeout", type=float, default=900)
    return parser.parse_args()


def _detection_payload(cluster) -> dict[str, object]:
    return {
        "timestamp": _decimal(cluster.representative.timestamp),
        "frame_number_local": cluster.representative.frame_number,
        "pts": cluster.representative.pts,
        "time_base": (
            f"{cluster.representative.time_base.numerator}/"
            f"{cluster.representative.time_base.denominator}"
        ),
        "representative_score": cluster.representative.score,
        "raw_detections": [
            {
                "timestamp": _decimal(item.timestamp),
                "frame_number_local": item.frame_number,
                "pts": item.pts,
                "score": item.score,
                "scdet_time": _decimal(item.scdet_time),
            }
            for item in cluster.detections
        ],
    }


def main() -> int:
    args = _parse_args()
    thresholds: Sequence[Decimal] = args.thresholds or (
        Decimal("2"),
        Decimal("3"),
        Decimal("5"),
    )
    if args.start < 0 or args.duration <= 0 or args.tolerance < 0:
        raise SystemExit("Start, duration, and tolerance must be non-negative (duration positive).")
    if not thresholds or any(value < 0 for value in thresholds):
        raise SystemExit("At least one non-negative threshold is required.")

    reference_payload = json.loads(args.reference.read_text(encoding="utf-8-sig"))
    reference = tuple(
        Decimal(str(item["timestamp"])) for item in reference_payload["hard_cuts"]
    )
    reviewed_false_positives = tuple(
        Decimal(str(value)) for value in reference_payload.get("reviewed_false_positives", [])
    )

    args.output.mkdir(parents=True, exist_ok=True)
    report: dict[str, object] = {
        "schema_version": "1.0.0",
        "movie": str(args.movie.resolve()),
        "reference": str(args.reference.resolve()),
        "scene": {"start": _decimal(args.start), "duration": _decimal(args.duration)},
        "matching_tolerance_seconds": _decimal(args.tolerance),
        "max_frame_gap": args.max_frame_gap,
        "reference_count": len(reference),
        "reviewed_false_positive_reference_count": len(reviewed_false_positives),
        "results": [],
    }

    for threshold in thresholds:
        result = run_scdet(
            args.movie,
            start=args.start,
            duration=args.duration,
            threshold=threshold,
            max_frame_gap=args.max_frame_gap,
            stream_index=args.stream_index,
            ffmpeg_path=args.ffmpeg,
            ffprobe_path=args.ffprobe,
            timeout=args.timeout,
        )
        candidates = tuple(cluster.representative.timestamp for cluster in result.clusters)
        comparison = compare_timestamps_one_to_one(
            reference,
            candidates,
            tolerance=args.tolerance,
        )
        matched_count = len(comparison.matches)
        precision_denominator = matched_count + len(comparison.unmatched_detection_timestamps)
        reviewed_fp_comparison = compare_timestamps_one_to_one(
            reviewed_false_positives,
            comparison.unmatched_detection_timestamps,
            tolerance=args.tolerance,
        )
        result_payload = {
            "threshold": _decimal(threshold),
            "raw_detection_count": len(result.detections),
            "consolidated_candidate_count": len(candidates),
            "matched_count": matched_count,
            "missed_reference_count": len(comparison.missed_reference_timestamps),
            "unmatched_candidate_count": len(comparison.unmatched_detection_timestamps),
            "recall": matched_count / len(reference) if reference else None,
            "candidate_precision_against_reference": (
                matched_count / precision_denominator if precision_denominator else None
            ),
            "matches": [
                {
                    "reference_timestamp": _decimal(item.reference_timestamp),
                    "detected_timestamp": _decimal(item.detection_timestamp),
                    "absolute_delta_seconds": _decimal(item.delta_seconds),
                }
                for item in comparison.matches
            ],
            "missed_reference_timestamps": [
                _decimal(item) for item in comparison.missed_reference_timestamps
            ],
            "unmatched_candidates": [
                _decimal(item) for item in comparison.unmatched_detection_timestamps
            ],
            "unmatched_candidates_near_previously_reviewed_false_positives": [
                {
                    "reviewed_reference_timestamp": _decimal(item.reference_timestamp),
                    "candidate_timestamp": _decimal(item.detection_timestamp),
                    "absolute_delta_seconds": _decimal(item.delta_seconds),
                }
                for item in reviewed_fp_comparison.matches
            ],
            "unmatched_candidates_not_near_previously_reviewed_false_positives": [
                _decimal(item)
                for item in reviewed_fp_comparison.unmatched_detection_timestamps
            ],
            "candidates": [_detection_payload(item) for item in result.clusters],
            "previously_reviewed_false_positive_reference_timestamps": [
                _decimal(item) for item in reviewed_false_positives
            ],
        }
        report["results"].append(result_payload)
        print(
            f"threshold={_decimal(threshold)} "
            f"raw={len(result.detections)} consolidated={len(candidates)} "
            f"matched={matched_count}/{len(reference)} "
            f"missed={len(comparison.missed_reference_timestamps)} "
            f"unmatched={len(comparison.unmatched_detection_timestamps)}"
        )

    output_path = args.output / "scdet-calibration-report.json"
    output_path.write_text(
        json.dumps(report, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    print(f"Report: {output_path.resolve()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
