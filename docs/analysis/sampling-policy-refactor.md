# Sampling Policy Refactor

## Goal

Separate **which timestamps are requested** from **how the decoder finds, transfers, and normalizes those frames**. Uniform FPS sampling must remain available (currently 2, 4, 6, and 12 fps). A selective-per-window strategy may be added as an alternative, but it must not replace the uniform strategy or become the default without explicit validation.

The first implementation slice introduces a decoder-independent `SamplingPolicy` contract in `src/aeyes/video/sampling.py`:

- `UniformFpsPolicy` creates the same range-anchored rational timestamp grid used by the existing sampler.
- `ExplicitTimestampPolicy` represents an irregular, caller-supplied timestamp schedule.
- `SamplingSchedule` is an immutable, validated sequence of exact rational timestamps, with Decimal views for the existing `SampledFrame` contract.
- Both decoders consume `SamplingSchedule`; the uniform compatibility API constructs its schedule through `UniformFpsPolicy`, preserving the existing requested timestamp grid.

The software and D3D11VA decoders now consume the same `SamplingSchedule` contract. The existing `iter_sampled_frames(..., sample_rate=...)` API remains as a compatibility wrapper that constructs `UniformFpsPolicy`; its supported rates and compact D3D11VA filter expression are unchanged. `iter_scheduled_frames()` exposes the schedule-driven path for either decoder. D3D11VA uses a compact arithmetic expression for range-anchored uniform schedules and a bounded `selected_n` lookup expression for irregular schedules. Irregular D3D11VA schedules are currently capped at 128 timestamps per filter invocation so a full-movie schedule cannot create an unbounded expression. Large irregular schedules still need a chunked execution strategy; this slice does not claim selective per-window GPU transfer is implemented.

## Keep two policy decisions distinct

There are two separate decisions in the current pipeline:

1. **Sampling policy:** generates candidate timestamps from the movie range. Examples: uniform 2/4/6/12 fps or an explicit irregular timestamp list.
2. **Window evidence-selection policy:** chooses which candidate frames are submitted to the model for a particular window. Today this is `_select_initial_frames()`, which selects up to the initial image budget from the actual timestamped frames assigned to that window.

These must not be conflated. Changing the sampling cadence changes the candidate pool; changing the window selection policy changes which evidence reaches the model. The selective-transfer experiment is intended to reduce transfer work while preserving the exact model-input frames produced by the current two-stage behavior.

## Important equivalence constraint

`_select_initial_frames()` does not select timestamps from a nominal 15-second/6-fps formula. It sorts the actual `SampledFrame` objects assigned to each `AnalysisWindow`, then chooses evenly spaced **indices** from that actual tuple, preserving its endpoints. The tuple's length and membership are determined by actual decoded presentation timestamps and the half-open window boundaries.

Therefore, simply generating 12 evenly spaced target timestamps per window is not yet proven equivalent. A target timestamp is mapped to the first decoded presentation frame at or after it; that actual timestamp can differ from the target and, near a window boundary, can affect which window contains the frame. Window length, overlap, analysis-range start, final-window length, source frame rate, and variable-frame-rate behavior can also affect candidate membership.

Overlapping windows add another constraint: a candidate frame can belong to multiple windows. If per-window selections are unioned for one decoder pass, the union must be transferred only once, while each window must still receive exactly the frames its current selection policy would have chosen. Passing the union into the current `iter_analysis_windows()` and then running `_select_initial_frames()` again would change the selection and is not an acceptable shortcut.

## Intended architecture

```text
Sampling policy
    -> ordered requested candidate timestamps
    -> decoder maps requests to actual source presentation frames
    -> window membership / evidence selection policy
    -> union of required source frames (deduplicated across overlap)
    -> decode once, select on hardware surfaces, download only required frames
    -> normalize selected frames
    -> route each selected frame to its owning window(s)
    -> existing iterative analysis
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

### Slice 3 — Exact window-selection planning (metadata prepass implemented; validation pending)

- Centralize the existing endpoint-preserving index formula in `select_evenly_spaced_indices()`; the live iterative pipeline and planner use the same helper.
- Add `SampledFrameMetadata` as the image-free timing/geometry record; `SampledFrame` extends it with normalized RGB pixels.
- Add `iter_scheduled_frame_metadata()` for a software-decoder prepass. It uses the same sequential PyAV source-frame selection routine as the software image sampler but does not normalize pixels, allocate RGB arrays, or call the normalization helper.
- Generalize `AnalysisWindow` and `iter_analysis_windows()` to group either full sampled frames or metadata-only frames using their shared timestamp contract.
- Add a pure `plan_initial_frame_transfer()` planner that consumes metadata-only window membership, selects the same per-window frames, deduplicates shared source PTS/time-base identities, and returns one ordered `SamplingSchedule` plus per-window routing keys.
- The planner rejects ambiguous distinct frames with identical timestamps rather than silently losing evidence.
- This is a correctness/planning foundation, **not yet a demonstrated performance optimization**. The current metadata prepass uses software decoding, so when the production image pass uses D3D11VA it introduces a separate CPU decode pass before the hardware decode/transfer pass. It avoids candidate RGB normalization and transfer during prepass, but does not avoid codec decoding and may erase some or all of the transfer savings.
- Next, validate metadata parity against the full software sampler, then investigate a D3D11VA metadata-only prepass or another way to obtain exact candidate PTS/window membership without an extra full software decode.
- Account for overlapping windows, variable final windows, nonzero analysis-range starts, non-default window/overlap values, and actual presentation timestamps. Do not approximate the current selection and label it equivalent.
- Produce one deduplicated ordered transfer schedule plus an explicit per-window routing map before changing the D3D11VA execution path.

### Slice 4 — Selective-transfer experiment

- Run the current and selective paths against the same SDR/HDR clips.
- Require identical per-window selected source PTS. Before comparing model-input pixels, route both paths through the same normalization implementation or separately characterize and approve the measured pixel differences; byte-identical RGB hashes are not currently a valid cross-decoder gate because the existing software and D3D11VA normalizers differ.
- Confirm overlap frames are transferred once and routed to every applicable window.
- Measure decode, GPU-to-system-memory transfer, normalization, and total wall time separately where possible.
- Keep uniform FPS sampling available and retain it as the default until results justify any change.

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
- Shared overlap frames are decoded and transferred once, but remain available to each window that currently contains them.
- The software decoder remains supported and behaviorally equivalent.
- No policy becomes the default merely because its implementation exists; performance and evidence-equivalence gates must both pass.
