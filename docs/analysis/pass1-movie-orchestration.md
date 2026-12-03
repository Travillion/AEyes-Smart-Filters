# Pass 1 movie orchestration

The movie orchestrator connects the existing sampler, overlapping-window
iterator, iterative analyzer, and immutable window-artifact writer into one
local movie analysis. It can process either the complete movie or a selected
time range without creating a separate clip.

## Run

From the repository root with the project virtual environment active and Ollama
running locally:

```powershell
python tools/run_movie_pass1.py `
    --media "E:\Movies\Example\Example.mkv" `
    --start 39:40 --end 40:10 `
    --model gemma4:12b `
    --sample-rate 0.8 `
    --decoder d3d11va
```

The start is inclusive and the end is exclusive. Both are positions on the
original movie timeline. They accept seconds, MM:SS, or HH:MM:SS timestamps;
for example, `--start 2380 --end 2410` selects the same 30-second range as
`--start 39:40 --end 40:10`. Omitting both processes the complete movie;
omitting only `--end` processes from `--start` through the movie's end.

The default initial sampling rate is 0.8 fps (four-fifths of a frame per second), nominally 12 samples per 15-second window. Because sampling is one continuous stream anchored to the selected range while windows advance by 12 seconds, a full window can contain 11 or 12 samples depending on its alignment with the sampling grid. The sampler also supports 2, 4, 6, and 12 fps for controlled comparisons. The default configuration uses 15-second windows with 3 seconds of overlap.
The default output is a new run directory beside the movie:

```text
<Movie directory>/aeyes-pass1/<run-id>/
```

Before analysis begins, the run writes a durable `run-manifest.json` containing
the source movie identity, selected range, processing metadata, configuration,
and the complete expected window plan. Each completed window is persisted as an
immutable JSON artifact; when cutsheets are enabled, the window cutsheet must
also finish writing before the manifest marks the window completed and records
its relative artifact path. The manifest is updated throughout the run and
ends with a `completed`, `failed`, or `interrupted` status. A final `run-summary.json` is written when the selected
range completes. The summary is written atomically before the manifest is marked
`completed`; if summary persistence fails, the manifest is marked `failed`.
The manifest is the authoritative run-status record. This ordering also means an
interruption during finalization leaves the manifest non-completed rather than
claiming success before the summary is durable. The summary includes both the
full movie duration and the selected analysis range, plus the manifest path.
Completed window artifacts and manifest progress remain available if a later
window fails.

Use `--output` to choose another artifact directory, `--run-id` to supply a
stable run identifier, `--decoder software` to use the software sampler, or
`--help` to see all options.

## Python API

```python
from decimal import Decimal
from pathlib import Path

from aeyes.analysis.artifacts import ProcessingMetadata
from aeyes.analysis.frame_provider import PyAVAdditionalFrameProvider
from aeyes.analysis.movie_orchestrator import (
    MovieAnalysisConfig,
    analyze_movie_pass1,
)
from aeyes.analysis.ollama_iterative import LocalOllamaIterativeAnalyzer

processing = ProcessingMetadata(
    stage="pass1",
    created_at="2026-12-03T12:00:00Z",
    model_id="gemma4:12b",
    prompt_version="iterative-v2",
    response_schema_version="iterative-response-v2",
    sampling={
        "sample_rate": 0.8,
        "decoder": "d3d11va",
        "window_seconds": "15",
        "overlap_seconds": "3",
        "start_seconds": "2380",
        "end_seconds": "2410",
    },
    preprocessing_version="ffmpeg-normalization-v1",
    algorithm_version="pass1-movie-orchestrator-v1",
)
config = MovieAnalysisConfig(
    output_directory=Path("analysis/pass1/run-001"),
    run_id="run-001",
    processing=processing,
    start_seconds=Decimal("2380"),
    end_seconds=Decimal("2410"),
)
media = Path(r"E:\Movies\Example\Example.mkv")
result = analyze_movie_pass1(
    media,
    LocalOllamaIterativeAnalyzer(model="gemma4:12b"),
    PyAVAdditionalFrameProvider(media),
    config,
)
```

## Execution and timestamp behavior

- The full movie is probed to validate the selected range and preserve its
  identity and duration in every artifact.
- The sampler decodes only the selected range, not the entire movie.
- The default 0.8 fps sampling grid yields approximately the 12 initial frames needed per 15-second window (11 or 12 for full windows, depending on grid alignment). This reduces the number of selected frames retained and normalized compared with 6 fps. It does not reduce the number of compressed source frames the decoder must process to reach those timestamps. In the D3D11VA path, `hwdownload` currently precedes `select`, so every decoded frame is transferred to system memory before the sampling filter drops unselected frames. End-to-end speedup must therefore be measured rather than inferred from the 7.5x reduction in selected-frame rate. Window selection uses every available sampled frame up to the 12-image initial budget; follow-up requests continue to extract their requested timestamps independently.
- Sampling, window boundaries, follow-up evidence requests, and persisted
  observations retain timestamps relative to the original movie timeline;
  timestamps are never rebased to zero.
- The window iterator retains only the current window and frames needed for
  the configured overlap.
- Each window is analyzed through the existing iterative pipeline. The
  additional-frame provider continues to use the software decoder.
- A window artifact is written before the completion callback reports progress.
- The source movie remains local. Only selected, normalized frame images are
  sent to the configured Ollama endpoint; use a local Ollama instance for
  private local processing.

## Overlap ownership

The iterative pipeline uses one-window lookahead. For a non-final window,
`primary_region_end` is the next window's start; frames at or after that
boundary belong to the successor. The model instructions require those frames
to be returned as deferred observations, and the response parser validates that
explicitly deferred evidence is in the handoff region (and that the final window
does not defer).

One limitation remains worth validating against real movies: the parser does not
independently prove that every suspicious frame assessment in the handoff region
was included in the response's deferred observations. That completeness still
relies on the model following the ownership instruction. This milestone does not
change that behavior; record any real-world ownership conflicts for a separate
review rather than silently reconciling them.

## Current boundaries

This milestone provides full-movie or selected-range execution and per-window
persistence. It does not yet provide:

- automatic resume/recovery from the movie-level manifest;
- candidate-region consolidation across windows;
- Pass 2 temporal refinement;
- named tuning profiles for different detection categories.

Use a fresh run ID/output directory for a new attempt until recovery semantics
are implemented. The immutable writer deliberately refuses to silently replace
an existing artifact with different content.
