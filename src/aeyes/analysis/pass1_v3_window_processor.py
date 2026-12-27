from __future__ import annotations

import json
import os
import tempfile
from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from decimal import Decimal
from pathlib import Path
from typing import Protocol

from aeyes.analysis.artifacts import MovieIdentity, ProcessingMetadata
from aeyes.analysis.ollama_pass1_v3 import (
    Pass1V3AnalyzerResult,
)
from aeyes.analysis.pass1_artifacts_v3 import (
    Pass1V3WindowArtifact,
    build_pass1_v3_window_artifact,
    write_pass1_v3_window_artifact,
)
from aeyes.analysis.pass1_assessment_v3 import AssessmentContractError
from aeyes.analysis.pass1_evidence_v3 import parse_pass1_v3_analyzer_result
from aeyes.analysis.review_v3 import persist_pass1_v3_window_evidence
from aeyes.analysis.selection_planner import (
    PlannedSelectionWindow,
    SelectionWindowPlan,
)
from aeyes.analysis.window_budget import Pass1ImageBudget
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


def _attempt_record(
    *,
    run_id: str,
    processing: ProcessingMetadata,
    window: AnalysisWindow[SampledFrame],
    analyzer_result: Pass1V3AnalyzerResult,
    attempt_number: int,
    validation_status: str,
    validation_error: dict[str, str] | None = None,
) -> dict:
    """Construct the original response and its ordered submission evidence."""
    submitted_frames = _submission_frames(analyzer_result.manifest)
    record = {
        "schema_version": "pass1-v3-attempt-1.0.0",
        "run_id": run_id,
        "window": {
            "index": window.index,
            "start_seconds": str(window.start),
            "end_seconds": str(window.end),
        },
        "attempt": attempt_number,
        "processing": {
            "model_id": processing.model_id,
            "prompt_version": processing.prompt_version,
            "response_schema_version": processing.response_schema_version,
            "algorithm_version": processing.algorithm_version,
            "preprocessing_version": processing.preprocessing_version,
        },
        "input_manifest": analyzer_result.manifest.to_dict(),
        "submitted_frames": submitted_frames,
        "raw_response": analyzer_result.raw_response,
        "validation": {
            "status": validation_status,
            "error": validation_error,
        },
    }
    if analyzer_result.system_prompt is not None:
        record["submission"] = {
            "system_prompt": analyzer_result.system_prompt,
            "user_prompt": analyzer_result.user_prompt,
            "image_sha256": list(analyzer_result.image_sha256),
        }
    return record


def _submission_frames(manifest):
    submitted_frames = []
    for entry in manifest.entries:
        frame = entry.frame
        time_base = frame.time_base
        submitted_frames.append(
            {
                "role": entry.role.value,
                "frame_id": entry.frame_id,
                "source_frame_index": frame.index,
                "requested_timestamp": str(frame.requested_timestamp),
                "actual_timestamp": str(frame.timestamp),
                "pts": frame.pts,
                "time_base_numerator": time_base.numerator,
                "time_base_denominator": time_base.denominator,
                "width": frame.width,
                "height": frame.height,
            }
        )
    return submitted_frames


def _write_attempt_record(output_directory: Path, record: dict) -> None:
    attempts_dir = output_directory / "attempts"
    attempts_dir.mkdir(parents=True, exist_ok=True)
    index, number = record["window"]["index"], record["attempt"]
    path = attempts_dir / f"window-{index:06d}-attempt-{number:02d}.json"
    serialized = json.dumps(record, indent=2, ensure_ascii=False, allow_nan=False) + "\n"
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=attempts_dir
    )
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(serialized)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary_name, path)
    finally:
        if os.path.exists(temporary_name):
            os.unlink(temporary_name)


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
        output_directory: str | Path | None,
        decoder: str = "d3d11va",
        budget: Pass1ImageBudget | None = None,
        frame_loader: FrameLoader = iter_scheduled_frames,
        fallback_analyzer: Pass1V3Analyzer | None = None,
        retain_attempts: bool = False,
    ) -> None:
        if processing.stage != "pass1":
            raise ValueError("Pass 1 v3 window processing requires stage='pass1'.")
        if not run_id.strip():
            raise ValueError("run_id cannot be empty.")
        if decoder not in {"software", "d3d11va"}:
            raise ValueError("decoder must be 'software' or 'd3d11va'.")
        if budget is None:
            budget = Pass1ImageBudget()
        elif not isinstance(budget, Pass1ImageBudget):
            raise TypeError("budget must be a Pass1ImageBudget.")
        self.media_path = Path(media_path).expanduser().resolve()
        self.analyzer = analyzer
        self.fallback_analyzer = fallback_analyzer
        self.movie = movie
        self.processing = processing
        self.run_id = run_id
        self.output_directory = Path(output_directory) if output_directory is not None else None
        self.decoder = decoder
        self.budget = budget
        self.frame_loader = frame_loader
        self.retain_attempts = retain_attempts

    def process(
        self,
        plan: SelectionWindowPlan,
        planned_window: PlannedSelectionWindow,
        *,
        window_index: int | None = None,
        first_attempt: int | None = None,
        record_attempt: Callable[[dict], None] | None = None,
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
        analysis_timestamps = tuple(schedule.timestamp_at(index) for index in analysis_indices)
        if not analysis_timestamps:
            raise ValueError("A window with primary targets must contain analysis timestamps.")

        window_schedule = SamplingSchedule(
            time_range=planned_window.analysis_range,
            targets=analysis_timestamps,
            strategy="pass1_v3_window",
        )
        decoded = tuple(self.frame_loader(self.media_path, window_schedule, self.decoder))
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
            if frame.timestamp >= planned_window.analysis_range.end:
                raise ValueError(
                    "Window decoder returned an actual timestamp outside its requested range."
                )
            if previous_timestamp is not None and frame.timestamp < previous_timestamp:
                raise ValueError("Window decoder timestamps must be non-decreasing.")
            previous_timestamp = frame.timestamp
            validated_frames.append(replace(frame, index=global_index))
        frames = tuple(validated_frames)
        if len(frames) > self.budget.initial_assessment_capacity:
            raise ValueError(
                "Planned window exceeds the initial image budget: "
                f"{len(frames)} > {self.budget.initial_assessment_capacity}."
            )

        analysis_window = AnalysisWindow(
            index=artifact_index,
            time_range=planned_window.analysis_range,
            frames=frames,
        )
        if not any(frame.timestamp < planned_window.primary_range.end for frame in frames):
            raise ValueError(
                "The planned primary region had scheduled targets, but none of the "
                "decoded source frames fall inside its ownership boundary."
            )

        if record_attempt is None:
            if self.output_directory is None or first_attempt is not None:
                raise ValueError("A legacy Pass 1 window needs a run directory")
            attempts_directory = self.output_directory / "attempts"
            existing_attempts = attempts_directory.glob(f"window-{artifact_index:06d}-attempt-*.json")
            attempt_number = max(
                (int(path.stem.rsplit("-attempt-", 1)[1]) for path in existing_attempts
                 if path.stem.rsplit("-attempt-", 1)[-1].isdigit()), default=0,
            ) + 1

            def record_attempt(record):
                _write_attempt_record(self.output_directory, record)
        else:
            if type(first_attempt) is not int or first_attempt < 1:
                raise ValueError("A database Pass 1 window needs a positive initial attempt number")
            attempt_number = first_attempt

        def save_attempt(status, error=None):
            record_attempt(_attempt_record(
                run_id=self.run_id, processing=attempt_processing,
                window=analysis_window, analyzer_result=analyzer_result,
                attempt_number=attempt_number, validation_status=status, validation_error=error,
            ))

        # A strict contract failure gets one fresh request to the primary model,
        # then one fresh request to the explicitly configured fallback model.
        # Exceptions raised by analyze() are operational failures and propagate.
        analyzers = [self.analyzer, self.analyzer]
        if self.fallback_analyzer is not None:
            analyzers.append(self.fallback_analyzer)
        evidence = None
        analyzer_result = None
        last_validation_error = None
        successful_processing = self.processing
        for attempt_analyzer in analyzers:
            analyzer_result = attempt_analyzer.analyze(
                analysis_window,
                primary_region_end=planned_window.analysis_range.end,
            )
            attempt_processing = replace(
                self.processing,
                model_id=getattr(attempt_analyzer, "model", self.processing.model_id),
            )
            save_attempt("received")
            if len(analyzer_result.manifest.frames) > self.budget.initial_assessment_capacity:
                raise ValueError(
                    "Analyzer request exceeds the initial image budget: "
                    f"{len(analyzer_result.manifest.frames)} > "
                    f"{self.budget.initial_assessment_capacity}."
                )
            try:
                evidence = parse_pass1_v3_analyzer_result(analyzer_result)
            except AssessmentContractError as exc:
                last_validation_error = exc
                save_attempt("failed", {
                    "type": type(exc).__name__,
                    "message": str(exc),
                    "error_class": str(getattr(exc, "error_class", "")),
                })
                attempt_number += 1
                continue
            save_attempt("passed")
            successful_processing = attempt_processing
            break

        if evidence is None or analyzer_result is None:
            return Pass1V3WindowProcessResult(
                window_index=artifact_index,
                status="needs_attention",
                analysis_window=analysis_window,
                artifact=None,
                artifact_path=None,
                reason=(
                    f"All {len(analyzers)} analysis attempts failed contract validation. "
                    f"Last error: {last_validation_error}"
                ),
            )
        artifact = build_pass1_v3_window_artifact(
            analyzer_result,
            evidence,
            run_id=self.run_id,
            movie=self.movie,
            window=analysis_window,
            processing=successful_processing,
            attempt_number=attempt_number,
        )
        if self.output_directory is None:
            return Pass1V3WindowProcessResult(
                artifact_index, "completed", analysis_window, artifact, None,
            )

        # Persist only flagged target frames from the RGB arrays already decoded
        # and submitted to the model. Do this before publishing the canonical
        # artifact; the orchestrator marks the window complete only afterward.
        decoded_by_frame_id = {
            entry.frame_id: entry.frame
            for entry in analyzer_result.manifest.entries
            if entry.frame_id is not None
        }
        persist_pass1_v3_window_evidence(
            self.output_directory,
            artifact,
            decoded_by_frame_id,
        )
        artifact_path = write_pass1_v3_window_artifact(
            self.output_directory,
            artifact,
        )
        # A first-attempt success needs no separate forensic record: its model
        # identity, attempt number, raw response, and input provenance are all
        # retained in the canonical artifact. Remove the temporary attempt file
        # only after the immutable artifact has been published successfully.
        if attempt_number == 1 and not self.retain_attempts:
            first_attempt_record = (
                self.output_directory / "attempts" / f"window-{artifact_index:06d}-attempt-01.json"
            )
            first_attempt_record.unlink(missing_ok=True)
        return Pass1V3WindowProcessResult(
            window_index=artifact_index,
            status="completed",
            analysis_window=analysis_window,
            artifact=artifact,
            artifact_path=artifact_path,
        )
