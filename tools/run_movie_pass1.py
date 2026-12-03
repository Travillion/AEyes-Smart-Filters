from __future__ import annotations

import argparse
from datetime import datetime, timezone
from decimal import Decimal
import json
from pathlib import Path

from aeyes.analysis.artifacts import ProcessingMetadata
from aeyes.analysis.frame_provider import PyAVAdditionalFrameProvider
from aeyes.analysis.movie_orchestrator import MovieAnalysisConfig, analyze_movie_pass1
from aeyes.analysis.ollama_iterative import LocalOllamaIterativeAnalyzer
from aeyes.analysis.ollama import DEFAULT_MODEL, DEFAULT_OLLAMA_URL
from aeyes.video.sampler import SUPPORTED_SAMPLE_RATES
from aeyes.video.timestamps import parse_timestamp


def _decimal(value: str) -> Decimal:
    try:
        result = Decimal(value)
    except Exception as exc:
        raise argparse.ArgumentTypeError("Expected a decimal number.") from exc
    if not result.is_finite():
        raise argparse.ArgumentTypeError("Value must be finite.")
    return result


def _timestamp(value: str) -> Decimal:
    try:
        return parse_timestamp(value)
    except (TypeError, ValueError) as exc:
        raise argparse.ArgumentTypeError(
            "Expected seconds or a timestamp in MM:SS or HH:MM:SS format."
        ) from exc


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Run a local-only AEyes Pass 1 analysis over a movie or selected "
            "time range, persisting one immutable JSON artifact per completed window."
        )
    )
    parser.add_argument("--media", required=True, type=Path, help="Local movie file.")
    parser.add_argument(
        "--output",
        type=Path,
        help="Artifact directory (default: <movie directory>/aeyes-pass1/<run-id>).",
    )
    parser.add_argument("--run-id", help="Explicit run identifier (generated when omitted).")
    parser.add_argument("--model", default=DEFAULT_MODEL, help=f"Ollama model (default: {DEFAULT_MODEL}).")
    parser.add_argument("--ollama-url", default=DEFAULT_OLLAMA_URL)
    parser.add_argument("--timeout", type=float, default=900)
    parser.add_argument(
        "--sample-rate",
        type=int,
        choices=SUPPORTED_SAMPLE_RATES,
        default=6,
        help="Initial sampling rate in frames per second (default: 6).",
    )
    parser.add_argument(
        "--decoder",
        choices=("d3d11va", "software"),
        default="d3d11va",
        help="Initial movie sampling decoder (default: d3d11va).",
    )
    parser.add_argument(
        "--start",
        type=_timestamp,
        default=Decimal(0),
        metavar="TIME",
        help="Inclusive movie timestamp to begin analysis (seconds, MM:SS, or HH:MM:SS; default: 0).",
    )
    parser.add_argument(
        "--end",
        type=_timestamp,
        metavar="TIME",
        help="Exclusive movie timestamp to stop analysis (same formats; default: movie end).",
    )
    parser.add_argument("--window-seconds", type=_decimal, default=Decimal("15"))
    parser.add_argument("--overlap-seconds", type=_decimal, default=Decimal("3"))
    parser.add_argument(
        "--cutsheet",
        dest="cutsheet",
        action="store_true",
        default=True,
        help="Save the evidence cutsheet (enabled by default).",
    )
    parser.add_argument(
        "--no-cutsheet",
        dest="cutsheet",
        action="store_false",
        help="Disable evidence cutsheet generation for this run.",
    )
    return parser


def main() -> int:
    args = build_parser().parse_args()
    media = args.media.expanduser().resolve()
    if not media.is_file():
        raise SystemExit(f"Media file not found: {media}")
    if args.timeout <= 0:
        raise SystemExit("--timeout must be positive.")
    if args.window_seconds <= 0:
        raise SystemExit("--window-seconds must be positive.")
    if args.overlap_seconds < 0 or args.overlap_seconds >= args.window_seconds:
        raise SystemExit("--overlap-seconds must be non-negative and less than window duration.")
    if args.end is not None and args.end <= args.start:
        raise SystemExit("--end must be greater than --start.")

    created_at = datetime.now(timezone.utc).isoformat()
    run_id = args.run_id or datetime.now(timezone.utc).strftime("pass1-%Y%m%dT%H%M%SZ")
    output = (
        args.output.expanduser().resolve()
        if args.output
        else media.parent / "aeyes-pass1" / run_id
    )
    sampling_metadata = {
        "sample_rate": args.sample_rate,
        "decoder": args.decoder,
        "window_seconds": str(args.window_seconds),
        "overlap_seconds": str(args.overlap_seconds),
        "start_seconds": str(args.start),
        "end_seconds": str(args.end) if args.end is not None else None,
    }
    processing = ProcessingMetadata(
        stage="pass1",
        created_at=created_at,
        model_id=args.model,
        prompt_version="iterative-v2",
        response_schema_version="iterative-response-v2",
        sampling=sampling_metadata,
        preprocessing_version="ffmpeg-normalization-v1",
        algorithm_version="pass1-movie-orchestrator-v1",
    )
    config = MovieAnalysisConfig(
        output_directory=output,
        run_id=run_id,
        processing=processing,
        sample_rate=args.sample_rate,
        decoder=args.decoder,
        window_seconds=args.window_seconds,
        overlap_seconds=args.overlap_seconds,
        start_seconds=args.start,
        end_seconds=args.end,
        cutsheet_enabled=args.cutsheet,
    )

    analyzer = LocalOllamaIterativeAnalyzer(
        base_url=args.ollama_url,
        model=args.model,
        timeout_seconds=args.timeout,
    )
    analyzer.check_available()
    provider = PyAVAdditionalFrameProvider(media)

    print("AEyes Smart Filters — Pass 1")
    print(f"Media: {media}")
    print(f"Model: {args.model}")
    print(f"Sampling: {args.sample_rate} fps, {args.decoder}")
    print(f"Requested range: {args.start}s to {args.end if args.end is not None else 'movie end'}")
    print(f"Windows: {args.window_seconds}s with {args.overlap_seconds}s overlap")
    print(f"Run ID: {run_id}")
    print(f"Artifacts: {output}")
    print("Local-only processing; movie frames are not uploaded to a remote service.")

    def report_progress(completed: int, total: int, processed: Decimal, range_end: Decimal) -> None:
        range_duration = range_end - args.start
        elapsed = processed - args.start
        percent = (elapsed / range_duration * Decimal(100)) if range_duration else Decimal(100)
        print(
            f"[{completed}/{total}] window complete — "
            f"approximately {processed:.1f}s ({percent:.1f}% of selected range)"
        )

    result = analyze_movie_pass1(
        media,
        analyzer,
        provider,
        config,
        progress_callback=report_progress,
    )
    summary = {
        "run_id": result.run_id,
        "media": str(result.media.path),
        "movie_duration_seconds": str(result.media.duration),
        "analysis_range": {
            "start_seconds": str(result.analysis_range.start),
            "end_seconds": str(result.analysis_range.end),
        },
        "completed_windows": result.completed_window_count,
        "findings": len(result.pipeline.findings),
        "uncertain_candidates": len(result.pipeline.candidates),
        "deferred_observations": len(result.pipeline.observations),
        "artifact_directory": str(result.output_directory),
        "run_manifest": str(result.output_directory / "run-manifest.json"),
        "status": "completed",
    }
    output.mkdir(parents=True, exist_ok=True)
    summary_path = output / "run-summary.json"
    summary_path.write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print(json.dumps(summary, indent=2))
    print(f"Run summary: {summary_path}")
    print(f"Run manifest: {result.output_directory / 'run-manifest.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
