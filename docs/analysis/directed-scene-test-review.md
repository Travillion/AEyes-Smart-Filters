# Directed Scene Analysis — experimental review contract

## Purpose

This document defines the first experimental review workflow for Directed Scene Analysis. It is intentionally separate from Pass 1 review and does not implement event grouping, scene consolidation, temporal refinement, or EDL generation.

The initial Alien wall-picture experiment asks one narrow question: for each explicitly sampled frame in a user-specified scene interval, are the specified wall pictures visibly present?

## Review unit

The review unit is one sampled image.

Every frame record must be retained, including model-cleared frames and frames that could not be assessed. A model response failure must never be converted into a negative classification.

Each frame has:

- An immutable model classification: \`flagged\`, \`cleared\`, or \`unassessed\`.
- An optional human classification: \`flagged\` or \`cleared\`.
- A stable canonical \`frame_key\` shared across model/batch runs that reuse the same decoded image archive.

The effective classification is the human classification when present; otherwise it is the model classification. Human decisions are stored separately and never modify model output.

## Review filters and groups

The interface has two filters:

- All flagged: frames whose model classification is \`flagged\`.
- All cleared: frames whose model classification is \`cleared\`.

Unassessed frames are counted and reported separately. They are not silently placed in the cleared filter.

Within each filter, matching frames are divided into fixed-size review groups (12 by default) solely to make the interface and bulk actions manageable. These groups have no event, scene, temporal-continuity, or semantic meaning. A group may contain frames from different camera angles or separated portions of the supplied scene interval.

## Human actions

Each frame has Confirm and Reject actions. Each group has Confirm remaining and Reject remaining actions.

Actions are relative to the model classification:

- Confirm stores the same classification the model returned.
- Reject stores the opposite classification (\`flagged\` becomes \`cleared\`; \`cleared\` becomes \`flagged\`).

A group action applies only to frames without an existing human classification. It must preserve all prior individual human decisions. The persisted record contains only the resulting human classification and update timestamp; it does not record whether the reviewer acted through a group or individual control.

A human decision can be cleared, returning that frame to the model classification.

## Canonical image archive and cross-run ground truth

All model/batch configurations for one experiment reuse one canonical archive of decoded images. Every assessment run references the same archive images and stable frame keys.

Recommended layout:

\`\`\`text
directed-scene-test/
├── scene-specification.json
├── frame-archive/
│   ├── frame_000001.jpg
│   └── ...
└── runs/
    ├── qwen-4fps-batch4/
    │   ├── run-manifest.json
    │   └── review/
    │       └── decisions.json
    └── gemma-4fps-batch4/
        └── run-manifest.json
\`\`\`

The run manifest's \`frames\` list is complete and chronological. Its \`image_path\` values are relative to the experiment root, for example \`frame-archive/frame_000001.jpg\`. Run directories are direct children of \`runs/\`; the review reader resolves and validates image paths within the experiment root.

A frame key is the SHA-256 digest of the requested timestamp, decoded PTS, and decoded time base. This makes the key independent of model identity, request batch size, and model classification while still binding it to the canonical decoded frame identity.

The first fully reviewed run can export \`human-reference.json\`. Export is permitted only after every frame has a human classification. The reference includes movie fingerprint, scene ID and strict time range, sampling rate, frame count, requested and actual timestamps, PTS/time base, and human classification.

A reference may be applied to another run only if movie fingerprint, scene identity/range, sampling rate, frame count, and the complete set of frame keys and frame timing identities match exactly. No nearest-timestamp or partial matching is performed.

## Run manifest shape

The reader expects \`run-manifest.json\` with:

- \`schema_version\`: \`1.0.0\`
- \`run_id\`
- \`status\`
- \`movie\`: \`source_path\` and optional \`fingerprint\`
- \`scene\`: \`id\`, \`title\`, \`start_seconds\`, \`end_seconds\`, and optional description/filter metadata
- \`analysis\`: \`model_id\`, \`sampling_rate\`, and \`batch_size\`
- \`frames\`: chronological frame records

Each frame record contains:

- \`frame_id\`
- \`frame_key\`
- \`requested_timestamp\`
- \`actual_timestamp\`
- \`pts\`
- \`time_base_numerator\`
- \`time_base_denominator\`
- \`image_path\`
- \`model_classification\`
- \`reason\`
- \`model_id\`
- \`batch_index\`
- \`width\`
- \`height\`

Requested timestamps must be inside the strict half-open scene interval \`[start_seconds, end_seconds)\`. Frames must be ordered by strictly increasing requested timestamp. Actual decoded PTS is recorded independently; the requested timestamp is never substituted for the decoded PTS.

## Human decisions

Human decisions are stored in:

\`\`\`text
<run-directory>/review/decisions.json
\`\`\`

The file is versioned, run-scoped, and atomically replaced. Decisions are keyed by canonical \`frame_key\` and contain only the human classification and update timestamp. The original model classification, reason, and model response remain immutable in the run manifest.

## Local review interface

Launch with:

\`\`\`powershell
aeyes-directed-review "D:\\Experiments\\Alien-Directed\\runs\\qwen-4fps-batch4"
\`\`\`

The server binds only to \`127.0.0.1\`, requires a random per-session token, and serves images from the validated experiment archive. It provides flagged/cleared filters, fixed-size review groups, individual and bulk Confirm/Reject actions, and an export-ground-truth action that becomes available only after every frame has a human classification.

## Non-goals for this initial rollout

- No event grouping or continuity grouping.
- No chronological filmstrip requirement.
- No automatic image selection after decoding.
- No boundary refinement or EDL output.
- No modification of Pass 1 review or artifact schemas.
- No model-to-model comparison in the review interface; comparison is performed after the reference mapping is established.
