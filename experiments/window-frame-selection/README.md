# Window Duration and Frame Selection Experiment

**Branch:** `experiment/window-frame-selection-benchmark`  
**Purpose:** Compare analysis-window duration and frame-selection strategy without changing the production defaults.

## Questions

1. Does reducing a model request from 15 seconds to 12 or 9 seconds improve detection of brief events?
2. Does choosing sharper candidate frames improve detection, or does it suppress useful difficult imagery?
3. Does a simple visual-diversity heuristic provide better evidence than even spacing?
4. What is the inference-time cost of each configuration?

## Controlled variables

All nine configurations use:

- The same local Ollama model: `gemma4:12b` (an explicit experiment override; the production default remains `qwen3-vl:8b-instruct`).
- The same AEyes system and user prompts.
- A sampler rate of 6 fps.
- A maximum of 12 submitted images per request.
- A maximum image side of 1280 pixels.
- JPEG quality 90.
- Temperature 0.
- An explicit Ollama context window of 8,192 tokens (`num_ctx=8192`), sent with every benchmark request rather than relying on the server's startup default.
- The same curated scenes and the same event-centered window anchor for each scene.

The script samples the longest, 15-second context once per scene. The 12- and 9-second candidate sets are subsets of that same sampled sequence. Their starts align with the 6-fps sampling grid, so all three durations are compared using the same underlying decoded frames.

## Configurations

| ID | Window | Selector |
|---|---:|---|
| A1 | 15 sec | Evenly spaced |
| A2 | 15 sec | Sharpness-aware |
| A3 | 15 sec | Diversity-aware |
| B1 | 12 sec | Evenly spaced |
| B2 | 12 sec | Sharpness-aware |
| B3 | 12 sec | Diversity-aware |
| C1 | 9 sec | Evenly spaced |
| C2 | 9 sec | Sharpness-aware |
| C3 | 9 sec | Diversity-aware |

### Selection strategies

**Evenly spaced — baseline**

Uses the existing analyzer behavior: distribute up to 12 images evenly over the available candidates and preserve the first and last samples.

**Sharpness-aware**

Divides the candidate sequence into 12 temporal bins and selects the frame with the highest variance-of-Laplacian score in each bin. Sharpness is a ranking signal only: no candidate is rejected for being blurry, dark, or low contrast. If every candidate in a bin is blurry, one is still selected.

This strategy is deliberately a test of the hypothesis that sharper views help recognition. It is not a proposed production rule.

**Diversity-aware**

Divides the candidate sequence into 12 temporal bins. It takes the middle candidate from the first bin, then chooses one candidate from each later bin that maximizes its minimum low-resolution RGB difference from frames already selected.

This is an inexpensive visual-change heuristic, not semantic scene understanding. It may favor cuts, lighting changes, or noise. The benchmark will show whether that heuristic is useful enough to investigate further.

## Window overlap and projected full-scan cost

The controlled scene tests use one event-centered window at a time; they do not test the sliding-window scheduler. For a later full-movie cost estimate, preserve a 20% overlap ratio so the duration comparison does not silently change overlap policy:

| Window | Overlap | Stride | Requests per movie minute | Images per movie minute |
|---|---:|---:|---:|---:|
| 15 sec | 3.0 sec | 12.0 sec | 5.00 | 60 |
| 12 sec | 2.4 sec | 9.6 sec | 6.25 | 75 |
| 9 sec | 1.8 sec | 7.2 sec | 8.33 | 100 |

The 9-second configuration therefore has approximately 67% more requests and submitted images per movie minute than the 15-second configuration, assuming every request uses all 12 images. Actual throughput must be measured.

## Curated scenes

The case manifest is `experiments/window-frame-selection/cases.json`.

| Case | Expected role | What it tests |
|---|---|---|
| Deja Vu shower | Positive | Female breast exposure through a partition; motion blur |
| Robin Hood | Positive | Bare buttock in dim, out-of-focus foreground |
| Edge of Tomorrow | Positive | Buttocks visible on a person in a mechanical suit |
| Jaws beach | Positive | Topless silhouette under difficult lighting |
| Jaws underwater | Challenging | Very low detail in underwater shadows; prior miss was not judged a clear failure |
| Adrift below threshold | Hard negative | Side-boob/partial upper buttocks below the agreed inclusion threshold |
| Adrift unusual angle | Positive | Buttocks visible from an unusual angle |

Each duration is centered on the same reference-event midpoint for its case. This keeps the target event in the same relative position while changing the amount of context supplied.

## Run instructions

From the repository root in the activated project virtual environment:

```powershell
python scripts/benchmark_frame_selection.py
```

The default model is `gemma4:12b`, matching the model used for the recent controlled scene tests. The runner explicitly requests an 8,192-token context window for every inference request, so a restart that resets Ollama's server default will not silently reduce the benchmark context. Confirm that Ollama is running locally and that the model is installed before starting. You can override the context size with `--num-ctx` if needed.

The full run performs 7 cases × 3 durations × 3 selectors = **63 model requests**. It is sequential and may take a while. A smaller pilot can be run first:

```powershell
python scripts/benchmark_frame_selection.py --case-id deja-vu-shower --case-id jaws-beach-silhouette
```

To run with another locally installed model, specify it explicitly:

```powershell
python scripts/benchmark_frame_selection.py --model qwen3-vl:8b-instruct
```

Results are written incrementally to:

- `artifacts/window-frame-selection-benchmark/results.jsonl` — complete per-request results, including selected timestamps, findings, errors, and elapsed time.
- `artifacts/window-frame-selection-benchmark/summary.csv` — spreadsheet-friendly summary.

The runner resumes by skipping case/duration/selector combinations already present in the JSONL file. Use `--fresh` to discard prior results and start over. Use `--decoder software` only if the D3D11VA path is unavailable; do not mix decoder modes within one comparison.

## How to evaluate

Do not treat the manifest's expected labels as an automatic binary score. Review every result against the agreed AEyes taxonomy and the source scene.

Record:

- Whether each qualifying positive was detected.
- Whether the hard negative was correctly left unflagged.
- Whether the difficult Jaws underwater case produced a defensible result.
- Whether the finding category and subcategory were correct.
- Whether evidence timestamps point to frames that actually support the finding.
- Whether the model returned malformed output or an inference error.
- Request latency and the resulting projected requests/images per movie minute.

The primary outcome is **recall on qualifying positives without an unacceptable increase in false positives**. Sharpness and diversity are secondary hypotheses, not success criteria by themselves.

## Important interpretation limits

- This experiment isolates window duration and image selection on curated event-centered scenes. It does not yet measure end-to-end coarse-scan recall, window-boundary misses, cross-window duplicates, or adaptive Stage 2 behavior.
- The model sees only the 12 selected images. It does not see the unselected candidate frames.
- The sharpness score is a crude focus/edge-detail proxy. Motion blur, intentional soft focus, darkness, and low contrast can all be meaningful visual conditions.
- The diversity score is a simple pixel-distance heuristic. It is not an object detector, motion detector, or semantic embedding.
- Gemma results should not be generalized to the production-default Qwen model without a follow-up confirmation run.
- No production window duration, sampler rate, prompt, or default selection behavior is changed by this experiment.
