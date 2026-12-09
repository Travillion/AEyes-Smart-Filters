from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from aeyes.analysis.artifacts import MovieIdentity, ProcessingMetadata
from aeyes.analysis.movie_run_manifest import (
    fail_movie_window_attempt,
    finish_movie_run_manifest,
    mark_movie_window_completed,
    read_movie_run_manifest,
    reconcile_movie_run_manifest,
    resume_movie_run_manifest,
    start_movie_window_attempt,
)
from aeyes.analysis.pass1_v3_movie_manifest import (
    Pass1V3MovieWindowPlan,
    create_pass1_v3_movie_run_manifest,
    read_pass1_v3_movie_window_plan,
)
from aeyes.analysis.pass1_v3_window_processor import (
    Pass1V3WindowProcessor,
    Pass1V3WindowProcessResult,
)
from aeyes.analysis.selection_planner import SelectionWindowPlan
from aeyes.analysis.window_budget import serialize_pass1_window_plan


@dataclass(frozen=True)
class Pass1V3MovieRunResult:
    """Durable outcome summary for one sequential Pass 1 v3 movie run."""

    run_id: str
    output_directory: Path
    manifest_path: Path
    window_plan: Pass1V3MovieWindowPlan
    window_results: tuple[Pass1V3WindowProcessResult, ...]
    previously_completed_window_count: int
    completed_window_count: int


ProgressCallback = Callable[[int, int, int, Pass1V3WindowProcessResult], None]


def _manifest_configuration(
    configuration: dict[str, Any],
    plan: SelectionWindowPlan,
    processor: Pass1V3WindowProcessor,
) -> dict[str, Any]:
    if not isinstance(configuration, dict):
        raise TypeError("configuration must be a dictionary.")
    reserved = {"selection_window_plan", "manifest_window_plan_indices"}
    if reserved.intersection(configuration):
        raise ValueError("Configuration contains reserved Pass 1 v3 plan fields.")
    result = dict(configuration)
    result["selection_window_plan"] = serialize_pass1_window_plan(
        plan,
        budget=processor.budget,
    )
    result["manifest_window_plan_indices"] = [
        window.index for window in plan.windows if window.selection_indices
    ]
    return result


def _validate_run_inputs(
    processor: Pass1V3WindowProcessor,
    *,
    run_id: str,
    movie: MovieIdentity,
    processing: ProcessingMetadata,
    output_directory: Path,
    plan: SelectionWindowPlan,
    configuration: dict[str, Any],
) -> None:
    if not isinstance(processor, Pass1V3WindowProcessor):
        raise TypeError("processor must be a Pass1V3WindowProcessor.")
    if not isinstance(movie, MovieIdentity) or not isinstance(processing, ProcessingMetadata):
        raise TypeError("movie and processing must be their corresponding metadata types.")
    if processing.stage != "pass1":
        raise ValueError("Pass 1 v3 movie orchestration requires stage='pass1'.")
    if not isinstance(run_id, str) or not run_id.strip():
        raise ValueError("run_id cannot be empty.")
    if processor.run_id != run_id or processor.movie != movie or processor.processing != processing:
        raise ValueError("Processor run, movie, and processing metadata must match the movie run.")
    if processor.output_directory.resolve() != output_directory.resolve():
        raise ValueError("Processor output_directory must match the movie run directory.")
    if not isinstance(plan, SelectionWindowPlan):
        raise TypeError("plan must be a SelectionWindowPlan.")
    if not isinstance(configuration, dict):
        raise TypeError("configuration must be a dictionary.")
    configured_decoder = configuration.get("decoder", processor.decoder)
    if configured_decoder != processor.decoder:
        raise ValueError("Configured decoder must match the window processor decoder.")
    if movie.duration_seconds is not None and plan.schedule.time_range.end > movie.duration_seconds:
        raise ValueError("Selection plan extends beyond the movie duration.")
    source = processor.media_path
    if movie.source_path != str(source):
        raise ValueError(
            "Movie identity source_path must match the processor's resolved media path."
        )
    stat = source.stat()
    if movie.file_size_bytes is not None and movie.file_size_bytes != stat.st_size:
        raise ValueError("Movie file size differs from the supplied movie identity.")
    if movie.modified_time_ns is not None and movie.modified_time_ns != stat.st_mtime_ns:
        raise ValueError("Movie modification time differs from the supplied movie identity.")


def run_pass1_v3_movie(
    *,
    processor: Pass1V3WindowProcessor,
    plan: SelectionWindowPlan | None,
    run_id: str,
    movie: MovieIdentity,
    processing: ProcessingMetadata,
    output_directory: str | Path,
    configuration: dict[str, Any],
    resume: bool = False,
    progress_callback: ProgressCallback | None = None,
) -> Pass1V3MovieRunResult:
    """Run the saved Pass 1 v3 plan sequentially, persisting each window outcome.

    On resume, the manifest's serialized plan is authoritative. The supplied
    plan may be omitted; if supplied, it must exactly match the saved plan.
    Configuration and processing metadata remain immutable in this first
    orchestration milestone.
    """
    output = Path(output_directory).expanduser().resolve()
    output.mkdir(parents=True, exist_ok=True)
    manifest_path = output / "run-manifest.json"

    if resume:
        manifest = read_movie_run_manifest(manifest_path)
        if manifest.get("run_id") != run_id:
            raise ValueError("Resume run_id does not match the existing manifest.")
        if manifest.get("status") not in {"running", "failed", "interrupted"}:
            raise ValueError(
                f"Cannot resume movie run with status {manifest.get('status')!r}."
            )
        restored = read_pass1_v3_movie_window_plan(manifest_path)
        if plan is not None and plan != restored.plan:
            raise ValueError("Supplied selection plan differs from the saved immutable plan.")
        active_plan = restored.plan
        _validate_run_inputs(
            processor,
            run_id=run_id,
            movie=movie,
            processing=processing,
            output_directory=output,
            plan=active_plan,
            configuration=configuration,
        )
        expected_configuration = _manifest_configuration(
            configuration,
            active_plan,
            processor,
        )
        if manifest.get("configuration") != expected_configuration:
            raise ValueError(
                "Cannot resume: movie analysis configuration differs from the original run."
            )
        expected_windows = [
            (window.analysis_range.start, window.analysis_range.end)
            for window in restored.planned_windows
        ]
        completed_before = resume_movie_run_manifest(
            manifest_path,
            run_id=run_id,
            movie=movie,
            processing=processing,
            analysis_range=active_plan.schedule.time_range,
            expected_windows=expected_windows,
            configuration=expected_configuration,
        )
        window_plan = read_pass1_v3_movie_window_plan(manifest_path)
    else:
        if plan is None:
            raise ValueError("A new movie run requires a selection plan.")
        active_plan = plan
        _validate_run_inputs(
            processor,
            run_id=run_id,
            movie=movie,
            processing=processing,
            output_directory=output,
            plan=active_plan,
            configuration=configuration,
        )
        create_pass1_v3_movie_run_manifest(
            manifest_path,
            run_id=run_id,
            movie=movie,
            processing=processing,
            plan=active_plan,
            configuration=configuration,
            budget=processor.budget,
        )
        window_plan = read_pass1_v3_movie_window_plan(manifest_path)
        completed_before = []

    # Reconcile once before selecting work. A canonical artifact published
    # before a crash is promoted to completed by the manifest layer.
    reconcile_movie_run_manifest(manifest_path)
    manifest = read_movie_run_manifest(manifest_path)
    completed_indexes = {
        window["index"]
        for window in manifest["windows"]
        if window.get("configuration_revision") == window_plan.revision
        and window.get("status") == "completed"
    }
    total_windows = len(window_plan.manifest_window_indices)
    previous_completed_count = len(completed_indexes)
    if resume and not set(completed_before).issubset(completed_indexes):
        raise RuntimeError("Resume reconciliation lost previously completed window state.")

    results: list[Pass1V3WindowProcessResult] = []
    try:
        for manifest_index, planned_window in zip(
            window_plan.manifest_window_indices,
            window_plan.planned_windows,
            strict=True,
        ):
            if manifest_index in completed_indexes:
                continue

            start_movie_window_attempt(manifest_path, window_index=manifest_index)
            try:
                result = processor.process(
                    window_plan.plan,
                    planned_window,
                    window_index=manifest_index,
                )
                if result.status != "completed" or result.artifact_path is None:
                    raise RuntimeError(
                        "A manifest-owned v3 window did not produce a durable artifact: "
                        f"status={result.status!r}, reason={result.reason!r}."
                    )
                mark_movie_window_completed(
                    manifest_path,
                    window_index=manifest_index,
                    artifact_path=result.artifact_path,
                )
            except BaseException as exc:
                fail_movie_window_attempt(
                    manifest_path,
                    window_index=manifest_index,
                    error=f"{type(exc).__name__}: {exc}",
                    status="interrupted" if not isinstance(exc, Exception) else "failed",
                )
                raise

            completed_indexes.add(manifest_index)
            if progress_callback is not None:
                progress_callback(
                    len(completed_indexes),
                    total_windows,
                    manifest_index,
                    result,
                )

            # The callback may inspect the decoded frames, but movie-level
            # results must not keep those full-resolution image arrays alive.
            result = replace(result, analysis_window=None)
            results.append(result)
        finish_movie_run_manifest(manifest_path, status="completed")
    except Exception as exc:
        finish_movie_run_manifest(
            manifest_path,
            status="failed",
            error=f"{type(exc).__name__}: {exc}",
        )
        raise
    except BaseException as exc:
        finish_movie_run_manifest(
            manifest_path,
            status="interrupted",
            error=f"{type(exc).__name__}: {exc}",
        )
        raise

    final_manifest = read_movie_run_manifest(manifest_path)
    return Pass1V3MovieRunResult(
        run_id=run_id,
        output_directory=output,
        manifest_path=manifest_path,
        window_plan=window_plan,
        window_results=tuple(results),
        previously_completed_window_count=previous_completed_count,
        completed_window_count=final_manifest["completed_window_count"],
    )
