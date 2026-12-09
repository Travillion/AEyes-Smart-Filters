from __future__ import annotations

import json
import os
import tempfile
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from time import perf_counter

from aeyes.analysis.artifact_pipeline import (
    ArtifactRunConfig,
    analyze_windows_iteratively_with_artifacts,
)
from aeyes.analysis.artifacts import (
    MovieIdentity,
    ProcessingMetadata,
    window_artifact_filename,
)
from aeyes.analysis.iterative import INITIAL_IMAGE_BUDGET
from aeyes.analysis.iterative_pipeline import IterativePipelineResult
from aeyes.analysis.iterative_protocol import AdditionalFrameProvider, IterativeAnalyzer
from aeyes.analysis.movie_run_manifest import (
    append_movie_run_configuration_revision,
    create_movie_run_manifest,
    fail_movie_window_attempt,
    finish_movie_run_manifest,
    mark_movie_window_completed,
    movie_run_resume_boundary,
    read_movie_run_manifest,
    start_movie_window_attempt,
)
from aeyes.analysis.selective_transfer import (
    DEFAULT_MAX_INITIAL_IMAGES_PER_BATCH,
    iter_selective_analysis_windows,
)
from aeyes.analysis.windows import (
    DEFAULT_OVERLAP_SECONDS,
    DEFAULT_WINDOW_SECONDS,
    iter_analysis_windows,
)
from aeyes.video.probe import MediaInfo, probe_media
from aeyes.video.sampler import (
    SUPPORTED_SAMPLE_RATES,
    iter_sampled_frames,
    iter_scheduled_frame_metadata,
)
from aeyes.video.sampling import UniformFpsPolicy
from aeyes.video.timestamps import TimeRange, parse_timestamp


@dataclass(frozen=True)
class MovieAnalysisConfig:
    """Settings and provenance for one Pass 1 movie analysis."""

    output_directory: Path
    run_id: str
    processing: ProcessingMetadata
    sample_rate: int = 6
    decoder: str = "d3d11va"
    window_seconds: Decimal = DEFAULT_WINDOW_SECONDS
    overlap_seconds: Decimal = DEFAULT_OVERLAP_SECONDS
    start_seconds: Decimal = Decimal(0)
    end_seconds: Decimal | None = None
    ffprobe_path: str | None = None
    cutsheet_enabled: bool = True
    resume: bool = False

    def __post_init__(self) -> None:
        if not self.run_id.strip():
            raise ValueError("run_id cannot be empty.")
        if self.processing.stage != "pass1":
            raise ValueError("Movie analysis requires processing.stage='pass1'.")
        if isinstance(self.sample_rate, bool) or self.sample_rate not in SUPPORTED_SAMPLE_RATES:
            raise ValueError(
                f"Unsupported sample rate: {self.sample_rate}. "
                f"Choose one of {SUPPORTED_SAMPLE_RATES}."
            )
        if self.decoder not in {"software", "d3d11va"}:
            raise ValueError("decoder must be 'software' or 'd3d11va'.")
        if self.window_seconds <= 0:
            raise ValueError("window_seconds must be positive.")
        if self.overlap_seconds < 0 or self.overlap_seconds >= self.window_seconds:
            raise ValueError("overlap_seconds must be non-negative and less than window_seconds.")
        if self.start_seconds < 0:
            raise ValueError("start_seconds must be non-negative.")
        if self.end_seconds is not None and self.end_seconds <= self.start_seconds:
            raise ValueError("end_seconds must be greater than start_seconds.")


@dataclass(frozen=True)
class MovieAnalysisResult:
    """Summary of a completed movie Pass 1 run."""

    media: MediaInfo
    run_id: str
    output_directory: Path
    pipeline: IterativePipelineResult
    analysis_range: TimeRange
    run_started_at: str
    analysis_finished_at: str
    total_elapsed_seconds: float
    metadata_prepass_seconds: float | None
    window_processing_seconds: float
    previously_completed_window_count: int = 0

    @property
    def completed_window_count(self) -> int:
        return self.previously_completed_window_count + len(self.pipeline.windows)


ProgressCallback = Callable[[int, int, Decimal, Decimal], None]


def analyze_movie_pass1(
    media_path: str | Path,
    analyzer: IterativeAnalyzer,
    frame_provider: AdditionalFrameProvider,
    config: MovieAnalysisConfig,
    *,
    progress_callback: ProgressCallback | None = None,
) -> MovieAnalysisResult:
    """Run Pass 1 and maintain a durable movie-level manifest as windows finish."""
    run_started_at = datetime.now(UTC).isoformat()
    run_started_clock = perf_counter()
    source = Path(media_path).expanduser().resolve()
    media = probe_media(source, ffprobe_path=config.ffprobe_path)
    if media.primary_video is None:
        raise ValueError(f"Media file contains no video stream: {source}")
    if media.duration is None or not media.duration.is_finite() or media.duration <= 0:
        raise ValueError(f"Could not determine a valid movie duration: {source}")

    requested_start = parse_timestamp(config.start_seconds)
    requested_end = (
        media.duration if config.end_seconds is None else parse_timestamp(config.end_seconds)
    )

    stat = source.stat()
    movie = MovieIdentity(
        source_path=str(source),
        file_size_bytes=stat.st_size,
        modified_time_ns=stat.st_mtime_ns,
        duration_seconds=media.duration,
    )
    manifest_path = config.output_directory / "run-manifest.json"
    if config.resume:
        existing = read_movie_run_manifest(manifest_path)
        expected_movie = {
            "source_path": movie.source_path,
            "file_size_bytes": movie.file_size_bytes,
            "modified_time_ns": movie.modified_time_ns,
            "fingerprint": movie.fingerprint,
            "duration_seconds": format(movie.duration_seconds, "f"),
        }
        if existing.get("movie") != expected_movie:
            raise ValueError("Cannot resume: movie identity differs from the original run.")
        original_range = existing.get("analysis_range", {})
        range_start = Decimal(original_range["start_seconds"])
        range_end = Decimal(original_range["end_seconds"])
        if requested_start != range_start or requested_end != range_end:
            raise ValueError(
                "Cannot resume: the original analysis range is immutable; "
                "start/end must match the existing run."
            )
        if existing.get("run_id") != config.run_id:
            raise ValueError("Resume run_id does not match the existing manifest.")
        if existing.get("status") not in {"running", "failed", "interrupted"}:
            raise ValueError(f"Cannot resume movie run with status {existing.get('status')!r}.")
        analysis_range = TimeRange(range_start, range_end)
        resume_boundary = movie_run_resume_boundary(manifest_path)
        # Boundary calculation reconciles durable orphan artifacts; refresh the
        # manifest so summary counts include any completions recovered there.
        existing = read_movie_run_manifest(manifest_path)
        generation_range = TimeRange(resume_boundary, range_end)
    else:
        range_start = requested_start
        range_end = requested_end
        if range_start < 0 or range_start >= media.duration:
            raise ValueError("Analysis start must be before the end of the movie.")
        if range_end > media.duration:
            raise ValueError("Analysis end cannot exceed movie duration.")
        if range_end <= range_start:
            raise ValueError("Analysis end must be greater than analysis start.")
        analysis_range = TimeRange(range_start, range_end)
        generation_range = analysis_range

    if range_start < 0 or range_start >= media.duration:
        raise ValueError("Analysis start must be before the end of the movie.")
    if range_end > media.duration:
        raise ValueError("Analysis end cannot exceed movie duration.")
    if range_end <= range_start:
        raise ValueError("Analysis end must be greater than analysis start.")

    stride = config.window_seconds - config.overlap_seconds
    expected_windows: list[tuple[Decimal, Decimal]] = []
    window_start = generation_range.start
    while window_start < generation_range.end:
        window_end = min(window_start + config.window_seconds, generation_range.end)
        expected_windows.append((window_start, window_end))
        if window_end >= generation_range.end:
            break
        window_start += stride

    config_record = {
        "sample_rate": config.sample_rate,
        "decoder": config.decoder,
        "window_seconds": str(config.window_seconds),
        "overlap_seconds": str(config.overlap_seconds),
        "start_seconds": str(analysis_range.start),
        "end_seconds": str(analysis_range.end),
        "cutsheet_enabled": config.cutsheet_enabled,
        "ffprobe_path": config.ffprobe_path,
        "initial_image_transfer": (
            "selective_batched" if config.decoder == "d3d11va" else "all_candidates"
        ),
        "initial_image_budget": INITIAL_IMAGE_BUDGET,
        "max_initial_images_per_batch": (
            DEFAULT_MAX_INITIAL_IMAGES_PER_BATCH if config.decoder == "d3d11va" else None
        ),
    }
    if config.resume:
        previous_completed = sum(
            window.get("status") == "completed" for window in existing.get("windows", [])
        )
        allocated_indexes = append_movie_run_configuration_revision(
            manifest_path,
            processing=config.processing,
            configuration=config_record,
            resume_boundary=generation_range.start,
            new_windows=expected_windows,
            reason="flexible-resume",
            overrides={
                "sample_rate": config.sample_rate,
                "decoder": config.decoder,
                "window_seconds": str(config.window_seconds),
                "overlap_seconds": str(config.overlap_seconds),
                "model_id": config.processing.model_id,
                "prompt_version": config.processing.prompt_version,
                "response_schema_version": config.processing.response_schema_version,
            },
        )
    else:
        create_movie_run_manifest(
            manifest_path,
            run_id=config.run_id,
            movie=movie,
            processing=config.processing,
            analysis_range=analysis_range,
            expected_windows=expected_windows,
            configuration=config_record,
        )
        previous_completed = 0
        allocated_indexes = list(range(len(expected_windows)))

    window_bounds = dict(zip(allocated_indexes, expected_windows, strict=True))
    local_to_global = dict(enumerate(allocated_indexes))

    try:
        artifact_config = ArtifactRunConfig(
            output_directory=config.output_directory,
            run_id=config.run_id,
            movie=movie,
            processing=config.processing,
            cutsheet_enabled=config.cutsheet_enabled,
        )
        metadata_prepass_seconds: float | None = None
        if config.decoder == "d3d11va":
            metadata_prepass_started = perf_counter()
            candidate_schedule = UniformFpsPolicy(config.sample_rate).build_schedule(
                generation_range
            )
            metadata_frames = tuple(
                iter_scheduled_frame_metadata(
                    source,
                    candidate_schedule,
                    decoder=config.decoder,
                )
            )
            metadata_windows = tuple(
                window
                for window in iter_analysis_windows(
                    metadata_frames,
                    movie_duration=media.duration,
                    window_seconds=config.window_seconds,
                    overlap_seconds=config.overlap_seconds,
                    start_seconds=generation_range.start,
                    end_seconds=generation_range.end,
                )
            )
            windows = (
                replace(window, index=local_to_global[window.index])
                for window in iter_selective_analysis_windows(
                    source,
                    metadata_windows,
                    decoder=config.decoder,
                    image_budget=INITIAL_IMAGE_BUDGET,
                    max_images_per_batch=DEFAULT_MAX_INITIAL_IMAGES_PER_BATCH,
                )
            )
            metadata_prepass_seconds = perf_counter() - metadata_prepass_started
        else:
            # Keep the established one-pass software path until its separate
            # two-pass performance tradeoff has been measured.
            sampled_frames = iter_sampled_frames(
                source,
                generation_range,
                sample_rate=config.sample_rate,
                decoder=config.decoder,
            )
            windows = (
                replace(window, index=local_to_global[window.index])
                for window in iter_analysis_windows(
                    sampled_frames,
                    movie_duration=media.duration,
                    window_seconds=config.window_seconds,
                    overlap_seconds=config.overlap_seconds,
                    start_seconds=generation_range.start,
                    end_seconds=generation_range.end,
                )
            )
        total_windows = len(expected_windows)
        completed_this_invocation = 0

        def on_window_complete(window_result) -> None:
            index = window_result.window_index
            nonlocal completed_this_invocation
            if index not in window_bounds:
                raise RuntimeError(f"Unexpected completed window index: {index}.")
            start, _ = window_bounds[index]
            artifact_path = config.output_directory / window_artifact_filename(index, start)
            if not artifact_path.is_file():
                raise RuntimeError(
                    f"Window {index} completed without its expected artifact: {artifact_path}"
                )
            mark_movie_window_completed(
                manifest_path,
                window_index=index,
                artifact_path=artifact_path,
            )
            if progress_callback is not None:
                completed_this_invocation += 1
                local_index = completed_this_invocation - 1
                # A non-final window only owns its primary region up to
                # the successor's start; the final window owns its full tail.
                processed_until = (
                    expected_windows[local_index + 1][0]
                    if local_index + 1 < len(expected_windows)
                    else expected_windows[local_index][1]
                )
                progress_callback(
                    completed_this_invocation,
                    total_windows,
                    processed_until,
                    analysis_range.end,
                )

        window_processing_started = perf_counter()

        def on_attempt_start(index: int) -> None:
            start_movie_window_attempt(manifest_path, window_index=index)

        def on_attempt_failure(index: int, error: BaseException) -> None:
            fail_movie_window_attempt(
                manifest_path,
                window_index=index,
                error=f"{type(error).__name__}: {error}",
                status="interrupted" if not isinstance(error, Exception) else "failed",
            )

        pipeline = analyze_windows_iteratively_with_artifacts(
            windows,
            analyzer,
            frame_provider,
            artifact_config,
            on_window_complete=on_window_complete,
            on_attempt_start=on_attempt_start,
            on_attempt_failure=on_attempt_failure,
        )
        window_processing_seconds = perf_counter() - window_processing_started
        analysis_finished_at = datetime.now(UTC).isoformat()
        total_elapsed_seconds = perf_counter() - run_started_clock
        result = MovieAnalysisResult(
            media=media,
            run_id=config.run_id,
            output_directory=config.output_directory,
            pipeline=pipeline,
            analysis_range=analysis_range,
            run_started_at=run_started_at,
            analysis_finished_at=analysis_finished_at,
            total_elapsed_seconds=total_elapsed_seconds,
            metadata_prepass_seconds=metadata_prepass_seconds,
            window_processing_seconds=window_processing_seconds,
            previously_completed_window_count=previous_completed,
        )
        _write_movie_run_summary(result)
        finish_movie_run_manifest(manifest_path, status="completed")
    except Exception as exc:
        _record_terminal_state_after_error(manifest_path, "failed", exc)
        raise
    except BaseException as exc:
        _record_terminal_state_after_error(manifest_path, "interrupted", exc)
        raise

    return result


def movie_analysis_summary(result: MovieAnalysisResult) -> dict[str, object]:
    """Build the compact human-readable summary for a completed Pass 1 run."""
    return {
        "run_id": result.run_id,
        "media": str(result.media.path),
        "movie_duration_seconds": str(result.media.duration),
        "analysis_range": {
            "start_seconds": str(result.analysis_range.start),
            "end_seconds": str(result.analysis_range.end),
        },
        "completed_windows": result.completed_window_count,
        "windows_completed_this_invocation": len(result.pipeline.windows),
        "previously_completed_windows": result.previously_completed_window_count,
        "finding_counts_scope": (
            "findings, candidates, and deferred observations below cover only windows "
            "processed during this invocation; prior window outcomes remain in their artifacts"
        ),
        "timing": {
            "run_started_at": result.run_started_at,
            "analysis_finished_at": result.analysis_finished_at,
            "total_elapsed_seconds": round(result.total_elapsed_seconds, 3),
            "metadata_prepass_seconds": (
                round(result.metadata_prepass_seconds, 3)
                if result.metadata_prepass_seconds is not None
                else None
            ),
            "window_processing_seconds": round(result.window_processing_seconds, 3),
            "window_processing_includes": [
                "selective image transfer and normalization",
                "iterative model analysis",
                "window artifact and cutsheet persistence",
            ],
            "total_elapsed_scope": (
                "orchestration entry through final window processing; "
                "excludes final summary and manifest finalization"
            ),
        },
        "findings": len(result.pipeline.findings),
        "uncertain_candidates": len(result.pipeline.candidates),
        "deferred_observations": len(result.pipeline.observations),
        "artifact_directory": str(result.output_directory),
        "run_manifest": str(result.output_directory / "run-manifest.json"),
    }


def _write_movie_run_summary(result: MovieAnalysisResult) -> Path:
    """Atomically persist the final summary before returning a successful run."""
    target = result.output_directory / "run-summary.json"
    serialized = (
        json.dumps(
            movie_analysis_summary(result),
            indent=2,
            ensure_ascii=False,
            allow_nan=False,
        )
        + "\n"
    )
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{target.name}.", suffix=".tmp", dir=target.parent
    )
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(serialized)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary_name, target)
    finally:
        if os.path.exists(temporary_name):
            os.unlink(temporary_name)
    return target


def _record_terminal_state_after_error(
    manifest_path: Path,
    status: str,
    original_error: BaseException,
) -> None:
    """Record failure/interruption without masking the original exception."""
    try:
        finish_movie_run_manifest(
            manifest_path,
            status=status,
            error=f"{type(original_error).__name__}: {original_error}",
        )
    except Exception as manifest_error:  # noqa: BLE001
        # Preserve the original failure if recording its terminal state fails.
        original_error.add_note(
            "Additionally, the movie run manifest could not be updated: "
            f"{type(manifest_error).__name__}: {manifest_error}"
        )
