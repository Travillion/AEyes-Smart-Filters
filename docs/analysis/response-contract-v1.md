# Analyzer Response Contract v1

**Applies to:** `aeyes-content-detection` version `1.0.0`

This contract defines the provider-neutral JSON boundary between a vision model and AEyes. A provider adapter may request structured output using this shape, but all responses must pass through the local parser before entering the analysis pipeline.

## Top-level response

Return one JSON object with exactly one field:

- `findings`: an array of finding objects. An empty array means no qualifying content was found in this window.

## Finding object

Required fields:

| Field | Type | Meaning |
|---|---|---|
| `category` | string | One of the four taxonomy categories |
| `start` | number | Absolute movie-timeline start in seconds |
| `end` | number | Absolute movie-timeline end in seconds; exclusive |
| `confidence` | number | Confidence from 0 through 1 |
| `description` | string | Concise description of visible evidence |

Optional fields:

| Field | Type | Meaning |
|---|---|---|
| `subcategory` | string or null | A permitted category-specific taxonomy label |
| `evidence_frame_indices` | array of integers | Zero-based positions in the exact frame sequence supplied for this window |

### Example

```json
{
  "findings": [
    {
      "category": "nudity",
      "subcategory": "female_breast",
      "start": 125.0,
      "end": 126.5,
      "confidence": 0.92,
      "description": "Majority of the breast is visibly exposed.",
      "evidence_frame_indices": [4, 5]
    }
  ]
}
```

## Timing and evidence rules

- `start` and `end` are absolute seconds on the original movie timeline, never offsets relative to the current window.
- Each finding must fit entirely inside the analysis window being evaluated.
- Ranges are half-open: start is included and end is excluded.
- Evidence indices refer to positions in the submitted frame list, starting at zero. They are not timestamps and are not global sample IDs.
- AEyes resolves those positions to its own stable sampled-frame index and timestamp references.
- Evidence indices must be unique and refer to frames that were actually supplied.
- Use an empty or omitted evidence list only when no specific supplied frame can be cited; prefer evidence references whenever possible.

## Validation

The local parser rejects malformed JSON, unknown or missing fields, invalid categories/subcategories, mismatched subcategories, non-finite or out-of-range confidence, invalid time ranges, ranges outside the window, and invalid evidence references. Unknown fields are rejected rather than silently ignored.

The parser returns immutable `Finding` objects. Provider-specific response formats must be translated into this contract by an adapter; provider SDK objects must not enter the core analysis pipeline.

This contract intentionally does not specify image transport, prompts, model selection, retry behavior, or confidence thresholds. Those belong to a later provider integration.
