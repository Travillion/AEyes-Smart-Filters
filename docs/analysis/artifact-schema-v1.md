# Analysis Artifact Schema v1

## Purpose

Analysis artifacts are the durable, machine-readable record of AEyes decisions. They must remain useful when generated images and contact sheets are deleted. Images are optional cached evidence, never the sole record of an analysis result.

## Window artifact

Each completed Pass 1 window is stored as an independent JSON document with schema version `1.0.0`. The document contains:

- **Movie identity:** source path, optional file size, modification timestamp, fingerprint, and duration.
- **Window identity:** zero-based index and exact start/end timestamps.
- **Processing metadata:** stage, creation time, model identifier, prompt/response-schema versions, sampling settings, preprocessing version, and algorithm version.
- **Model interactions:** each request round, request payload, raw model response, parsed response, and remaining image budget.
- **Canonical observations:** frame-level assessment, exact movie timestamp, source PTS/time base, category/subcategory, confidence where supplied, model and round provenance, and optional image reference.

Decimal timestamps are serialized as strings to avoid loss of precision during JSON round-trips.

## Canonical frame observation

An observation records the model's assessment independently of the image cache. It includes a stable observation identifier, actual presentation timestamp and PTS/time base, status (`qualifying`, `suspicious`, `context_only`, or `clear`), explanation, source window/frame, request round, and model identifier.

Category, subcategory, and confidence are optional because not every assessment has a content category or calibrated confidence.

## Image availability

An optional image reference has one of three states:

- `retained`: image exists at the recorded relative path.
- `discarded`: image was intentionally deleted; extraction metadata remains.
- `unavailable`: image could not be retained or recovered; extraction metadata remains.

References retain requested and actual timestamps, PTS, time base, dimensions, decoder, and preprocessing version. This supports a future attempt to re-extract from the original movie. It does not guarantee bit-for-bit identical pixels if decoder or preprocessing implementations change.

## Window filenames

Files use:

```text
window-{index:06d}-{HH}-{MM}-{SS}[-f{fraction}].json
```

Examples:

- `window-000000-00-00-00.json`
- `window-000001-00-00-12.json`
- `window-000159-00-31-48.json`
- `window-000160-00-32-00-f125.json`

The zero-padded index is the primary sort and identity field. The timestamp is a human-readable convenience. A fractional suffix is included losslessly only when the start timestamp has a fractional component. Exact start/end values inside the JSON are authoritative.

## Immutability and reruns

A completed artifact represents the output of one run and one window. New prompts, models, preprocessing, or algorithms should produce a new run/artifact rather than silently rewriting historical results. Later stages should consume the JSON records and must not require image files to exist.
