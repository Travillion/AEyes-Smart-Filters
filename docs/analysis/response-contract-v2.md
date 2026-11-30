# Analyzer Response Contract v2

**Applies to:** iterative, provider-independent scene detection  
**Status:** Implemented and covered by automated tests

This contract adds iterative evidence gathering to the existing analyzer boundary. The provider-independent pipeline and local Ollama adapter implement this contract. The pipeline supplies each analyzer turn with explicit primary-region ownership, successor status, remaining image budget, and request-round context. It does not change the v1 contract, the `Finding` model, or the downstream temporal-refinement stage.

## Responsibilities

- AEyes owns frame extraction, timestamp validation, request budgets, window ownership, and all decoder operations.
- The analyzer may request additional evidence, but it never accesses the video or controls the sampler.
- The analyzer assesses and classifies candidate content. It does not need to produce frame-accurate EDL boundaries.
- A separate temporal-refinement stage will later determine precise start and stop frames for accepted candidate scenes.

## Per-window evidence budget

| Limit | Value |
|---|---:|
| Initial representative images | 12 |
| Additional images, combined across all rounds | 4 |
| Maximum images supplied for one window's assessment | 16 |
| Maximum additional request rounds | 2 |

The four-image allowance is a shared budget, not four images per round. A round may request any positive number up to the remaining budget. Unused capacity carries into the next round. The analyzer receives all accumulated evidence on each reassessment. AEyes must never silently discard earlier evidence.

The initial 12 images preserve the current default Ollama image limit. Additional requests do not increase the limit for the initial call; they are subsequent calls within the same bounded assessment.

## Window ownership and overlap handoff

Windows are 15 seconds long with a 3-second overlap. For every window that has a successor:

- Its **primary region** is the window start through the start of the next window (equivalently, the window end minus the overlap).
- Its **handoff region** is the trailing overlap.
- A candidate whose suspected activity begins in the primary region belongs to the current window. The analyzer should assess what is visibly supported by the current window's evidence. It must not request frames outside the current window.
- A candidate whose suspected activity begins in the handoff region is deferred to the next window. The current window may return a deferred observation, but must not return it as a confirmed finding or as an uncertain candidate requiring final review. The next window will assess it in its own primary region.
- The final movie window has no successor, so its primary region extends to the end of that window; it must not defer content merely because it falls in what would otherwise have been an overlap.

Deferral applies to assessment ownership, not to whether the current window may mention what it noticed. A deferred observation is a handoff signal, not a finding. The pipeline must preserve it as such and must not interpret it as an empty/no-content result.

Findings and additional-frame requests must remain within the current analysis window. A finding may extend into the trailing overlap when its onset is in the primary region, but its reported interval cannot extend beyond the current window. Cross-window reconciliation is a later pipeline responsibility.

## Response outcomes

Every v2 response has exactly one `decision` field and the fields required for that decision. No extra top-level fields are permitted.

### 1. Complete

Use when the analyzer has enough evidence to finish its assessment, including when no qualifying content is present.

```json
{
  "decision": "complete",
  "findings": []
}
```

Each finding uses the v1 finding fields and validation rules. Findings must be owned by the current window's primary region: their start time must be before the primary-region end. Their entire reported interval must fit inside the current window.

### 2. Request more

Use when additional frames within the current window could materially improve the assessment.

```json
{
  "decision": "request_more",
  "requests": [
    {
      "timestamp": 2386.4,
      "reason": "A closer temporal sample may clarify the visible anatomy."
    },
    {
      "start": 2386.5,
      "end": 2387.5,
      "frame_count": 2,
      "reason": "Additional samples may clarify the exposure."
    }
  ]
}
```

A request is exactly one of:

- A single absolute movie-timeline `timestamp`.
- A bounded absolute movie-timeline `start` and `end`, plus a positive integer `frame_count`.

Every request must include a concise non-empty `reason`. Requests must be finite, ordered, and wholly inside the current window. AEyes validates requests against the remaining four-image budget and rejects duplicate or already-sampled timestamps. A request for a range consumes its declared `frame_count` from the budget.

A `request_more` response cannot include findings or candidates. The model must reassess after AEyes extracts the requested frames and supplies all accumulated evidence. After two additional rounds, or when the four-image budget is exhausted, the analyzer must return `complete` or `uncertain`, not request more.

### 3. Uncertain

Use when the analyzer cannot confidently classify a candidate after using the available evidence, or when additional evidence is unlikely to resolve the ambiguity.

```json
{
  "decision": "uncertain",
  "candidates": [
    {
      "category": "nudity",
      "subcategory": "female_breast",
      "start": 2386.4,
      "end": 2387.1,
      "reason": "Possible breast exposure, but anatomy is obscured by low lighting.",
      "evidence_frame_indices": [3, 4]
    }
  ]
}
```

Uncertain candidates are review-required observations, not confirmed findings and not automatic EDL cut markers. They use absolute timestamps and must fit within the current window; their start must be in the current window's primary region. Evidence indices refer to the exact accumulated image list supplied in that assessment.

An empty candidate list means the analyzer cannot identify a specific suspicious interval to send for review; it must not be used as a substitute for a confident negative assessment.

### 4. Defer

Use when a possible event begins in the trailing overlap and therefore belongs to the next window.

```json
{
  "decision": "defer",
  "observations": [
    {
      "start": 2393.2,
      "end": 2394.0,
      "reason": "Possible exposure begins in the overlap; the next window has ownership.",
      "category": "nudity",
      "subcategory": "female_breast",
      "evidence_frame_indices": [10, 11]
    }
  ]
}
```

A deferred observation must begin in the handoff region. Category and subcategory may be omitted when the evidence is too preliminary to classify. Deferred observations are not confirmed findings and do not trigger temporal refinement. The final window cannot return `defer` because it has no successor.

## Validation and failure behavior

AEyes rejects:

- Unknown or missing fields and unknown decision values.
- Non-finite, negative, reversed, or out-of-window timestamps.
- Findings or uncertain candidates that begin in the handoff region.
- Deferred observations that begin outside the handoff region.
- Additional-frame requests that cross the current window boundary.
- Empty reasons, invalid frame counts, duplicate requests, or requests exceeding the remaining image budget.
- Requests after the maximum number of additional rounds.
- Evidence indices that are duplicated or outside the accumulated image list.

Invalid model output is an analyzer-response error. AEyes must not silently coerce it into a negative result.

## Compatibility

- The v1 response contract remains unchanged and continues to support one-shot analyzers.
- Existing `Finding` and `EvidenceFrame` models remain unchanged.
- The v2 decision/request layer is provider-independent.
- Temporal refinement and frame-accurate EDL boundary selection are explicitly outside this contract.
