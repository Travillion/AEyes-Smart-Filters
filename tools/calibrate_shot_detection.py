from __future__ import annotations

import argparse
from decimal import Decimal, InvalidOperation
from pathlib import Path

from aeyes.analysis.shot_calibration import (
    calibrate_hard_cuts,
    create_reference_template,
)
from aeyes.analysis.shot_detection import ShotDetectionConfig


def _positive_int(value: str) -> int:
    try:
        parsed = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError("must be an integer") from None
    if parsed < 1:
        raise argparse.ArgumentTypeError("must be a positive integer")
    return parsed


def _decimal(value: str) -> Decimal:
    try:
        parsed = Decimal(value)
    except InvalidOperation:
        raise argparse.ArgumentTypeError("must be a decimal number") from None
    if not parsed.is_finite() or parsed < 0:
        raise argparse.ArgumentTypeError("must be a finite, non-negative number")
    return parsed


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Calibrate Pass 2 hard-cut detection against a canonical local frame archive. "
            "No movie decoding or model inference is performed."
        )
    )
    parser.add_argument("--archive-manifest", required=True, type=Path)
    parser.add_argument(
        "--init-reference",
        type=Path,
        help="Create an empty archive-bound hard-cut reference JSON at this path, then exit.",
    )
    parser.add_argument("--reference", type=Path, help="Hard-cut reference JSON.")
    parser.add_argument("--output", type=Path, help="Output JSON report path.")
    parser.add_argument("--context-frames", type=_positive_int, default=2)
    parser.add_argument("--histogram-bins", type=_positive_int, default=32)
    parser.add_argument("--minimum-change-score", type=float, default=0.42)
    parser.add_argument("--maximum-side-change-score", type=float, default=0.14)
    parser.add_argument("--minimum-consistency-ratio", type=float, default=3.0)
    parser.add_argument("--tolerance", type=_decimal, default=Decimal("0.25"))
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.init_reference is not None:
        path = create_reference_template(args.archive_manifest, args.init_reference)
        print(f"Created hard-cut reference template: {path}")
        print("Add verified hard cuts to hard_cuts using actual archive frame timestamps.")
        return 0
    if args.reference is None or args.output is None:
        raise SystemExit("--reference and --output are required unless --init-reference is used.")
    try:
        config = ShotDetectionConfig(
            min_context_frames_per_side=args.context_frames,
            histogram_bins=args.histogram_bins,
            minimum_change_score=args.minimum_change_score,
            maximum_side_change_score=args.maximum_side_change_score,
            minimum_consistency_ratio=args.minimum_consistency_ratio,
        )
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
    output = calibrate_hard_cuts(
        args.archive_manifest,
        args.reference,
        args.output,
        config=config,
        tolerance_seconds=args.tolerance,
    )
    print(f"Hard-cut calibration: {output}")
    print(f"HTML report: {output.with_suffix('.html')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
