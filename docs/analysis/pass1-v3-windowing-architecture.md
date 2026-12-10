# Pass 1 v3 Windowing and Image-Budget Architecture

**Status:** Accepted design; implementation in progress  
**Scope:** Pass 1 v3 movie orchestration, selection planning, model request manifests, and follow-up assessment budgeting.

## Decisions

### 1. Windows are contiguous and non-overlapping

- The selected movie range is partitioned into consecutive half-open windows.
- A frame timestamp belongs to exactly one window.
- Adjacent windows do not share frames or perform look-ahead.
- Window boundaries do not restart or shift the globally anchored selection cadence.
- Movie-wide timestamps and physical frame identities remain authoritative across windows.

Overlap is not a default or configurable windowing behavior. The previous rationale for overlap—anticipating a scene transition near a boundary—does not justify systematically duplicating images and inference work when scene transitions can occur anywhere.

### 2. Every submitted image is an assessment target

- There are no context-only attachments.
- Every image in an initial request receives a request-local frame ID.
- The model returns exactly one assessment record per submitted image.
- Ordered images within a window still provide temporal and visual context to the model.
- Evidence and category decisions must remain grounded in the individual frame being assessed; neighboring frames do not make absent content visible.

### 3. Explicit timestamp selection is the default

Selection rate is expressed as a frames:seconds ratio, for example 1:1, 2:1, or 12:15.

In the default mode, AEyes computes timestamps directly from the globally anchored selection cadence and requests those exact timestamps from the decoder. There is no intermediate candidate-frame sampling or selection step.

### 4. Sample-and-select remains a configurable alternative

Sampling rate is a separate setting used only by the alternative sample-and-select mode:

1. Decode candidate frames at the configured sampling rate.
2. Apply the configured candidate-selection strategy.
3. Submit the selected frames as assessment targets.

Do not use “sampling rate” to describe the default explicit-timestamp selection rate.

### 5. The image bucket includes follow-up reserve

The image bucket is the maximum image workload budget for one window's assessment process, including initial and optional follow-up images.

- image_bucket_size: total available image slots.
- follow_up_reserve: slots reserved for optional follow-up assessment.
- initial_assessment_capacity = image_bucket_size - follow_up_reserve.

For the current example:

- Total image bucket: 16.
- Follow-up reserve: 4.
- Initial assessment capacity: 12.
- Selection rate: 12:15.
- Derived window span: 15 seconds.

The follow-up reserve is a ceiling, not a requirement to send that many images. Follow-up images are used only when warranted, and total images across the initial and follow-up turns must not exceed the bucket.

### 6. Window span is derived

For explicit timestamp selection, the regular initial assessment capacity determines the window span.

Given a normalized selection rate of N frames per T seconds:

window_span = initial_assessment_capacity * T / N

For a 16-image bucket, 4-image follow-up reserve, and 12:15 selection rate:

initial_assessment_capacity = 16 - 4 = 12

window_span = 12 * 15 / 12 = 15 seconds

Window span is not an independent user setting in this model. The final window may be shorter at the end of the selected movie range.

For sample-and-select mode, window span must likewise be derived from the configured candidate sampling and selection policy while respecting the same initial assessment capacity. The precise policy must be explicit and reproducible.

## Configuration terminology

| Setting | Meaning |
|---|---|
| Image bucket size | Maximum total images for a window's initial plus follow-up assessment |
| Follow-up reserve | Maximum portion of the bucket available to optional follow-up images |
| Selection rate | Default explicit-timestamp assessment cadence |
| Sampling rate | Candidate decode cadence in sample-and-select mode |
| Selection strategy | How candidates are chosen in sample-and-select mode |
| Window span | Derived temporal coverage for the initial assessment capacity |

## Migration notes

The current v3 implementation still contains the old architecture in several places:

- Pass1WindowBudget derives an overlapping analysis range and primary ownership range.
- SelectionWindowPlan persists separate analysis and primary ranges.
- The v3 manifest marks successor-owned attachments as context-only.
- The v3 prompt tells the model not to assess context-only images.
- The v3 analyzer currently enforces a 12-image initial request limit.
- Follow-up reserve is not yet represented as part of the v3 window-budget configuration.

These are migration targets, not desired long-term behavior. Existing run manifests must remain readable for review and recovery; new runs should record a versioned plan/configuration that identifies the new non-overlapping, all-target policy. Resume must never silently reinterpret an old run using the new planner.

## Implementation sequence

1. Introduce a versioned image-budget policy with total bucket size and follow-up reserve; derive initial capacity and window span.
2. Add a non-overlapping selection-window planner that assigns every scheduled timestamp exactly once and derives its span from the budget and selection rate.
3. Update the v3 manifest and prompt so every attached image is a target with a frame ID.
4. Update the v3 analyzer, processor, run manifest, CLI, and resume validation to persist and enforce the new policy.
5. Add regression tests for exact boundary ownership, no duplicate timestamps across adjacent windows, derived spans, budget ceilings, and deterministic resume.
6. Update sample-and-select mode separately, retaining the distinction between selection rate and sampling rate.

## Compatibility and safety

- Do not mutate or reinterpret existing completed run artifacts.
- Keep old planner deserialization available for historical runs, or explicitly version and dispatch old/new plan formats.
- Preserve exact requested timestamp and decoded-frame identity validation.
- Never substitute a neighboring decoded frame when an exact requested frame cannot be recovered.
- A follow-up request may add assessments but must not increase the window's total image budget.
