from __future__ import annotations

import json
import os
import tempfile
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, replace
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
from aeyes.analysis.cutsheet import write_window_cutsheet
from aeyes.analysis.iterative_pipeline import (
    IterativePipelineResult,
    WindowAnalysisResult,
    analyze_windows_iteratively,
)
from aeyes.analysis.iterative_protocol import (
    AdditionalFrameProvider,
    IterativeAnalysisContext,
    IterativeAnalyzer,
)
from aeyes.analysis.response import AnalyzerResponseError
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
    payload: Mapping[str, Any] | None
    correction_attempts: tuple[Mapping[str, Any], ...] = ()


class _RecordingAnalyzer:
    def __init__(
        self,
        analyzer: IterativeAnalyzer,
        on_attempt_start: Callable[[int], None] | None = None,
    ) -> None:
        self._analyzer = analyzer
        self._on_attempt_start = on_attempt_start
        self._started_windows: set[int] = set()
        self.active_window_index: int | None = None
        self.interactions: list[_CapturedInteraction] = []

    def analyze(
        self,
        window: AnalysisWindow,
        context: IterativeAnalysisContext,
    ) -> str | Mapping[str, Any]:
        if window.index not in self._started_windows:
            if self._on_attempt_start is not None:
                self._on_attempt_start(window.index)
            self._started_windows.add(window.index)
        self.active_window_index = window.index
        response = self._analyzer.analyze(window, context)
        if isinstance(response, str):
            raw_response = response
            try:
                payload = json.loads(response)
            except json.JSONDecodeError:
                # Keep malformed model output available for the failure diagnostic.
                payload = None
        elif isinstance(response, Mapping):
            payload = dict(response)
            raw_response = json.dumps(payload, ensure_ascii=False, allow_nan=False, sort_keys=True)
        else:
            raise TypeError("Iterative analyzer must return a JSON string or mapping.")
        if not isinstance(payload, Mapping):
            payload = None
        self.interactions.append(_CapturedInteraction(window, context, raw_response, payload))
        return response

    def correct_response(
        self,
        window: AnalysisWindow,
        context: IterativeAnalysisContext,
        original_response: str | Mapping[str, Any],
        validation_error: AnalyzerResponseError,
    ) -> str | Mapping[str, Any] | None:
        """Record one delegated correction attempt alongside its original turn."""
        corrector = getattr(self._analyzer, "correct_response", None)
        if not callable(corrector):
            return None
        if not self.interactions:
            raise RuntimeError("Cannot correct a response before recording its original turn.")
        interaction = self.interactions[-1]
        try:
            corrected = corrector(
                window,
                context,
                interaction.raw_response,
                str(validation_error),
            )
        except Exception as exc:
            attempt = {
                "validation_error": str(validation_error),
                "correction_error": f"{type(exc).__name__}: {exc}",
            }
            self.interactions[-1] = replace(
                interaction,
                correction_attempts=(*interaction.correction_attempts, attempt),
            )
            raise AnalyzerResponseError(
                f"The response-correction request failed: {type(exc).__name__}: {exc}"
            ) from exc
        if isinstance(corrected, str):
            corrected_raw = corrected
            try:
                corrected_payload = json.loads(corrected)
            except json.JSONDecodeError:
                corrected_payload = None
        elif isinstance(corrected, Mapping):
            corrected_payload = dict(corrected)
            corrected_raw = json.dumps(
                corrected_payload, ensure_ascii=False, allow_nan=False, sort_keys=True
            )
        else:
            raise TypeError("Response corrector must return a JSON string or mapping.")
        attempt = {
            "validation_error": str(validation_error),
            "corrected_raw_response": corrected_raw,
        }
        self.interactions[-1] = replace(
            interaction,
            payload=corrected_payload if isinstance(corrected_payload, Mapping) else None,
            correction_attempts=(*interaction.correction_attempts, attempt),
        )
        return corrected


def analyze_windows_iteratively_with_artifacts(
    windows: Iterable[AnalysisWindow],
    analyzer: IterativeAnalyzer,
    frame_provider: AdditionalFrameProvider,
    config: ArtifactRunConfig,
    *,
    on_window_complete: Callable[[WindowAnalysisResult], None] | None = None,
    on_attempt_start: Callable[[int], None] | None = None,
    on_attempt_failure: Callable[[int, BaseException], None] | None = None,
) -> IterativePipelineResult:
    """Run the existing Pass 1 loop and persist one immutable artifact per completed window.

    The wrapped analyzer records the exact submitted frame sequence and each raw
    model response. The underlying iterative pipeline remains the authority for
    validation, follow-up extraction, and final decisions.
    """
    recording = _RecordingAnalyzer(analyzer, on_attempt_start)

    def persist_completed_window(window_result: WindowAnalysisResult) -> None:
        captured = [
            item
            for item in recording.interactions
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
                    "correction_attempts": list(item.correction_attempts),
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
                parsed_response=dict(item.payload or {}),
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
        # The immutable artifact is the commit marker for a completed window.
        # Persist the optional-but-required-for-this-run cutsheet first, so a
        # recoverable orphan artifact always has all configured outputs.
        if config.cutsheet_enabled:
            write_window_cutsheet(config.output_directory, captured, window_result)
        write_window_artifact(config.output_directory, artifact)
        if on_window_complete is not None:
            on_window_complete(window_result)
        # Captured interactions retain the submitted SampledFrame objects,
        # including their RGB arrays. Once this window's durable artifacts and
        # completion callback succeed, release those references before the next
        # bounded image batch is loaded.
        recording.interactions[:] = [
            item
            for item in recording.interactions
            if item.window.index != window_result.window_index
        ]
        recording.active_window_index = None

    try:
        return analyze_windows_iteratively(
            windows,
            recording,
            frame_provider,
            on_window_complete=persist_completed_window,
        )
    except BaseException as exc:
        if isinstance(exc, AnalyzerResponseError) and recording.interactions:
            try:
                _write_response_error_diagnostic(config, recording.interactions[-1], exc)
            except Exception as diagnostic_error:  # noqa: BLE001
                # Diagnostic failures must never replace the original analysis error.
                exc.add_note(
                    "The raw model response diagnostic could not be saved: "
                    f"{type(diagnostic_error).__name__}: {diagnostic_error}"
                )
        if recording.active_window_index is not None and on_attempt_failure is not None:
            try:
                on_attempt_failure(recording.active_window_index, exc)
            except Exception as history_error:  # noqa: BLE001
                # History callback failures must never replace the original analysis error.
                exc.add_note(
                    "The failed window attempt could not be recorded: "
                    f"{type(history_error).__name__}: {history_error}"
                )
        raise


def _write_response_error_diagnostic(
    config: ArtifactRunConfig,
    interaction: _CapturedInteraction,
    error: AnalyzerResponseError,
) -> Path:
    """Persist the exact model turn and submitted-frame metadata when validation fails."""
    window = interaction.window
    context = interaction.context
    diagnostic = {
        "schema_version": "1.0.0",
        "run_id": config.run_id,
        "model_id": config.processing.model_id,
        "window": {
            "index": window.index,
            "start_seconds": str(window.start),
            "end_seconds": str(window.end),
            "request_round": context.request_round,
        },
        "request_context": {
            "primary_region_end": str(context.primary_region_end),
            "has_successor": context.has_successor,
            "remaining_image_budget": context.remaining_image_budget,
        },
        "submitted_frames": [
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
            for index, frame in enumerate(window.frames)
        ],
        "error": {
            "type": type(error).__name__,
            "message": str(error),
        },
        "raw_model_response": interaction.raw_response,
        "correction_attempts": list(interaction.correction_attempts),
    }
    directory = config.output_directory / "diagnostics"
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / (
        f"window-{window.index:06d}-round-{context.request_round:02d}-response-error.json"
    )
    serialized = json.dumps(diagnostic, indent=2, ensure_ascii=False, allow_nan=False) + "\n"
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{target.name}.", suffix=".tmp", dir=directory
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


def _observations_for_window(
    interactions: list[_CapturedInteraction],
    window_index: int,
    model_id: str,
) -> tuple[FrameObservation, ...]:
    observations: list[FrameObservation] = []
    seen: set[tuple[int, int]] = set()
    for interaction in interactions:
        assessments = (interaction.payload or {}).get("frame_assessments", [])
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
            observations.append(
                FrameObservation(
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
                )
            )
    return tuple(observations)
