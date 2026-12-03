from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal, ROUND_CEILING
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
    cutsheet_enabled: bool = False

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
    """Run Pass 1 over a selected movie range and persist each completed window.

    Range boundaries and all sampled/evidence timestamps remain relative to
    the original movie timeline. The sampler and window iterator are consumed
    lazily, so only the selected range and current overlap are processed.

    Each completed window is committed through the immutable artifact writer.
    Earlier artifacts remain on disk if a later window fails. Resume/recovery
    and candidate-region consolidation remain separate movie-level work.
    """
    source = Path(media_path).expanduser().resolve()
    media = probe_media(source, ffprobe_path=config.ffprobe_path)
    if media.primary_video is None:
        raise ValueError(f"Media file contains no video stream: {source}")
    if media.duration is None or not media.duration.is_finite() or media.duration <= 0:
        raise ValueError(f"Could not determine a valid movie duration: {source}")

    range_start = parse_timestamp(config.start_seconds)
    range_end = media.duration if config.end_seconds is None else parse_timestamp(config.end_seconds)
    if range_start >= media.duration:
        raise ValueError("Analysis start must be before the end of the movie.")
    if range_end > media.duration:
        raise ValueError("Analysis end cannot exceed movie duration.")
    if range_end <= range_start:
        raise ValueError("Analysis end must be greater than analysis start.")
    analysis_range = TimeRange(range_start, range_end)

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
        cutsheet_enabled=config.cutsheet_enabled,
    )

    sampled_frames = iter_sampled_frames(
        source,
        analysis_range,
        sample_rate=config.sample_rate,
        decoder=config.decoder,
    )
    windows = iter_analysis_windows(
        sampled_frames,
        movie_duration=media.duration,
        window_seconds=config.window_seconds,
        overlap_seconds=config.overlap_seconds,
        start_seconds=analysis_range.start,
        end_seconds=analysis_range.end,
    )

    stride = config.window_seconds - config.overlap_seconds
    total_windows = int(
        (analysis_range.duration / stride).to_integral_value(rounding=ROUND_CEILING)
    )

    def on_window_complete(window_result) -> None:
        if progress_callback is not None:
            completed_count = window_result.window_index + 1
            processed_until = min(
                analysis_range.end,
                analysis_range.start + Decimal(completed_count) * stride,
            )
            progress_callback(
                completed_count,
                total_windows,
                processed_until,
                analysis_range.end,
            )

    pipeline = analyze_windows_iteratively_with_artifacts(
        windows,
        analyzer,
        frame_provider,
        artifact_config,
        on_window_complete=on_window_complete,
    )

    return MovieAnalysisResult(
        media=media,
        run_id=config.run_id,
        output_directory=config.output_directory,
        pipeline=pipeline,
        analysis_range=analysis_range,
    )
