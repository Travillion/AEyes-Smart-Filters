from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

from aeyes.analysis.artifact_pipeline import (
    ArtifactRunConfig,
    analyze_windows_iteratively_with_artifacts,
)
from aeyes.analysis.artifacts import MovieIdentity, ProcessingMetadata
from aeyes.analysis.iterative_pipeline import IterativePipelineResult
from aeyes.analysis.iterative_protocol import AdditionalFrameProvider, IterativeAnalyzer
from aeyes.analysis.windows import (
    DEFAULT_OVERLAP_SECONDS,
    DEFAULT_WINDOW_SECONDS,
    iter_analysis_windows,
)
from aeyes.video.probe import MediaInfo, probe_media
from aeyes.video.sampler import SUPPORTED_SAMPLE_RATES, iter_sampled_frames
from aeyes.video.timestamps import TimeRange


@dataclass(frozen=True)
class MovieAnalysisConfig:
    """Settings and provenance for one complete Pass 1 movie analysis."""

    output_directory: Path
    run_id: str
    processing: ProcessingMetadata
    sample_rate: int = 6
    decoder: str = "d3d11va"
    window_seconds: Decimal = DEFAULT_WINDOW_SECONDS
    overlap_seconds: Decimal = DEFAULT_OVERLAP_SECONDS
    ffprobe_path: str | None = None

    def __post_init__(self) -> None:
        if not self.run_id.strip():
            raise ValueError("run_id cannot be empty.")
        if self.processing.stage != "pass1":
            raise ValueError("Movie analysis requires processing.stage='pass1'.")
        if self.sample_rate not in SUPPORTED_SAMPLE_RATES:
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


@dataclass(frozen=True)
class MovieAnalysisResult:
    """Summary of a completed movie-wide Pass 1 run."""

    media: MediaInfo
    run_id: str
    output_directory: Path
    pipeline: IterativePipelineResult

    @property
    def completed_window_count(self) -> int:
        return len(self.pipeline.windows)


ProgressCallback = Callable[[int, int, Decimal, Decimal], None]


def analyze_movie_pass1(
    media_path: str | Path,
    analyzer: IterativeAnalyzer,
    frame_provider: AdditionalFrameProvider,
    config: MovieAnalysisConfig,
    *,
    progress_callback: ProgressCallback | None = None,
) -> MovieAnalysisResult:
    """Run Pass 1 over an entire local movie and persist every completed window.

    The sampler is consumed lazily by the overlapping-window iterator. At most
    the frames needed for the current window and its overlap remain in memory;
    the complete movie is never decoded or uploaded as one in-memory object.

    Each window is committed through the existing immutable artifact writer as
    soon as its iterative analysis completes. If a later window fails, earlier
    window artifacts remain on disk. This function deliberately does not claim
    resume/recovery or candidate-region consolidation; those are separate
    movie-level milestones.
    """
    source = Path(media_path).expanduser().resolve()
    media = probe_media(source, ffprobe_path=config.ffprobe_path)
    if media.primary_video is None:
        raise ValueError(f"Media file contains no video stream: {source}")
    if media.duration is None or not media.duration.is_finite() or media.duration <= 0:
        raise ValueError(f"Could not determine a valid movie duration: {source}")

    stat = source.stat()
    movie = MovieIdentity(
        source_path=str(source),
        file_size_bytes=stat.st_size,
        modified_time_ns=stat.st_mtime_ns,
        duration_seconds=media.duration,
    )
    artifact_config = ArtifactRunConfig(
        output_directory=config.output_directory,
        run_id=config.run_id,
        movie=movie,
        processing=config.processing,
    )

    full_range = TimeRange(Decimal(0), media.duration)
    sampled_frames = iter_sampled_frames(
        source,
        full_range,
        sample_rate=config.sample_rate,
        decoder=config.decoder,
    )
    windows = iter_analysis_windows(
        sampled_frames,
        movie_duration=media.duration,
        window_seconds=config.window_seconds,
        overlap_seconds=config.overlap_seconds,
    )

    completed = 0

    def on_window_complete(window_result) -> None:
        nonlocal completed
        completed += 1
        if progress_callback is not None:
            progress_callback(
                completed,
                window_result.window_index,
                media.duration,
                min(
                    media.duration,
                    Decimal(window_result.window_index + 1)
                    * (config.window_seconds - config.overlap_seconds),
                ),
            )

    pipeline = analyze_windows_iteratively_with_artifacts(
        windows,
        analyzer,
        frame_provider,
        artifact_config,
    )
    # The artifact callback is owned by the artifact pipeline. Progress is
    # emitted from the completed result sequence after the run; artifacts are
    # still persisted incrementally while analysis proceeds.
    if progress_callback is not None:
        for index, result in enumerate(pipeline.windows, start=1):
            progress_callback(
                index,
                result.window_index,
                media.duration,
                min(
                    media.duration,
                    Decimal(result.window_index + 1)
                    * (config.window_seconds - config.overlap_seconds),
                ),
            )

    return MovieAnalysisResult(
        media=media,
        run_id=config.run_id,
        output_directory=config.output_directory,
        pipeline=pipeline,
    )
