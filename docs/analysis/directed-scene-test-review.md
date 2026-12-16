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

## Review views and groups

The interface has three views:

- All images: every canonical frame in chronological order, including model-unassessed frames.
- All flagged: frames whose current model classification is `flagged`.
- All cleared: frames whose current model classification is `cleared`.

Unassessed frames remain visible in All images and can receive an explicit human label of `flagged` or `cleared`. They are never silently treated as model-cleared.

All images is divided into fixed-size groups of 12 consecutive canonical frames. The filtered views group their matching frames in sets of 12. These groups exist only to make review and bulk actions manageable; they have no event, scene, temporal-continuity, or semantic meaning. Model batch/window starts are identified on the relevant frame cards.

## Human actions

Flagged and cleared frames retain Confirm and Reject actions. Each group has Confirm remaining and Reject remaining actions.

Unassessed frames instead provide explicit Mark flagged and Mark cleared actions, including equivalent bulk actions for the remaining frames in a group. There is no model classification to confirm or reject for an unassessed frame.

For flagged and cleared frames, actions are relative to the model classification:

- Confirm stores the same classification the model returned.
- Reject stores the opposite classification (\`flagged\` becomes \`cleared\`; \`cleared\` becomes \`flagged\`).

For unassessed frames, Mark flagged or Mark cleared stores the reviewer's direct human classification. The model classification remains \`unassessed\`.

A group action applies only to frames without an existing human classification. It must preserve all prior individual human decisions. The persisted record contains only the resulting human classification and update timestamp; it does not record whether the reviewer acted through a group or individual control.

A human decision can be cleared, returning that frame to the model classification.

## Canonical image archive and cross-run ground truth

All model/batch configurations for one experiment reuse one canonical archive of decoded images. Every assessment run references the same archive images and stable frame keys.

Recommended layout:

```text
directed-scene-test/
├── scene-specification.json
├── archive-manifest.json
├── frame-archive/
│   ├── frame_000001.jpg
│   └── ...
├── review/
│   └── decisions.json
└── runs/
    ├── qwen-4fps-batch4/
    │   └── run-manifest.json
    └── gemma-4fps-batch4/
        └── run-manifest.json
```



The run manifest's \`frames\` list is complete and chronological. Its \`image_path\` values are relative to the experiment root, for example \`frame-archive/frame_000001.jpg\`. Run directories are direct children of \`runs/\`; the review reader resolves and validates image paths within the experiment root.

A frame key is the SHA-256 digest of the requested timestamp, decoded PTS, and decoded time base. This makes the key independent of model identity, request batch size, and model classification. The separate archive ID ensures the human reference is only reused with runs created from the same canonical extraction.

New archives also store an `image_sha256` digest for each canonical JPEG. Before an assessment or resume, the runner verifies every image that has a recorded digest and refuses to send altered bytes to the model. For backward compatibility, `image_sha256` is optional when reading an archive. Existing archives created before this integrity field was introduced remain valid: missing hashes are not treated as corruption, the images are not rewritten, and batch-size 12/16 runs and resume operations can continue against the original JPEG files. New archives receive hashes automatically. The separate archive ID ensures the human reference is only reused with runs created from the same canonical extraction.

Human classifications are persisted once per canonical archive at `<experiment>/review/decisions.json`, independently of any model run. Switching the loaded manifest therefore preserves all human decisions. When opening an older experiment for the first time, compatible per-run decision files are migrated into the archive-level store; conflicting legacy labels are reported rather than silently resolved.

The review page calculates live human-reference performance for the currently loaded run: true hits, true rejections, false positives, false rejections, accuracy, precision, recall, specificity, and F1. Only human-reviewed frames are considered. Model-unassessed frames are reported separately and excluded from the confusion matrix. Review coverage is shown alongside the metrics. The older JSON reference export/import helpers remain available for offline tooling, but the browser review workflow no longer requires an export step.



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
- optional \`image_sha256\` (present in newly prepared archives; absent in legacy archives)
- \`model_classification\`
- \`reason\`
- \`model_id\`
- \`batch_index\`
- \`width\`
- \`height\`

Requested timestamps must be inside the strict half-open scene interval \`[start_seconds, end_seconds)\`. Frames must be ordered by strictly increasing requested timestamp. Actual decoded PTS is recorded independently; the requested timestamp is never substituted for the decoded PTS.

## Human decisions

Human decisions are stored once per canonical image archive:

```text
<experiment-directory>/review/decisions.json
```

The file is versioned, archive-scoped, and atomically replaced. Decisions are keyed by canonical `frame_key` and contain only the human classification and update timestamp. They are independent of the currently loaded model run. When opening an older experiment, compatible per-run decision files are migrated into this store; conflicting legacy labels stop migration and must be resolved rather than silently overwritten.

## Local review interface

Launch with:

\`\`\`powershell
aeyes-directed-review "D:\\Experiments\\Alien-Directed" --manifest "D:\\Experiments\\Alien-Directed\\runs\\qwen-4fps-batch4\\run-manifest.json"
\`\`\`

The server binds only to `127.0.0.1`, requires a random per-session token, and serves images from the validated experiment archive. The viewer opens in All images (chronological order), All flagged, or All cleared. Each view retains individual and bulk human-review actions. Groups contain 12 frames; the All images view groups consecutive canonical frames, and model batch/window starts are marked on frame cards. A browser file picker can load another run manifest, which is validated against the canonical archive before replacing the active model overlay.

The review toolbar provides display-only image-concealment controls: Hide/Show all images and Hide/Show flagged images. A flagged frame is determined by its effective content classification (human review when present, otherwise the model). These controls set the image opacity to zero while preserving every chronological frame card, timestamp, model interpretation, content classification, and human-review decision. Concealed images cannot be opened from their card until shown again. Concealment never changes classifications, human decisions, editorial decisions, metrics, or saved data. In the Block Builder, Hide flagged frames is enabled by default and can be toggled independently; flagged frame cards and their CUT/KEEP controls remain visible while their images are concealed. The Show/Hide all images control conceals every image without removing cards. Visibility settings affect only image presentation in the current browser session.

The Block Builder provides a saved-revision picker and a Load saved build action. The picker lists immutable revisions for the active archive and source model run. Loading restores that revision's editorial overrides into the current editor; it does not modify model classifications or human-review decisions, and it does not create or overwrite a saved revision. Before loading, the server verifies that the revision belongs to the active archive and run and that its content-decision fingerprint still matches the current model and human decisions. If those inputs have changed, loading is rejected and a new block revision must be built.

The performance summary compares the active model run with saved human labels. It reports true hits, true rejections, false positives, false rejections, accuracy, precision, recall, specificity, F1, and human-review coverage. Unreviewed frames and model-unassessed frames are excluded from the confusion matrix. The review page no longer has an Export ground truth button; JSON reference helpers remain available for offline analysis tooling.

## Non-goals for this initial rollout

- No event grouping or continuity grouping.
- No arbitrary timestamp-level boundary editing or EDL output; the current editorial refinement is frame-level inclusion/exclusion.
- No modification of Pass 1 review or artifact schemas.
- No simultaneous multi-model comparison in the review interface.

## Initial Alien wall-picture experiment

The committed scene specification is:

\`\`\`text
experiments/directed-scene-test-001/scene-specification.json
\`\`\`

It defines the strict half-open interval 4919–4981 seconds (01:21:59–01:23:01), including the one-second margins around the requested 01:22:00–01:23:00 scene. The experiment uses 4 fps only. This yields 248 requested timestamps when the schedule is anchored at the scene start and excludes the end boundary.

Prepare the canonical archive once:

\`\`\`powershell
python tools/prepare_directed_scene_archive.py --media "D:\\Temp Projects\\ALIEN\\Alien.mkv" --scene-spec "experiments\\directed-scene-test-001\\scene-specification.json" --experiment "D:\\Temp Projects\\ALIEN\\directed-scene-test-001" --fps 4 --decoder d3d11va
\`\`\`

The archive defaults to the existing Ollama image defaults: 1280-pixel maximum side and JPEG quality 90. It decodes only the explicit scheduled timestamps and saves only those decoded images. The archive manifest records requested timestamp, actual PTS/time base, image dimensions, and stable frame key.

Run each model/batch configuration against the same archive. Example:

\`\`\`powershell
python tools/run_directed_scene_assessment.py --archive-manifest "D:\\Temp Projects\\ALIEN\\directed-scene-test-001\\archive-manifest.json" --output "D:\\Temp Projects\\ALIEN\\directed-scene-test-001\\runs\\qwen-batch4" --model "qwen3-vl:8b-instruct" --batch-size 4
\`\`\`

Repeat with batch sizes 8 and 16 and model gemma4:12b, changing only the output directory, model, and batch size. Each assessment request contains the complete scene specification and its own timestamped image batch. No previous request's model response is included in a later request. Batch size 12 is also supported for an optional follow-up experiment if the batch-16 response failures warrant testing an intermediate batch size; it is not part of the initial six-run matrix.

Open the canonical archive with a model run loaded:

```powershell
aeyes-directed-review "D:\Temp Projects\ALIEN\directed-scene-test-001" --manifest "D:\Temp Projects\ALIEN\directed-scene-test-001\runs\qwen-batch4\run-manifest.json"
```

Human decisions persist in the experiment-level review directory. Load another run manifest from the browser to evaluate it against the same labels. For legacy offline comparison scripts that still require a standalone reference JSON, the existing export helper remains available outside the browser workflow.

Compare all six runs against that reference:

Compare all six runs against that reference:

\`\`\`powershell
python tools/compare_directed_scene_runs.py --reference "D:\\Temp Projects\\ALIEN\\directed-scene-test-001\\runs\\qwen-batch4\\review\\human-reference.json" --run "D:\\Temp Projects\\ALIEN\\directed-scene-test-001\\runs\\qwen-batch4" --run "D:\\Temp Projects\\ALIEN\\directed-scene-test-001\\runs\\qwen-batch8" --run "D:\\Temp Projects\\ALIEN\\directed-scene-test-001\\runs\\qwen-batch16" --run "D:\\Temp Projects\\ALIEN\\directed-scene-test-001\\runs\\gemma-batch4" --run "D:\\Temp Projects\\ALIEN\\directed-scene-test-001\\runs\\gemma-batch8" --run "D:\\Temp Projects\\ALIEN\\directed-scene-test-001\\runs\\gemma-batch16" --output "D:\\Temp Projects\\ALIEN\\directed-scene-test-001\\comparison.json"
\`\`\`

The comparison reports confusion-matrix counts, accuracy, precision, recall, specificity, false-positive/false-negative rates, coverage, consecutive error runs, and recovery lag after human-label transitions. Unassessed model frames are excluded from the confusion-matrix denominators and counted separately.

## Experimental limitations

The archive preparation and assessment commands are new experimental tooling. They do not change Pass 1. The initial implementation uses the existing scheduled decoder and local Ollama HTTP client. The assessment runner validates each batch as an indivisible experimental unit. A batch is accepted only when the response contains exactly one valid assessment for every submitted frame ID, in the expected order. Any request or contract failure rejects the entire batch; partial assessments are never accepted.

Each batch receives an initial request and one automatic fresh retry using the same model, exact same prompt, and exact same canonical JPEG bytes. No fallback model is configured. Both attempts are preserved as separate files under `responses/`, including raw model content when received, Ollama metadata, expected and actual assessment counts, validation status, and request/validation errors. The run manifest records the attempt history and distinguishes first-attempt success, automatic-retry success, and success after an explicit resume.

A run can be resumed with `--resume`. The runner verifies that the canonical archive, movie/scene identity, model, sampling rate, prompt version, and batch size match the original run. These experiment-defining settings cannot change during resume; the request timeout may be adjusted and is recorded per session. Completed batches are skipped and never submitted again. Only pending or failed batches are retried, with up to two fresh same-model attempts during that resume session. The runner reads the archived JPEGs directly; it does not decode the movie again. Each resume session is recorded in the manifest.

Circuit breakers stop a session after three consecutive unresolved batches or ten unresolved batches total by default. These limits can be changed with `--max-consecutive-unresolved` and `--max-total-unresolved`. A stopped run retains completed work and unresolved/pending batch state for a later resume.

Example resume command after a run has unresolved batches:

```powershell
python tools/run_directed_scene_assessment.py --archive-manifest "D:\\Temp Projects\\ALIEN\\directed-scene-test-001\\archive-manifest.json" --output "D:\\Temp Projects\\ALIEN\\directed-scene-test-001\\runs\\qwen-batch16" --model "qwen3-vl:8b-instruct" --batch-size 16 --resume
```

The manifest reports batch counts, total attempts, request failures, validation failures, first-attempt successes, automatic-retry successes, and resume-retry successes. Unresolved frames remain `unassessed`; they are never converted to cleared. They remain visible in the reviewer's All images view and can receive an explicit human classification.


## Block Builder — implementation contract

The Block Builder is a separate editorial layer over the active model run and archive-level human decisions. It never changes either source. Directed Scene Review makes **content decisions**; the Block Builder makes **editing decisions**.

For each canonical frame, the starting editorial status is derived from the effective content classification: flagged starts as **cut**, and cleared starts as **keep**. The effective content classification is the saved human classification when one exists; otherwise it is the active run's model classification. Model-only classifications are valid inputs. Human review remains optional quality control.

Every frame must have an assessed content classification before the Block Builder can be used. Any remaining unassessed frame blocks construction and must be resolved in Directed Scene Review. The Block Builder never invents a keep decision for unresolved content.

The chronological frame editor is the single source of truth for editing. Every frame can be explicitly toggled between **CUT** and **KEEP**, including frames whose starting status came from the opposite content classification. A frame's editorial override is decisive for editing. Kept frames remain at full opacity; cut frames are displayed at 70% opacity by default. The image opens the shared full-size viewer, while a separate status control changes the editorial decision.

Consecutive cut frames form one contiguous Pass 2 window. A kept frame splits cut windows; there is no separate gap-merging operation. Window start and end times are derived from the chronological frame schedule. Each frame ends at the next sampled timestamp; the final frame uses the median sampling interval, capped at the scene end. The editor displays the chronological timeline, cut/keep status, window durations, and provenance counts.

Each frame record in a saved revision retains its effective content classification and whether that classification came from the model or human review, alongside its editorial status and whether the status was explicitly overridden. Editorial overrides can mark a model-cleared or human-cleared frame cut, or retain a flagged frame. These editing decisions never rewrite the model classification or the archive-level human decisions file.

Drafts are archive-level, source-run-specific immutable revisions stored under:

\`\`\`text
review/block-configurations/revision-NNN.json
\`\`\`

Each revision records schema version 1.2.0, the archive ID, active source run ID, scene ID, a fingerprint of the model classifications and human decisions used to construct it, the complete chronological frame status list, explicit editorial overrides, cut and keep frame keys, and the resulting Pass 2 windows. A different active model run or changed content-decision fingerprint requires a newly generated draft; revisions are not silently reused across runs. Saving a draft never writes or fabricates a human review decision.

The Pass 2 handoff remains a separate integration step. It must be based on the actual Pass 2 input contract and require explicit confirmation of the selected windows and their model-only versus human-reviewed provenance. Confirmation accepts the current editorial inputs; it does not claim that model-only frames were human-reviewed.
