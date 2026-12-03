# Movie-wide Pass 1 orchestration

The movie orchestrator connects the existing sampler, overlapping-window
iterator, iterative analyzer, and immutable window-artifact writer into one
local movie analysis.

## Run

From the repository root with the project virtual environment active and Ollama
running locally:

```powershell
python tools/run_movie_pass1.py `
    --media "E:\Movies\Example\Example.mkv" `
    --model gemma4:12b `
    --sample-rate 6 `
    --decoder d3d11va
```

The default configuration uses 15-second windows with 3 seconds of overlap.
The default output is a new run directory beside the movie:

```text
<Movie directory>/aeyes-pass1/<run-id>/
```

Each completed window is persisted immediately as an immutable JSON artifact.
A final `run-summary.json` is written when the entire run completes. The
summary is not written for an interrupted run; completed window artifacts
remain available.

Use `--output` to choose another artifact directory, `--run-id` to supply a
stable run identifier, `--decoder software` to use the software sampler, or
`--help` to see all options.

## Python API

```python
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
        "sample_rate": 6,
        "decoder": "d3d11va",
        "window_seconds": "15",
        "overlap_seconds": "3",
    },
    preprocessing_version="ffmpeg-normalization-v1",
    algorithm_version="pass1-movie-orchestrator-v1",
)
config = MovieAnalysisConfig(
    output_directory=Path("analysis/pass1/run-001"),
    run_id="run-001",
    processing=processing,
)
media = Path(r"E:\Movies\Example\Example.mkv")
result = analyze_movie_pass1(
    media,
    LocalOllamaIterativeAnalyzer(model="gemma4:12b"),
    PyAVAdditionalFrameProvider(media),
    config,
)
```

## Execution and memory behavior

- The movie is probed before analysis to establish its duration and video stream.
- The sampler is consumed lazily; it does not decode the entire movie into a
  single in-memory collection.
- The window iterator retains only the current window and frames needed for
  the configured overlap.
- Each window is analyzed through the existing iterative pipeline. The
  additional-frame provider continues to use the software decoder.
- A window artifact is written before the completion callback reports progress.
- The source movie remains local. Only selected, normalized frame images are
  sent to the configured Ollama endpoint; use a local Ollama instance for
  private local processing.

## Current boundaries

This milestone provides movie-wide execution and per-window persistence. It
does not yet provide:

- automatic resume/recovery or a durable movie-level run manifest;
- candidate-region consolidation across windows;
- Pass 2 temporal refinement;
- a guarantee that rerunning an interrupted run can reuse every prior window
  artifact automatically.

Use a fresh run ID/output directory for a new attempt until recovery semantics
are implemented. The immutable writer deliberately refuses to silently replace
an existing artifact with different content.
