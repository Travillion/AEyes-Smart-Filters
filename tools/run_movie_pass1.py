from __future__ import annotations

import argparse
import json
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

from aeyes.analysis.artifacts import ProcessingMetadata
from aeyes.analysis.frame_provider import PyAVAdditionalFrameProvider
from aeyes.analysis.movie_orchestrator import (
    MovieAnalysisConfig,
    analyze_movie_pass1,
    movie_analysis_summary,
)
from aeyes.analysis.movie_run_manifest import read_movie_run_manifest
from aeyes.analysis.ollama import DEFAULT_MODEL, DEFAULT_OLLAMA_URL
from aeyes.analysis.ollama_iterative import LocalOllamaIterativeAnalyzer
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
    parser.add_argument(
        "--resume",
        action="store_true",
        help="Resume an existing incomplete run from its first unfinished window; requires --output. Processing settings may be overridden.",
    )
    parser.add_argument("--model", default=None, help=f"Ollama model (default: {DEFAULT_MODEL}).")
    parser.add_argument("--ollama-url", default=DEFAULT_OLLAMA_URL)
    parser.add_argument("--timeout", type=float, default=900)
    parser.add_argument(
        "--sample-rate",
        type=int,
        choices=SUPPORTED_SAMPLE_RATES,
        default=None,
        help="Initial sampling rate in frames per second (default: 6).",
    )
    parser.add_argument(
        "--decoder",
        choices=("d3d11va", "software"),
        default=None,
        help="Initial movie sampling decoder (default: d3d11va).",
    )
    parser.add_argument(
        "--start",
        type=_timestamp,
        default=None,
        metavar="TIME",
        help="Inclusive movie timestamp to begin analysis (seconds, MM:SS, or HH:MM:SS; default: 0).",
    )
    parser.add_argument(
        "--end",
        type=_timestamp,
        metavar="TIME",
        help="Exclusive movie timestamp to stop analysis (same formats; default: movie end).",
    )
    parser.add_argument("--window-seconds", type=_decimal, default=None)
    parser.add_argument("--overlap-seconds", type=_decimal, default=None)
    parser.add_argument(
        "--cutsheet",
        dest="cutsheet",
        action="store_true",
        default=None,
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

    if args.resume:
        if args.output is None:
            raise SystemExit("--resume requires --output pointing to the existing run directory.")
        output = args.output.expanduser().resolve()
        manifest_path = output / "run-manifest.json"
        try:
            manifest = read_movie_run_manifest(manifest_path)
        except (OSError, ValueError) as exc:
            raise SystemExit(f"Cannot read resume manifest: {exc}") from exc
        run_id = manifest["run_id"]
        if args.run_id is not None and args.run_id != run_id:
            raise SystemExit("--run-id does not match the existing run manifest.")
        revisions = manifest.get("configuration_revisions") or []
        active_revision = manifest.get("active_configuration_revision", 1)
        revision_record = next(
            (item for item in revisions if item.get("revision") == active_revision),
            None,
        )
        processing_data = (
            revision_record["processing"] if revision_record else manifest["processing"]
        )
        configuration = (
            revision_record["configuration"] if revision_record else manifest["configuration"]
        )
        model = args.model or processing_data["model_id"]
        sample_rate = (
            args.sample_rate if args.sample_rate is not None else int(configuration["sample_rate"])
        )
        decoder = args.decoder or configuration["decoder"]
        window_seconds = (
            args.window_seconds
            if args.window_seconds is not None
            else Decimal(configuration["window_seconds"])
        )
        overlap_seconds = (
            args.overlap_seconds
            if args.overlap_seconds is not None
            else Decimal(configuration["overlap_seconds"])
        )
        start_seconds = Decimal(manifest["analysis_range"]["start_seconds"])
        end_seconds = Decimal(manifest["analysis_range"]["end_seconds"])
        if args.start is not None and args.start != start_seconds:
            raise SystemExit("--start cannot change the original analysis range when resuming.")
        if args.end is not None and args.end != end_seconds:
            raise SystemExit("--end cannot change the original analysis range when resuming.")
        cutsheet = (
            args.cutsheet
            if args.cutsheet is not None
            else bool(configuration.get("cutsheet_enabled", True))
        )
        if window_seconds <= 0:
            raise SystemExit("--window-seconds must be positive.")
        if overlap_seconds < 0 or overlap_seconds >= window_seconds:
            raise SystemExit(
                "--overlap-seconds must be non-negative and less than window duration."
            )
        sampling_metadata = dict(processing_data.get("sampling", {}))
        sampling_metadata.update(
            {
                "sample_rate": sample_rate,
                "decoder": decoder,
                "window_seconds": str(window_seconds),
                "overlap_seconds": str(overlap_seconds),
                "start_seconds": str(start_seconds),
                "end_seconds": str(end_seconds),
            }
        )
        processing = ProcessingMetadata(
            stage=processing_data["stage"],
            created_at=datetime.now(UTC).isoformat(),
            model_id=model,
            prompt_version=processing_data["prompt_version"],
            response_schema_version=processing_data["response_schema_version"],
            sampling=sampling_metadata,
            preprocessing_version=processing_data["preprocessing_version"],
            algorithm_version=processing_data["algorithm_version"],
        )
    else:
        if args.end is not None and args.start is not None and args.end <= args.start:
            raise SystemExit("--end must be greater than --start.")
        run_id = args.run_id or datetime.now(UTC).strftime("pass1-%Y%m%dT%H%M%SZ")
        output = (
            args.output.expanduser().resolve()
            if args.output
            else media.parent / "aeyes-pass1" / run_id
        )
        model = args.model or DEFAULT_MODEL
        sample_rate = args.sample_rate or 6
        decoder = args.decoder or "d3d11va"
        window_seconds = args.window_seconds if args.window_seconds is not None else Decimal(15)
        overlap_seconds = args.overlap_seconds if args.overlap_seconds is not None else Decimal(3)
        start_seconds = args.start if args.start is not None else Decimal(0)
        end_seconds = args.end
        cutsheet = args.cutsheet if args.cutsheet is not None else True
        if window_seconds <= 0:
            raise SystemExit("--window-seconds must be positive.")
        if overlap_seconds < 0 or overlap_seconds >= window_seconds:
            raise SystemExit(
                "--overlap-seconds must be non-negative and less than window duration."
            )
        if end_seconds is not None and end_seconds <= start_seconds:
            raise SystemExit("--end must be greater than --start.")
        sampling_metadata = {
            "sample_rate": sample_rate,
            "decoder": decoder,
            "window_seconds": str(window_seconds),
            "overlap_seconds": str(overlap_seconds),
            "start_seconds": str(start_seconds),
            "end_seconds": str(end_seconds) if end_seconds is not None else None,
        }
        processing = ProcessingMetadata(
            stage="pass1",
            created_at=datetime.now(UTC).isoformat(),
            model_id=model,
            prompt_version="iterative-v3",
            response_schema_version="iterative-response-v3",
            sampling=sampling_metadata,
            preprocessing_version="ffmpeg-normalization-v1",
            algorithm_version="pass1-movie-orchestrator-v1",
        )

    config = MovieAnalysisConfig(
        output_directory=output,
        run_id=run_id,
        processing=processing,
        sample_rate=sample_rate,
        decoder=decoder,
        window_seconds=window_seconds,
        overlap_seconds=overlap_seconds,
        start_seconds=start_seconds,
        end_seconds=end_seconds,
        cutsheet_enabled=cutsheet,
        resume=args.resume,
    )

    analyzer = LocalOllamaIterativeAnalyzer(
        base_url=args.ollama_url,
        model=model,
        timeout_seconds=args.timeout,
    )
    analyzer.check_available()
    provider = PyAVAdditionalFrameProvider(media)

    print("AEyes Smart Filters — Pass 1")
    print(f"Media: {media}")
    print(f"Model: {model}")
    print(f"Sampling: {sample_rate} fps, {decoder}")
    print(
        f"Requested range: {start_seconds}s to {end_seconds if end_seconds is not None else 'movie end'}"
    )
    print(f"Windows: {window_seconds}s with {overlap_seconds}s overlap")
    print(f"Run ID: {run_id}")
    print(f"Artifacts: {output}")
    print("Local-only processing; movie frames are not uploaded to a remote service.")

    def report_progress(completed: int, total: int, processed: Decimal, range_end: Decimal) -> None:
        range_duration = range_end - start_seconds
        elapsed = processed - start_seconds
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
    summary = movie_analysis_summary(result)
    summary_path = result.output_directory / "run-summary.json"
    print(json.dumps(summary, indent=2))
    print(f"Run summary: {summary_path}")
    print(f"Run manifest: {result.output_directory / 'run-manifest.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
