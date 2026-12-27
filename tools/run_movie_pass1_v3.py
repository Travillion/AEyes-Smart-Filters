from __future__ import annotations

import argparse
import json
from datetime import UTC, datetime
from decimal import Decimal
from fractions import Fraction
from pathlib import Path
from typing import Any

from aeyes.analysis.artifacts import MovieIdentity, ProcessingMetadata
from aeyes.analysis.movie_run_manifest import read_movie_run_manifest
from aeyes.analysis.ollama import DEFAULT_MODEL, DEFAULT_OLLAMA_URL
from aeyes.analysis.ollama_pass1_v3 import LocalOllamaPass1V3Analyzer
from aeyes.analysis.pass1_v3_movie_manifest import read_pass1_v3_movie_window_plan
from aeyes.analysis.pass1_v3_movie_orchestrator import (
    Pass1V3MovieRunResult,
    run_pass1_v3_movie,
)
from aeyes.analysis.selection_planner import SelectionRate, SelectionSchedule
from aeyes.analysis.window_budget import (
    Pass1ImageBudget,
    derive_non_overlapping_pass1_window_plan,
    restore_non_overlapping_pass1_window_plan,
)
from aeyes.video.probe import probe_media
from aeyes.video.timestamps import TimeRange, parse_timestamp

PROMPT_VERSION = "pass1-assessment-v3"
RESPONSE_SCHEMA_VERSION = "pass1-assessment-v3"
PREPROCESSING_VERSION = "ffmpeg-normalization-v1"
ALGORITHM_VERSION = "pass1-v3"


def _timestamp(value: str) -> Decimal:
    try:
        return parse_timestamp(value)
    except (TypeError, ValueError) as exc:
        raise argparse.ArgumentTypeError(
            "Expected seconds or a timestamp in MM:SS or HH:MM:SS format."
        ) from exc


def _selection_rate(value: str) -> SelectionRate:
    parts = value.strip().split(":")
    if len(parts) != 2:
        raise argparse.ArgumentTypeError(
            "Expected a selection frequency in frames:seconds form, such as 1:1 or 2:1."
        )
    try:
        frames, seconds = (int(part) for part in parts)
        return SelectionRate(frames=frames, seconds=seconds)
    except (TypeError, ValueError) as exc:
        raise argparse.ArgumentTypeError(
            "Selection frequency must contain positive integer frames and seconds."
        ) from exc


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Run local-only AEyes Pass 1 v3 analysis. Selection frequency is expressed "
            "as a frames:seconds ratio (for example, 1:1 or 2:1); window sizes are "
            "derived from the configured initial-image budget."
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
        help="Resume an existing v3 run. Requires --output and the original --media path.",
    )
    parser.add_argument("--model", help=f"Ollama model (new-run default: {DEFAULT_MODEL}).")
    parser.add_argument(
        "--fallback-model",
        help=(
            "Optional alternate Ollama model used after two primary-model "
            "contract-validation failures."
        ),
    )
    parser.add_argument("--ollama-url", default=DEFAULT_OLLAMA_URL)
    parser.add_argument("--timeout", type=float, default=900)
    parser.add_argument(
        "--max-consecutive-unresolved",
        type=int,
        default=3,
        help="Stop after this many consecutive windows exhaust all model attempts (default: 3).",
    )
    parser.add_argument(
        "--max-total-unresolved",
        type=int,
        default=10,
        help=(
            "Stop after this many windows exhaust all model attempts in one session (default: 10)."
        ),
    )
    parser.add_argument(
        "--selection-rate",
        type=_selection_rate,
        help="Target selection frequency as frames:seconds (new-run default: 1:1).",
    )
    parser.add_argument(
        "--image-bucket-size",
        type=int,
        help="Total per-window image allowance including follow-up reserve (default: 20).",
    )
    parser.add_argument(
        "--follow-up-reserve",
        type=int,
        help="Images reserved within the bucket for optional follow-up assessment (default: 4).",
    )
    parser.add_argument(
        "--decoder",
        choices=("d3d11va", "software"),
        help="Frame decoder (new-run default: d3d11va).",
    )
    parser.add_argument(
        "--start",
        type=_timestamp,
        metavar="TIME",
        help="Inclusive movie timestamp (seconds, MM:SS, or HH:MM:SS; default: 0).",
    )
    parser.add_argument(
        "--end",
        type=_timestamp,
        metavar="TIME",
        help="Exclusive movie timestamp (default: movie end).",
    )
    parser.add_argument(
        "--qualify-database", action="store_true",
        help="Retain source and attempt evidence for later project parity without writing SQLite.",
    )
    parser.add_argument(
        "--project-database", type=Path,
        help="Mirror a newly opted-in v3 run to an existing fully verified .aeyes project.",
    )
    return parser


def _movie_from_manifest(data: dict[str, Any], media: Path) -> MovieIdentity:
    saved_path = Path(data["source_path"]).expanduser().resolve()
    if saved_path != media:
        raise ValueError(
            "The --media path does not match the source path recorded in the run manifest."
        )
    duration = data.get("duration_seconds")
    return MovieIdentity(
        source_path=str(saved_path),
        file_size_bytes=data.get("file_size_bytes"),
        modified_time_ns=data.get("modified_time_ns"),
        fingerprint=data.get("fingerprint"),
        duration_seconds=Decimal(duration) if duration is not None else None,
    )


def _resume_settings(
    output: Path,
    media: Path,
    args: argparse.Namespace,
) -> tuple[
    str,
    MovieIdentity,
    ProcessingMetadata,
    SelectionRate,
    Pass1ImageBudget,
    str,
    dict[str, Any],
    Decimal,
    Decimal,
]:
    manifest = read_movie_run_manifest(output / "run-manifest.json")
    run_id = manifest.get("run_id")
    if not isinstance(run_id, str) or not run_id:
        raise ValueError("Resume manifest has no valid run identifier.")
    if args.run_id is not None and args.run_id != run_id:
        raise ValueError("--run-id does not match the existing run manifest.")

    movie_data = manifest.get("movie")
    processing_data = manifest.get("processing")
    configuration = manifest.get("configuration")
    if not isinstance(movie_data, dict):
        raise TypeError("Resume manifest has invalid movie identity data.")
    if not isinstance(processing_data, dict) or not isinstance(configuration, dict):
        raise TypeError("Resume manifest has invalid processing/configuration data.")

    movie = _movie_from_manifest(movie_data, media)
    processing = ProcessingMetadata(**processing_data)

    plan_data = configuration.get("selection_window_plan")
    if not isinstance(plan_data, dict):
        raise TypeError("Resume manifest does not contain a saved v3 selection plan.")
    plan, budget = restore_non_overlapping_pass1_window_plan(plan_data)
    rate = plan.schedule.rate
    start = plan.schedule.time_range.start
    end = plan.schedule.time_range.end

    decoder = configuration.get("decoder")
    if decoder not in {"d3d11va", "software"}:
        raise ValueError("Resume manifest contains an unsupported decoder.")
    if args.decoder is not None and args.decoder != decoder:
        raise ValueError("--decoder cannot change when resuming a v3 run.")
    if args.model is not None and args.model != processing.model_id:
        raise ValueError("--model cannot change when resuming a v3 run.")
    if args.selection_rate is not None and args.selection_rate != rate:
        raise ValueError("--selection-rate cannot change when resuming a v3 run.")
    if args.image_bucket_size is not None and args.image_bucket_size != budget.image_bucket_size:
        raise ValueError("--image-bucket-size cannot change when resuming a v3 run.")
    if args.follow_up_reserve is not None and args.follow_up_reserve != budget.follow_up_reserve:
        raise ValueError("--follow-up-reserve cannot change when resuming a v3 run.")
    if args.start is not None and args.start != start:
        raise ValueError("--start cannot change the original analysis range when resuming.")
    if args.end is not None and args.end != end:
        raise ValueError("--end cannot change the original analysis range when resuming.")

    base_configuration = {
        key: value
        for key, value in configuration.items()
        if key not in {"selection_window_plan", "manifest_window_plan_indices"}
    }
    return (
        run_id,
        movie,
        processing,
        rate,
        budget,
        decoder,
        base_configuration,
        start,
        end,
    )


def _new_run_settings(
    media: Path,
    output_arg: Path | None,
    args: argparse.Namespace,
) -> tuple[
    str,
    Path,
    MovieIdentity,
    ProcessingMetadata,
    SelectionRate,
    Pass1ImageBudget,
    str,
    SelectionSchedule,
    dict[str, Any],
]:
    media_info = probe_media(media)
    if media_info.primary_video is None:
        raise ValueError("The media file does not contain a video stream.")
    if media_info.duration is None or media_info.duration <= 0:
        raise ValueError("Could not determine a valid movie duration with FFprobe.")

    stat = media.stat()
    movie = MovieIdentity(
        source_path=str(media),
        file_size_bytes=stat.st_size,
        modified_time_ns=stat.st_mtime_ns,
        duration_seconds=media_info.duration,
    )
    rate = args.selection_rate or SelectionRate(frames=1, seconds=1)
    bucket_size = args.image_bucket_size if args.image_bucket_size is not None else 20
    follow_up_reserve = args.follow_up_reserve if args.follow_up_reserve is not None else 4
    budget = Pass1ImageBudget(
        image_bucket_size=bucket_size,
        follow_up_reserve=follow_up_reserve,
    )
    decoder = args.decoder or "d3d11va"
    model = args.model or DEFAULT_MODEL
    start = args.start if args.start is not None else Decimal(0)
    end = args.end if args.end is not None else media_info.duration
    if end <= start:
        raise ValueError("--end must be greater than --start.")
    if end > media_info.duration:
        raise ValueError("--end cannot exceed the movie duration.")

    schedule = SelectionSchedule(
        time_range=TimeRange(start, end),
        rate=rate,
        origin_seconds=Fraction(0),
    )
    if schedule.selection_count == 0:
        raise ValueError(
            "The selected range contains no timestamps on the movie-anchored selection grid. "
            "Choose a wider range or a denser --selection-rate."
        )

    processing = ProcessingMetadata(
        stage="pass1",
        created_at=datetime.now(UTC).isoformat(),
        model_id=model,
        prompt_version=PROMPT_VERSION,
        response_schema_version=RESPONSE_SCHEMA_VERSION,
        sampling={"selection_rate": str(rate), "decoder": decoder},
        preprocessing_version=PREPROCESSING_VERSION,
        algorithm_version=ALGORITHM_VERSION,
    )
    run_id = args.run_id or datetime.now(UTC).strftime("pass1-v3-%Y%m%dT%H%M%S.%fZ")
    output = (
        output_arg.expanduser().resolve()
        if output_arg is not None
        else media.parent / "aeyes-pass1" / run_id
    )
    configuration = {
        "decoder": decoder,
        "selection_rate": str(rate),
    }
    return run_id, output, movie, processing, rate, budget, decoder, schedule, configuration


def _display_seconds(value: Decimal) -> str:
    """Format planner-derived Decimal durations without insignificant zeroes."""
    return format(value.normalize(), "f")


def _report_progress(
    completed: int,
    total: int,
    manifest_window_index: int,
    result: Any,
) -> None:
    window = result.analysis_window
    if window is None:
        detail = "no decoded frames"
    else:
        detail = f"analysis range {window.start}s–{window.end}s"
    print(
        f"[{completed}/{total}] v3 window {manifest_window_index + 1} processed — {detail}",
        flush=True,
    )


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    media = args.media.expanduser().resolve()
    if not media.is_file():
        raise SystemExit(f"Media file not found: {media}")
    if args.timeout <= 0:
        raise SystemExit("--timeout must be positive.")

    output: Path | None = None
    try:
        if args.resume:
            if args.output is None:
                raise ValueError(
                    "--resume requires --output pointing to the existing run directory."
                )
            output = args.output.expanduser().resolve()
            (
                run_id,
                movie,
                processing,
                rate,
                budget,
                decoder,
                configuration,
                start,
                end,
            ) = _resume_settings(output, media, args)
            plan = read_pass1_v3_movie_window_plan(output / "run-manifest.json").plan
            model = processing.model_id
        else:
            (
                run_id,
                output,
                movie,
                processing,
                rate,
                budget,
                decoder,
                schedule,
                configuration,
            ) = _new_run_settings(media, args.output, args)
            plan = derive_non_overlapping_pass1_window_plan(schedule, budget=budget)
            model = processing.model_id
            start, end = schedule.time_range.start, schedule.time_range.end

        if (args.qualify_database or args.project_database) and not args.resume:
            from uuid import uuid4

            from aeyes.project.pass1_v3 import pin_pass1_source

            configuration["project_source_pin"] = pin_pass1_source(media, decoder)
            configuration["project_run_token"] = uuid4().hex
        elif (args.qualify_database or args.project_database) and not configuration.get("project_source_pin"):
            raise ValueError("Only runs opted in at creation can mirror to a project database.")

        print("AEyes Smart Filters — Pass 1 v3")
        print(f"Media: {media}")
        print(f"Model: {model}")
        print(f"Selection ratio (frames:seconds): {rate}")
        print(f"Analysis window: {_display_seconds(plan.window_seconds)}s")
        print("Overlap: 0s (non-overlapping windows)")
        print(f"Decoder: {decoder}")
        print(f"Total image bucket: {budget.image_bucket_size}")
        print(f"Follow-up reserve: {budget.follow_up_reserve}")
        print(f"Initial assessment capacity: {budget.initial_assessment_capacity}")
        print(f"Requested range: {start}s to {end}s")
        print(f"Run ID: {run_id}")
        print(f"Artifacts: {output}")
        print("Local-only processing; movie frames are not uploaded to a remote service.")

        if args.resume:
            existing_manifest = read_movie_run_manifest(output / "run-manifest.json")
            if existing_manifest.get("status") == "completed":
                summary = {
                    "run_id": run_id,
                    "status": "completed",
                    "analysis_range": existing_manifest.get("analysis_range"),
                    "selection_rate": str(rate),
                    "decoder": decoder,
                    "planned_window_count": sum(
                        bool(window.selection_indices) for window in plan.windows
                    ),
                    "completed_window_count": existing_manifest.get("completed_window_count", 0),
                    "failed_window_count": existing_manifest.get("failed_window_count", 0),
                    "windows_processed_this_invocation": 0,
                    "output_directory": str(output),
                    "manifest_path": str(output / "run-manifest.json"),
                }
                if args.project_database:
                    from aeyes.project.pass1_v3 import checkpoint_pass1_v3

                    checkpoint_pass1_v3(args.project_database, output)
                print("This run is already complete; nothing to resume.")
                print(json.dumps(summary, indent=2))
                print(f"Run manifest: {output / 'run-manifest.json'}")
                return 0

        analyzer = LocalOllamaPass1V3Analyzer(
            base_url=args.ollama_url,
            model=model,
            timeout_seconds=args.timeout,
            max_images=budget.initial_assessment_capacity,
        )
        analyzer.check_available()
        fallback_analyzer = None
        if args.fallback_model:
            if args.fallback_model == model:
                raise ValueError("--fallback-model must differ from the primary model.")
            fallback_analyzer = LocalOllamaPass1V3Analyzer(
                base_url=args.ollama_url,
                model=args.fallback_model,
                timeout_seconds=args.timeout,
                max_images=budget.initial_assessment_capacity,
            )
            fallback_analyzer.check_available()

        from aeyes.analysis.pass1_v3_window_processor import Pass1V3WindowProcessor

        processor = Pass1V3WindowProcessor(
            media_path=media,
            analyzer=analyzer,
            movie=movie,
            processing=processing,
            run_id=run_id,
            output_directory=output,
            decoder=decoder,
            budget=budget,
            fallback_analyzer=fallback_analyzer,
            retain_attempts=bool(configuration.get("project_source_pin")),
        )

        try:
            result: Pass1V3MovieRunResult = run_pass1_v3_movie(
                processor=processor,
                plan=None if args.resume else plan,
                run_id=run_id,
                movie=movie,
                processing=processing,
                output_directory=output,
                configuration=configuration,
                resume=args.resume,
                progress_callback=_report_progress,
                max_consecutive_unresolved=args.max_consecutive_unresolved,
                max_total_unresolved=args.max_total_unresolved,
            )
        finally:
            if args.project_database and (output / "run-manifest.json").is_file():
                from aeyes.project.pass1_v3 import checkpoint_pass1_v3

                projected = checkpoint_pass1_v3(args.project_database, output)
                if projected:
                    print(f"Pass 1 database parity matched: {projected['run_key']}")
        manifest = read_movie_run_manifest(result.manifest_path)
        summary = {
            "run_id": result.run_id,
            "status": manifest["status"],
            "analysis_range": manifest["analysis_range"],
            "selection_rate": str(rate),
            "decoder": decoder,
            "planned_window_count": len(result.window_plan.manifest_window_indices),
            "previously_completed_window_count": result.previously_completed_window_count,
            "completed_window_count": result.completed_window_count,
            "needs_attention_window_count": sum(
                window.get("status") == "needs_attention" for window in manifest["windows"]
            ),
            "session_count": len(manifest.get("sessions", [])),
            "windows_processed_this_invocation": (
                result.completed_window_count - result.previously_completed_window_count
            ),
            "output_directory": str(result.output_directory),
            "manifest_path": str(result.manifest_path),
        }
        print(json.dumps(summary, indent=2))
        print(f"Run manifest: {result.manifest_path}")
        return 1 if manifest["status"] == "failed" else 0
    except Exception as exc:  # noqa: BLE001 - CLI boundary reports operational failures cleanly.
        print(f"Pass 1 v3 failed: {type(exc).__name__}: {exc}")
        failure_output = output
        if failure_output is None and args.output is not None:
            failure_output = args.output.expanduser().resolve()
        if failure_output is not None:
            manifest_path = failure_output / "run-manifest.json"
            if manifest_path.is_file():
                print(f"Run manifest: {manifest_path}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
