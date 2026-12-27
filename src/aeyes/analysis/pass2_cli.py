from __future__ import annotations

import argparse
import json
import logging
import math
import sqlite3
from collections.abc import Sequence
from decimal import Decimal, InvalidOperation
from pathlib import Path

from aeyes.analysis.pass2_models import Pass2Error
from aeyes.analysis.pass2_orchestrator import Pass2RunConfig, run_pass2
from aeyes.analysis.pass2_scdet import ScdetBoundaryConfig
from aeyes.analysis.pass2_vision import BoundaryVisionConfig


def _non_negative_decimal(value: str) -> Decimal:
    try:
        result = Decimal(value)
    except InvalidOperation:
        raise argparse.ArgumentTypeError("value must be a decimal number") from None
    if not result.is_finite() or result < 0:
        raise argparse.ArgumentTypeError("value must be finite and non-negative")
    return result


def _positive_float(value: str) -> float:
    try:
        result = float(value)
    except ValueError:
        raise argparse.ArgumentTypeError("value must be a number") from None
    if not math.isfinite(result) or result <= 0:
        raise argparse.ArgumentTypeError("value must be finite and positive")
    return result


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Resolve Block Builder CUT boundaries with local FFmpeg and vision analysis."
    )
    parser.add_argument(
        "--archive",
        required=True,
        type=Path,
        help="Directed scene archive directory.",
    )
    parser.add_argument(
        "--revision",
        required=True,
        type=int,
        help="Immutable Block Builder revision.",
    )
    parser.add_argument("--run-id", help="Stable Pass 2 run ID; required when resuming.")
    parser.add_argument(
        "--resume",
        action="store_true",
        help="Resume the specified existing Pass 2 run.",
    )
    parser.add_argument("--source-manifest", type=Path, help="Selected DSA run manifest.")
    parser.add_argument("--project-database", type=Path)
    parser.add_argument("--editorial-revision-id")
    parser.add_argument("--decoder", choices=("d3d11va", "software"), default="d3d11va")
    parser.add_argument(
        "--model",
        default=BoundaryVisionConfig().model,
        help="Local Ollama vision model.",
    )
    parser.add_argument("--ollama-url", default=BoundaryVisionConfig().base_url)
    parser.add_argument("--vision-timeout", type=_positive_float, default=600.0)
    parser.add_argument("--image-max-side", type=int, default=BoundaryVisionConfig().image_max_side)
    parser.add_argument("--jpeg-quality", type=int, default=BoundaryVisionConfig().jpeg_quality)
    parser.add_argument("--scdet-threshold", type=_non_negative_decimal, default=Decimal(2))
    parser.add_argument("--scdet-max-frame-gap", type=int, default=2)
    parser.add_argument("--scdet-timeout", type=_positive_float, default=300.0)
    parser.add_argument(
        "--cut-preview-padding-seconds",
        type=_non_negative_decimal,
        default=Decimal(5),
        help="Lead-in and lead-out padding around the outermost CUT boundaries (default: 5).",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.revision < 1:
        parser.error("--revision must be a positive integer")
    if args.resume and not args.run_id:
        parser.error("--resume requires --run-id")
    if args.scdet_max_frame_gap < 0:
        parser.error("--scdet-max-frame-gap must be non-negative")

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    config = Pass2RunConfig(
        run_id=args.run_id,
        decoder=args.decoder,
        resume=args.resume,
        cut_preview_padding_seconds=args.cut_preview_padding_seconds,
        scdet=ScdetBoundaryConfig(
            threshold=args.scdet_threshold,
            max_frame_gap=args.scdet_max_frame_gap,
            timeout_seconds=args.scdet_timeout,
        ),
        vision=BoundaryVisionConfig(
            base_url=args.ollama_url,
            model=args.model,
            timeout_seconds=args.vision_timeout,
            image_max_side=args.image_max_side,
            jpeg_quality=args.jpeg_quality,
        ),
    )

    def report_progress(completed: int, total: int, block_id: str, status: str) -> None:
        print(f"[{completed}/{total}] {block_id}: {status}")

    try:
        result = run_pass2(
            args.archive,
            args.revision,
            config,
            progress_callback=report_progress,
            source_manifest_path=args.source_manifest,
            project_database=args.project_database,
            editorial_revision_id=args.editorial_revision_id,
        )
    except (Pass2Error, OSError, ValueError, sqlite3.Error) as exc:
        logging.getLogger(__name__).error("Pass 2 could not complete: %s", exc)
        return 2

    print(f"Pass 2 run: {result.run_id}")
    print(f"Output: {result.output_directory}")
    try:
        summary = json.loads(
            (result.output_directory / "run-summary.json").read_text(encoding="utf-8")
        )
        edl = summary.get("kodi_edl", {})
        if edl.get("status") == "completed":
            print(f"Kodi EDL: {edl.get('path')}")
        else:
            print(f"Kodi EDL: {edl.get('status', 'unavailable')}")
            if edl.get("error"):
                print(f"Kodi EDL detail: {edl['error']}")
    except (OSError, json.JSONDecodeError):
        print("Kodi EDL: see run-summary.json for export status")
    print(
        f"Status: {result.status} "
        f"({result.completed_blocks}/{result.total_blocks} blocks completed, "
        f"{result.failed_blocks} failed)"
    )
    return 0 if result.failed_blocks == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
