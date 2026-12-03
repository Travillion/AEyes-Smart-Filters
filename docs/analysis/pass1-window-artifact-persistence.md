# Pass 1 window artifact persistence

The opt-in integration lives in `aeyes.analysis.artifact_pipeline`. It wraps the
existing iterative analyzer and persists one immutable JSON artifact after each
window has completed.

## Usage

Call `analyze_windows_iteratively_with_artifacts` instead of
`analyze_windows_iteratively` when durable artifacts are wanted:

```python
from pathlib import Path

from aeyes.analysis.artifact_pipeline import (
    ArtifactRunConfig,
    analyze_windows_iteratively_with_artifacts,
)
from aeyes.analysis.artifacts import MovieIdentity, ProcessingMetadata

config = ArtifactRunConfig(
    output_directory=Path("analysis/pass1/windows"),
    run_id="movie-run-2026-12-02",
    movie=MovieIdentity(
        source_path=str(movie_path),
        file_size_bytes=movie_path.stat().st_size,
        modified_time_ns=movie_path.stat().st_mtime_ns,
        duration_seconds=movie_duration,
    ),
    processing=ProcessingMetadata(
        stage="pass1",
        created_at=created_at,
        model_id="gemma4:12b",
        prompt_version="iterative-v1",
        response_schema_version="2",
        sampling={"window_seconds": 15, "sample_rate": 2},
        preprocessing_version="hdr-sdr-v1",
        algorithm_version="pass1-v1",
    ),
)

result = analyze_windows_iteratively_with_artifacts(
    windows, analyzer, frame_provider, config
)
```

The caller supplies provenance values that are specific to its run. The
integration does not guess the movie identity, prompt/preprocessing versions,
or sampling configuration.

## What is recorded

- One `ModelInteraction` for every analyzer invocation, including every
  follow-up round.
- The exact ordered frame list submitted in each round, including requested
  and actual timestamps, PTS/time base, dimensions, and the round's ownership
  and image-budget context.
- The raw model response and its parsed JSON object.
- Every valid frame assessment returned in each round, with the actual frame
  timestamp, PTS/time base, status, reason, category when supplied, and source
  frame index.
- Movie identity, window bounds, run ID, and caller-supplied processing
  provenance.

Images are not copied into these artifacts. Image references remain optional,
so the records can be consumed after image caches are deleted.

## Compatibility and boundaries

The original `analyze_windows_iteratively` call pattern and behavior remain
unchanged. An optional completion callback was added; callers that do not pass
it see no persistence behavior. The artifact-aware function delegates response
validation, follow-up sampling, ownership, and final decisions to the existing
pipeline, then writes each window immediately after that window completes. If a
later window fails, artifacts for earlier completed windows remain available;
the incomplete window is not represented as a completed artifact.

Writes use the existing immutable, idempotent artifact writer. Re-running with
identical content returns the existing file; different content for the same
window filename raises `FileExistsError` rather than silently changing history.

This is per-window persistence only. Movie-wide orchestration, resume/recovery,
candidate consolidation, and Pass 2 are separate subsequent milestones.
