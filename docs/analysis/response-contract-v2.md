# Analyzer Response Contract v2

**Status:** Frame-level iterative detection contract.

This contract separates **detection** from **temporal refinement**. Pass 1 identifies individual sampled frames that visibly contain objectionable content, suspicious frames that need closer inspection, and frames that belong to the next overlapping window. It never estimates scene duration or returns start/end times. A later refinement pass examines the video around flagged frames at much higher temporal resolution and determines exact EDL boundaries.

The v1 analyzer, v1 `Finding` model, and existing one-shot pipeline remain unchanged.

## Evidence budget and ownership

- Initial evidence: 12 representative images.
- Additional evidence: 4 images total, across at most 2 request rounds.
- Maximum supplied per assessment: 16 images.
- Every reassessment receives all accumulated images; evidence is never silently discarded.
- Requests must stay inside the current window.
- For overlapping windows, frames before the successor's start belong to the current window; frames at or after it are handed off. The final window has no handoff region.

## Detection contract

The model must assess every supplied frame independently. It must distinguish direct visible evidence from ambiguous clues and absent content. A finding may cite only frames where qualifying content is actually visible. Contextual frames do not count as direct evidence. A later cutaway or empty shot must not inherit a previous frame's classification.

No finding, candidate, or deferred observation may contain `start`, `end`, duration, or interval fields. Frame indices are zero-based positions in the exact accumulated image list supplied for that model turn. AEyes resolves those indices to the exact sampled timestamps.

## Decisions

### Complete

Use when assessment is complete, including a confident negative:

```json
{
  "decision": "complete",
  "findings": [{
    "category": "nudity",
    "subcategory": "female_breast",
    "confidence": 0.9,
    "description": "Qualifying anatomy is visible.",
    "frame_indices": [2, 4]
  }]
}
```

Each finding requires category, confidence (0–1), description, and non-empty `frame_indices`. Subcategory is optional.

### Request more

Use when a specific ambiguous frame could be resolved by closer temporal sampling:

```json
{
  "decision": "request_more",
  "requests": [{
    "timestamp": 2383.5,
    "reason": "Frame 2 is ambiguous; inspect nearby frames for visible anatomy."
  }]
}
```

A request is either one timestamp or a bounded range with `frame_count`. Requests consume the shared four-image budget. The model must not request already-sampled timestamps or exceed the current window.

### Uncertain

Use when a suspicious frame remains inconclusive after useful additional evidence has been considered:

```json
{
  "decision": "uncertain",
  "candidates": [{
    "category": "nudity",
    "subcategory": "female_breast",
    "reason": "Suggestive silhouette, but qualifying anatomy is not discernible.",
    "frame_indices": [2]
  }]
}
```

Candidates are for human review, not confirmed findings or automatic EDL cuts.

### Defer

Use for possible content visible in handoff-region frames:

```json
{
  "decision": "defer",
  "observations": [{
    "reason": "Possible content appears in a frame owned by the next window.",
    "category": "nudity",
    "frame_indices": [11]
  }]
}
```

Deferred observations are handoff signals, not findings or negative results. The final window cannot defer.

## Validation

AEyes rejects unknown or missing fields, invalid taxonomy, invalid confidence, empty/duplicate/out-of-range frame indices, evidence cited from the wrong ownership region, malformed requests, duplicate or overlapping requests, and requests beyond the remaining budget or round limit. Invalid output is an analyzer-response error, never silently converted to a negative result.

## Pass 2: temporal refinement

The detection pass identifies *what to investigate and which sampled frames support it*. A separate temporal-refinement pass expands around those frame timestamps, inspects video at higher temporal resolution, and determines exact start/stop boundaries. Sparse detection samples are not expected to establish duration or frame-accurate boundaries.
