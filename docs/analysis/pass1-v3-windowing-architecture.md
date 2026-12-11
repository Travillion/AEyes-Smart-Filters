# Pass 1 v3 Windowing and Image-Budget Architecture

**Status:** Implemented; current behavior is defined by the runtime code and tests.  
**Scope:** Pass 1 v3 movie orchestration, selection planning, model request budgets, retries, and follow-up assessment budgeting.

## 1. Window ownership

- The selected movie range is partitioned into consecutive, half-open, non-overlapping windows.
- Each scheduled timestamp belongs to exactly one window.
- Adjacent windows do not share frames or perform look-ahead.
- Window boundaries do not restart or shift the globally anchored selection cadence.
- Movie-wide timestamps and physical frame identities remain authoritative across windows.

There are no context-only attachments. Every submitted image is an assessment target and receives a request-local frame ID. The model returns exactly one assessment record per submitted image. Python owns timestamps, frame extraction, window ownership, evidence history, and findings.

## 2. Selection policy

Selection rate is expressed as a frames:seconds ratio, for example 1:1, 2:1, or 12:15.

In the default explicit-timestamp mode, AEyes computes timestamps directly from the globally anchored selection cadence and requests those exact timestamps from the decoder. There is no intermediate candidate-frame sampling or selection step.

Sample-and-select remains a configurable alternative:

1. Decode candidate frames at the configured sampling rate.
2. Apply the configured candidate-selection strategy.
3. Submit the selected frames as assessment targets.

Sampling rate is a separate setting used only by sample-and-select mode. It is not the default explicit-timestamp selection rate.

## 3. Image budget

The image bucket is the maximum image workload budget for one window's assessment process, including the initial assessment and optional follow-up images.

- `image_bucket_size`: total available image slots.
- `follow_up_reserve`: slots reserved for optional follow-up assessment.
- `initial_assessment_capacity = image_bucket_size - follow_up_reserve`.

Current CLI defaults:

- Total image bucket: **20**.
- Follow-up reserve: **4**.
- Initial assessment capacity: **16**.

These are configurable operating defaults, not immutable design limits; they may be refined as model quality, context limits, and benchmark results evolve. The follow-up reserve is a ceiling, not a requirement to send that many images. Follow-up images are used only when warranted, and the total workload must respect the configured bucket.

## 4. Derived window span

For explicit timestamp selection, the regular initial assessment capacity determines the window span.

Given a normalized selection rate of N frames per T seconds:

`window_span = initial_assessment_capacity * T / N`

For the current defaults and a 12:15 selection rate:

`initial_assessment_capacity = 20 - 4 = 16`

`window_span = 16 * 15 / 12 = 20 seconds`

Window span is derived, not an independent user setting in this model. The final window may be shorter at the end of the selected movie range.

For sample-and-select mode, window span is likewise derived from the configured candidate sampling and selection policy while respecting the same initial assessment capacity.

## 5. Window-level model retry policy

A window may receive up to **three total model-analysis attempts** when a response fails strict parsing or contract validation:

1. First request to the configured primary model.
2. One fresh retry to the same primary model.
3. If a fallback model is configured, one fresh attempt using that fallback model.

Thus, without a configured fallback, the maximum is two attempts. With a configured fallback, the maximum is three. The fallback is not required for the first two attempts to run.

Every retry is an independent fresh model interaction using the same window evidence and prompt inputs. The model is never shown its previous response, validation diagnostics, or a request to repair/correct its output. There is no second-chance correction prompt or response-editing step.

Only strict contract-validation failures advance this model-attempt sequence. Operational exceptions such as transport failures or timeouts follow their separate operational handling and are not silently converted into model-response repair attempts. If all configured attempts fail validation, the window is left in a needs-attention/recoverable state and its attempt records preserve the outcomes.

## 6. Configuration terminology

| Setting | Meaning |
|---|---|
| Image bucket size | Maximum total images for a window's initial plus follow-up assessment |
| Follow-up reserve | Maximum portion of the bucket available to optional follow-up images |
| Initial assessment capacity | Image bucket minus follow-up reserve |
| Selection rate | Default explicit-timestamp assessment cadence |
| Sampling rate | Candidate decode cadence in sample-and-select mode |
| Selection strategy | How candidates are chosen in sample-and-select mode |
| Window span | Derived temporal coverage for the initial assessment capacity |
| Fallback model | Optional model used for the final independent window attempt |

## 7. Resume and compatibility

- Persist the movie/window manifest and planned configuration so interrupted runs can resume deterministically.
- Validate completed window artifacts before treating a window as complete.
- Preserve exact requested timestamp and decoded-frame identity validation.
- Never substitute a neighboring decoded frame when an exact requested frame cannot be recovered.
- Resume must not silently reinterpret a prior run using a different planner or budget configuration.

The runtime implementation and its tests are authoritative. This document describes the current architecture and should be updated when the implementation's behavior or supported configuration changes.
