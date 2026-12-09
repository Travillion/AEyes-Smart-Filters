from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from decimal import Decimal
from pathlib import Path
from typing import Protocol

from aeyes.analysis.artifacts import MovieIdentity, ProcessingMetadata
from aeyes.analysis.ollama_pass1_v3 import (
    PASS1_V3_MAX_IMAGES,
    Pass1V3AnalyzerResult,
)
from aeyes.analysis.pass1_artifacts_v3 import (
    Pass1V3WindowArtifact,
    build_pass1_v3_window_artifact,
    write_pass1_v3_window_artifact,
)
from aeyes.analysis.pass1_evidence_v3 import parse_pass1_v3_analyzer_result
from aeyes.analysis.selection_planner import (
    PlannedSelectionWindow,
    SelectionWindowPlan,
)
from aeyes.analysis.window_budget import Pass1WindowBudget
from aeyes.analysis.windows import AnalysisWindow
from aeyes.video.sampler import SampledFrame, iter_scheduled_frames
from aeyes.video.sampling import SamplingSchedule


class Pass1V3Analyzer(Protocol):
    """One-request v3 analyzer contract consumed by the window processor."""

    def analyze(
        self,
        window: AnalysisWindow[SampledFrame],
        *,
        primary_region_end: Decimal,
    ) -> Pass1V3AnalyzerResult:
        """Submit one initial assessment request and return its raw result."""
        ...


FrameLoader = Callable[
    [str | Path, SamplingSchedule, str],
    Iterable[SampledFrame],
]


@dataclass(frozen=True)
class Pass1V3WindowProcessResult:
    """Outcome of processing one planned window."""

    window_index: int
    status: str
    analysis_window: AnalysisWindow[SampledFrame] | None
    artifact: Pass1V3WindowArtifact | None
    artifact_path: Path | None
    reason: str | None = None


class Pass1V3WindowProcessor:
    """Decode, assess, validate, and persist one Pass 1 v3 analysis window.

    Each call decodes only the requested window range. This intentionally
    avoids the current full-range D3D11VA metadata prepass, allowing inference
    to begin after the first window is ready and allowing resume to seek
    directly to the next unfinished window.
    """

    def __init__(
        self,
        *,
        media_path: str | Path,
        analyzer: Pass1V3Analyzer,
        movie: MovieIdentity,
        processing: ProcessingMetadata,
        run_id: str,
        output_directory: str | Path,
        decoder: str = "d3d11va",
        budget: Pass1WindowBudget = Pass1WindowBudget(),
        frame_loader: FrameLoader = iter_scheduled_frames,
    ) -> None:
        if processing.stage != "pass1":
            raise ValueError("Pass 1 v3 window processing requires stage='pass1'.")
        if not run_id.strip():
            raise ValueError("run_id cannot be empty.")
        if decoder not in {"software", "d3d11va"}:
            raise ValueError("decoder must be 'software' or 'd3d11va'.")
        if budget.initial_image_budget > PASS1_V3_MAX_IMAGES:
            raise ValueError(
                "Configured initial image budget exceeds the v3 analyzer limit: "
                f"{budget.initial_image_budget} > {PASS1_V3_MAX_IMAGES}."
            )
        self.media_path = Path(media_path).expanduser().resolve()
        self.analyzer = analyzer
        self.movie = movie
        self.processing = processing
        self.run_id = run_id
        self.output_directory = Path(output_directory)
        self.decoder = decoder
        self.budget = budget
        self.frame_loader = frame_loader

    def process(
        self,
        plan: SelectionWindowPlan,
        planned_window: PlannedSelectionWindow,
        *,
        window_index: int | None = None,
    ) -> Pass1V3WindowProcessResult:
        """Process one saved plan entry, using its exact global cadence indexes."""
        if not isinstance(plan, SelectionWindowPlan):
            raise TypeError("plan must be a SelectionWindowPlan.")
        if planned_window not in plan.windows:
            raise ValueError("planned_window must belong to the supplied selection plan.")

        artifact_index = planned_window.index if window_index is None else window_index
        if (
            isinstance(artifact_index, bool)
            or not isinstance(artifact_index, int)
            or artifact_index < 0
        ):
            raise ValueError("window_index must be a non-negative integer.")

        primary_indices = planned_window.selection_indices
        if not primary_indices:
            return Pass1V3WindowProcessResult(
                window_index=artifact_index,
                status="skipped_no_targets",
                analysis_window=None,
                artifact=None,
                artifact_path=None,
                reason="The primary ownership region contains no scheduled target frames.",
            )

        schedule = plan.schedule
        analysis_indices = schedule.indices_in(planned_window.analysis_range)
        analysis_timestamps = tuple(
            schedule.timestamp_at(index) for index in analysis_indices
        )
        if not analysis_timestamps:
            raise ValueError("A window with primary targets must contain analysis timestamps.")

        window_schedule = SamplingSchedule(
            time_range=planned_window.analysis_range,
            targets=analysis_timestamps,
            strategy="pass1_v3_window",
        )
        decoded = tuple(
            self.frame_loader(self.media_path, window_schedule, self.decoder)
        )
        if len(decoded) != len(analysis_indices):
            raise ValueError(
                "Window decoder returned an incomplete selection: "
                f"{len(decoded)} of {len(analysis_indices)} frames."
            )

        requested_timestamps = window_schedule.requested_timestamps
        previous_timestamp: Decimal | None = None
        validated_frames = []
        for frame, requested, global_index in zip(
            decoded,
            requested_timestamps,
            analysis_indices,
            strict=True,
        ):
            if frame.requested_timestamp != requested:
                raise ValueError(
                    "Window decoder returned a frame for an unexpected requested timestamp."
                )
            if (
                frame.timestamp < requested
                or frame.timestamp >= planned_window.analysis_range.end
            ):
                raise ValueError(
                    "Window decoder returned an actual timestamp outside its requested range."
                )
            if previous_timestamp is not None and frame.timestamp < previous_timestamp:
                raise ValueError("Window decoder timestamps must be non-decreasing.")
            previous_timestamp = frame.timestamp
            validated_frames.append(replace(frame, index=global_index))
        frames = tuple(validated_frames)
        if len(frames) > self.budget.initial_image_budget:
            raise ValueError(
                "Planned window exceeds the initial image budget: "
                f"{len(frames)} > {self.budget.initial_image_budget}."
            )

        analysis_window = AnalysisWindow(
            index=artifact_index,
            time_range=planned_window.analysis_range,
            frames=frames,
        )
        if not any(frame.timestamp < planned_window.primary_range.end for frame in frames):
            return Pass1V3WindowProcessResult(
                window_index=artifact_index,
                status="skipped_no_targets",
                analysis_window=analysis_window,
                artifact=None,
                artifact_path=None,
                reason=(
                    "No decoded source frames fall inside the primary ownership region; "
                    "the successor window owns the selected content."
                ),
            )

        analyzer_result = self.analyzer.analyze(
            analysis_window,
            primary_region_end=planned_window.primary_range.end,
        )
        if len(analyzer_result.manifest.frames) > self.budget.initial_image_budget:
            raise ValueError(
                "Analyzer request exceeds the initial image budget: "
                f"{len(analyzer_result.manifest.frames)} > "
                f"{self.budget.initial_image_budget}."
            )
        evidence = parse_pass1_v3_analyzer_result(analyzer_result)
        artifact = build_pass1_v3_window_artifact(
            analyzer_result,
            evidence,
            run_id=self.run_id,
            movie=self.movie,
            window=analysis_window,
            processing=self.processing,
        )
        artifact_path = write_pass1_v3_window_artifact(
            self.output_directory,
            artifact,
        )
        return Pass1V3WindowProcessResult(
            window_index=artifact_index,
            status="completed",
            analysis_window=analysis_window,
            artifact=artifact,
            artifact_path=artifact_path,
        )
