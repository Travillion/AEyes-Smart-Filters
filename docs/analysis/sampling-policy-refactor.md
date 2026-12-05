# Sampling Policy Refactor

## Goal

Separate **which timestamps are requested** from **how the decoder finds, transfers, and normalizes those frames**. Uniform FPS sampling remains the candidate-generation policy (currently 2, 4, 6, and 12 fps). Pass 1 now applies selective per-window image transfer after the exact existing window-selection rule has been evaluated against actual candidate metadata.

The first implementation slice introduces a decoder-independent `SamplingPolicy` contract in `src/aeyes/video/sampling.py`:

- `UniformFpsPolicy` creates the same range-anchored rational timestamp grid used by the existing sampler.
- `ExplicitTimestampPolicy` represents an irregular, caller-supplied timestamp schedule.
- `SamplingSchedule` is an immutable, validated sequence of exact rational timestamps, with Decimal views for the existing `SampledFrame` contract.
- Both decoders consume `SamplingSchedule`; the uniform compatibility API constructs its schedule through `UniformFpsPolicy`, preserving the existing requested timestamp grid.

The software and D3D11VA decoders now consume the same `SamplingSchedule` contract. The existing `iter_sampled_frames(..., sample_rate=...)` API remains as a compatibility wrapper that constructs `UniformFpsPolicy`; its supported rates and compact D3D11VA filter expression are unchanged. `iter_scheduled_frames()` exposes the schedule-driven path for either decoder. D3D11VA uses a compact arithmetic expression for range-anchored uniform schedules and a bounded `selected_n` lookup expression for irregular schedules. Irregular D3D11VA schedules are capped at 128 timestamps per filter invocation. Production Pass 1 uses bounded chronological batches of at most 32 unique initial images, so whole-movie analysis does not create an unbounded expression or temporary normalized output.

## Keep two policy decisions distinct

There are two separate decisions in the current pipeline:

1. **Sampling policy:** generates candidate timestamps from the movie range. Examples: uniform 2/4/6/12 fps or an explicit irregular timestamp list.
2. **Window evidence-selection policy:** chooses which candidate frames are submitted to the model for a particular window. Today this is `_select_initial_frames()`, which selects up to the initial image budget from the actual timestamped frames assigned to that window.

These must not be conflated. Changing the sampling cadence changes the candidate pool; changing the window selection policy changes which evidence reaches the model. The selective-transfer path reduces image normalization and transfer work while preserving the exact initial model-input frames produced by the current two-stage behavior.

## Important equivalence constraint

`_select_initial_frames()` does not select timestamps from a nominal 15-second/6-fps formula. It sorts the actual `SampledFrame` objects assigned to each `AnalysisWindow`, then chooses evenly spaced **indices** from that actual tuple, preserving its endpoints. The tuple's length and membership are determined by actual decoded presentation timestamps and the half-open window boundaries.

Therefore, simply generating 12 evenly spaced target timestamps per window is not yet proven equivalent. A target timestamp is mapped to the first decoded presentation frame at or after it; that actual timestamp can differ from the target and, near a window boundary, can affect which window contains the frame. Window length, overlap, analysis-range start, final-window length, source frame rate, and variable-frame-rate behavior can also affect candidate membership.

Overlapping windows add another constraint: a candidate frame can belong to multiple windows. If per-window selections are unioned for one decoder pass, the union must be transferred only once, while each window must still receive exactly the frames its current selection policy would have chosen. Passing the union into the current `iter_analysis_windows()` and then running `_select_initial_frames()` again would change the selection and is not an acceptable shortcut.

## Intended architecture

```text
Sampling policy
    -> ordered requested candidate timestamps
    -> metadata-only decoder pass maps requests to actual source frames
    -> actual window membership / existing evidence selection policy
    -> bounded union of required source frames (deduplicated within each batch)
    -> scheduled image decode, download, and normalization
    -> route selected frames to their original windows
    -> existing iterative analysis and artifact persistence
```

The decoder/transfer layer should not need to know whether a schedule came from uniform FPS, an explicit timestamp list, or a future policy. The window-selection layer should not need to know whether selected frames came from software or D3D11VA decoding.

## Implementation sequence

### Slice 1 — Policy contract and uniform compatibility (implemented)

- Add `SamplingSchedule`, `SamplingPolicy`, `UniformFpsPolicy`, and `ExplicitTimestampPolicy`.
- Route software uniform sampling through `UniformFpsPolicy` without changing requested timestamps.
- Keep the public `sample_rate` configuration and all supported rates intact.
- Add pure unit tests for exact rational targets, range anchoring, irregular schedules, ordering, uniqueness, and range validation.
- Do not change movie-window selection or model input behavior.

### Slice 2 — Schedule-driven decoder support (implemented; hardware selection validation passed)

- Generalize both software and D3D11VA samplers to consume `SamplingSchedule`.
- Retain `iter_sampled_frames(..., sample_rate=...)` as the uniform-FPS compatibility API.
- Keep the proven compact D3D11VA expression for uniform schedules; use an ordered `selected_n` lookup for irregular schedules.
- Bound irregular D3D11VA filter expressions to 128 timestamps. A chunked strategy for larger irregular schedules remains future work.
- Preserve source PTS/time base and requested-to-actual timestamp mapping.
- Unit-test explicit schedule routing in software and the generated D3D11VA expression.
- Local D3D11VA schedule-selection validation passed for uniform 6 fps and irregular explicit schedules on Ant-Man SDR and Jaws 4K HDR using the configured Intel adapter. Source PTS/time-base selection matched the software path; RGB hash differences remain a separate normalization-path question.

### Slice 3 — Exact window-selection planning (implemented)

- Centralize the existing endpoint-preserving index formula in `select_evenly_spaced_indices()`; the live iterative pipeline and planner use the same helper.
- Add `SampledFrameMetadata` as the image-free timing/geometry record; `SampledFrame` extends it with normalized RGB pixels.
- Add decoder-independent `iter_scheduled_frame_metadata()`: software uses the existing sequential PyAV selection routine without normalization; D3D11VA uses `select,showinfo=checksum=0,null` without `hwdownload`.
- Generalize `AnalysisWindow` and `iter_analysis_windows()` to group either full sampled frames or metadata-only frames using their shared timestamp contract.
- Add `plan_initial_frame_transfer()` to apply the same per-window selection, deduplicate source PTS/time-base identities, and return an ordered schedule plus explicit per-window routing keys.
- The planner rejects ambiguous distinct frames with identical timestamps rather than silently losing evidence.
- Metadata parity and the D3D11VA metadata-only path were validated locally on Ant-Man SDR and Jaws 4K HDR. VC-1 metadata-only selection was also validated on Deja Vu.

### Slice 4 — Selective transfer and bounded Pass 1 integration (implemented; production validation pending)

- Add a router that verifies every planned source-frame identity, timestamp, and dimension before routing images to their original windows. It restores the original candidate requested timestamp after the image pass, preserving requested-to-actual timestamp provenance. Shared images are reused by overlapping windows within a batch.
- Integrate metadata discovery and selective image transfer into `analyze_movie_pass1()`. The existing candidate rate, window membership, 12-image selector, iterative follow-up behavior, model inputs, and artifact formats remain unchanged.
- Bound image batches to 32 unique selected frames. The metadata-only window plan is retained for the analysis range; image batches are loaded and analyzed chronologically, with the iterative pipeline's one-window lookahead preserved across batch boundaries.
- Release the artifact recorder's captured RGB-frame references after each window's artifact, cutsheet, and completion callback succeed.
- Local end-to-end diagnostics reported exact per-window source PTS/time-base parity and 37.84% to 58.78% faster execution on the tested Intel D3D11VA clips. These benchmark runs did not yet exercise the production 32-image batching strategy over a complete feature-length movie.
- Cross-batch overlap may cause a small number of shared source frames to be transferred again at a batch boundary. This is an intentional bounded-memory tradeoff.
- Production runs configured for the software decoder retain the established one-pass all-candidate path. The software metadata/planning/routing APIs remain available, but are not enabled in production until their end-to-end performance tradeoff is validated.
- The software and D3D11VA normalization paths can differ in RGB values; this change guarantees source-frame identity parity, not cross-decoder RGB hash parity.

## Non-goals for this refactor

- No content-aware, sharpness, gamma, diversity, or scene-transition selection.
- No changes to the 12-image initial model budget or iterative follow-up behavior.
- No reduction of the existing uniform sample rates.
- No changes to overlap ownership/deferral semantics.
- No changes to SDR/HDR normalization.

## Acceptance criteria

- Existing uniform FPS requests (2, 4, 6, and 12) remain exactly range-anchored and drift-free.
- Uniform policy output maps to the same requested and actual frame timestamps as the current implementation.
- Selective transfer, when implemented, supplies the exact same initial model frames to every window as the current `_select_initial_frames()` behavior.
- Shared overlap frames are decoded and transferred once within a batch, but remain available to each window in that batch that currently contains them. A batch-boundary duplicate is permitted and documented.
- The software decoder remains supported and behaviorally equivalent.
- No policy becomes the default merely because its implementation exists; performance and evidence-equivalence gates must both pass.
