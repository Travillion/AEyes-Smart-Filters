from __future__ import annotations

import json
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from decimal import Decimal
from fractions import Fraction
from pathlib import Path
from typing import Any

from aeyes.analysis.artifacts import (
    FrameObservation,
    ModelInteraction,
    MovieIdentity,
    ObservationStatus,
    ProcessingMetadata,
    WindowArtifact,
    write_window_artifact,
)
from aeyes.analysis.iterative_pipeline import IterativePipelineResult, WindowAnalysisResult, analyze_windows_iteratively
from aeyes.analysis.cutsheet import write_window_cutsheet
from aeyes.analysis.iterative_protocol import AdditionalFrameProvider, IterativeAnalysisContext, IterativeAnalyzer
from aeyes.analysis.windows import AnalysisWindow


@dataclass(frozen=True)
class ArtifactRunConfig:
    """Required run identity and provenance for Pass 1 window persistence."""

    output_directory: Path
    run_id: str
    movie: MovieIdentity
    processing: ProcessingMetadata
    cutsheet_enabled: bool = True

    def __post_init__(self) -> None:
        if not self.run_id.strip():
            raise ValueError("Artifact run_id cannot be empty.")
        if self.processing.stage != "pass1":
            raise ValueError("Pass 1 artifact persistence requires processing.stage='pass1'.")


@dataclass(frozen=True)
class _CapturedInteraction:
    window: AnalysisWindow
    context: IterativeAnalysisContext
    raw_response: str
    payload: Mapping[str, Any]


class _RecordingAnalyzer:
    def __init__(self, analyzer: IterativeAnalyzer) -> None:
        self._analyzer = analyzer
        self.interactions: list[_CapturedInteraction] = []

    def analyze(
        self,
        window: AnalysisWindow,
        context: IterativeAnalysisContext,
    ) -> str | Mapping[str, Any]:
        response = self._analyzer.analyze(window, context)
        if isinstance(response, str):
            raw_response = response
            payload = json.loads(response)
        elif isinstance(response, Mapping):
            payload = dict(response)
            raw_response = json.dumps(payload, ensure_ascii=False, allow_nan=False, sort_keys=True)
        else:
            raise TypeError("Iterative analyzer must return a JSON string or mapping.")
        if not isinstance(payload, Mapping):
            raise ValueError("Iterative analyzer response must be a JSON object.")
        self.interactions.append(_CapturedInteraction(window, context, raw_response, payload))
        return response


def analyze_windows_iteratively_with_artifacts(
    windows: Iterable[AnalysisWindow],
    analyzer: IterativeAnalyzer,
    frame_provider: AdditionalFrameProvider,
    config: ArtifactRunConfig,
    *,
    on_window_complete: Callable[[WindowAnalysisResult], None] | None = None,
) -> IterativePipelineResult:
    """Run the existing Pass 1 loop and persist one immutable artifact per completed window.

    The wrapped analyzer records the exact submitted frame sequence and each raw
    model response. The underlying iterative pipeline remains the authority for
    validation, follow-up extraction, and final decisions.
    """
    recording = _RecordingAnalyzer(analyzer)

    def persist_completed_window(window_result: WindowAnalysisResult) -> None:
        captured = [
            item for item in recording.interactions
            if item.window.index == window_result.window_index
        ]
        if not captured:
            raise RuntimeError(
                f"No model interactions were captured for window {window_result.window_index}."
            )
        first_window = captured[0].window
        model_interactions = tuple(
            ModelInteraction(
                request_round=item.context.request_round,
                request={
                    "primary_region_end": str(item.context.primary_region_end),
                    "has_successor": item.context.has_successor,
                    "remaining_image_budget": item.context.remaining_image_budget,
                    "frames": [
                        {
                            "frame_index": index,
                            "requested_timestamp": str(frame.requested_timestamp),
                            "actual_timestamp": str(frame.timestamp),
                            "pts": frame.pts,
                            "time_base_numerator": Fraction(frame.time_base).numerator,
                            "time_base_denominator": Fraction(frame.time_base).denominator,
                            "width": frame.width,
                            "height": frame.height,
                        }
                        for index, frame in enumerate(item.window.frames)
                    ],
                },
                raw_response=item.raw_response,
                parsed_response=dict(item.payload),
                remaining_image_budget=item.context.remaining_image_budget,
            )
            for item in captured
        )
        observations = _observations_for_window(
            captured,
            window_result.window_index,
            config.processing.model_id,
        )
        artifact = WindowArtifact(
            run_id=config.run_id,
            movie=config.movie,
            window_index=window_result.window_index,
            start_seconds=first_window.start,
            end_seconds=first_window.end,
            processing=config.processing,
            interactions=model_interactions,
            observations=observations,
        )
        write_window_artifact(config.output_directory, artifact)
        if config.cutsheet_enabled:
            write_window_cutsheet(config.output_directory, captured, window_result)
        if on_window_complete is not None:
            on_window_complete(window_result)
        # Captured interactions retain the submitted SampledFrame objects,
        # including their RGB arrays. Once this window's durable artifacts and
        # completion callback succeed, release those references before the next
        # bounded image batch is loaded.
        recording.interactions[:] = [
            item for item in recording.interactions
            if item.window.index != window_result.window_index
        ]

    return analyze_windows_iteratively(
        windows,
        recording,
        frame_provider,
        on_window_complete=persist_completed_window,
    )

def _observations_for_window(
    interactions: list[_CapturedInteraction],
    window_index: int,
    model_id: str,
) -> tuple[FrameObservation, ...]:
    observations: list[FrameObservation] = []
    seen: set[tuple[int, int]] = set()
    for interaction in interactions:
        assessments = interaction.payload.get("frame_assessments", [])
        if not isinstance(assessments, list):
            continue
        frames = interaction.window.frames
        for assessment in assessments:
            if not isinstance(assessment, Mapping):
                continue
            frame_index = assessment.get("frame_index")
            status_raw = assessment.get("assessment")
            if isinstance(frame_index, bool) or not isinstance(frame_index, int):
                continue
            if frame_index < 0 or frame_index >= len(frames):
                continue
            try:
                status = ObservationStatus(status_raw)
            except (TypeError, ValueError):
                continue
            reason = assessment.get("reason")
            if not isinstance(reason, str) or not reason.strip():
                continue
            key = (interaction.context.request_round, frame_index)
            if key in seen:
                continue
            seen.add(key)
            frame = frames[frame_index]
            time_base = Fraction(frame.time_base)
            category = assessment.get("category")
            subcategory = assessment.get("subcategory")
            if not isinstance(category, str):
                category = None
                subcategory = None
            elif not isinstance(subcategory, str):
                subcategory = None
            observations.append(FrameObservation(
                observation_id=f"w{window_index:06d}-r{interaction.context.request_round:02d}-f{frame_index:03d}",
                timestamp=frame.timestamp,
                pts=frame.pts,
                time_base_numerator=time_base.numerator,
                time_base_denominator=time_base.denominator,
                status=status,
                reason=reason,
                source_window_index=window_index,
                source_frame_index=frame.index,
                request_round=interaction.context.request_round,
                model_id=model_id,
                category=category,
                subcategory=subcategory,
            ))
    return tuple(observations)
