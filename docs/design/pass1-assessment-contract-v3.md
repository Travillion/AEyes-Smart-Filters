# Pass 1 Model Assessment Contract v3 — Design Draft

**Status:** Milestone 1 design proposal; not implemented  
**Base branch:** `test/alien-630s-malformed-response-regressions`  
**Design branch:** `design/pass1-assessment-contract-v3`

## 1. Purpose

Replace the current model-authored decision protocol with a smaller contract in which the vision model reports what is visible in each supplied frame and Python owns all workflow, sampling, evidence, and window-ownership decisions.

The central rule is:

> The model interprets images. Python manages evidence and the analysis workflow.

This is a design proposal. It does not change the current runtime behavior, parser, prompts, artifacts, or existing Alien run.

## 2. Problems in the current contract

The current model response combines two overlapping representations:

- `frame_assessments`: a classification and explanation for each supplied image.
- Decision-specific fields: `findings`, `candidates`, `requests`, and `observations`.

The model must keep these representations consistent while also selecting a workflow decision, choosing timestamps, respecting sampling limits, and observing primary/handoff ownership. The parser primarily validates the decision-specific fields, while the pipeline separately inspects frame assessments. The correction prompt adds another schema description and can ask for a decision that is no longer available at the current request round.

The v3 contract removes these duplicated responsibilities from the model response.

## 3. Responsibility boundary

### Vision model owns

- Inspecting every supplied image.
- Interpreting the ordered sequence to clarify what is visible.
- Assessing each frame independently for the supported content categories.
- Distinguishing qualifying, suspicious, context-only, and clear frames.
- Giving a concise, frame-specific explanation.
- Identifying category and, when applicable, subcategory.

### Python owns

- Frame extraction, submitted ordering, stable indices, and timestamps.
- Strict response parsing and taxonomy validation.
- Evidence history across model turns.
- Primary-region and handoff ownership.
- Additional-frame selection, deduplication, budget, and request-round limits.
- Whether another model assessment is required.
- Findings and review candidates derived from primary-owned assessments.
- Final Pass 1 decision/status and persisted artifacts.

The model is not asked to return a decision, sampling request, finding, candidate, observation, start time, end time, or duration.

## 4. Proposed v3 response shape

The response contains exactly one top-level field: `frame_assessments`.

Each assessment-target image must have exactly one corresponding assessment, in submitted-target order. Context-only images may also be supplied to help interpret the sequence, but they are explicitly marked as non-target context and must not receive assessment records. `frame_index` is zero-based and refers only to the assessment-target list—not a movie timestamp, context-image position, or an index from a previous model turn.

Proposed example:

```json
{
  "frame_assessments": [
    {
      "frame_index": 0,
      "assessment": "clear",
      "category": null,
      "reason": "No relevant content is visible in this frame."
    },
    {
      "frame_index": 1,
      "assessment": "suspicious",
      "category": "nudity",
      "reason": "Possible exposed anatomy is partly obscured, so the frame is inconclusive."
    },
    {
      "frame_index": 2,
      "assessment": "qualifying",
      "category": "gore",
      "reason": "Graphic blood and exposed tissue are clearly visible."
    },
    {
      "frame_index": 3,
      "assessment": "context_only",
      "category": null,
      "reason": "This shot establishes the setting but contains no plausible indication of a supported category."
    }
  ]
}
```

### 4.1 Assessment values

Only these four values are valid:

| Assessment | Meaning | Pass 1 consequence |
|---|---|---|
| `qualifying` | Supported content is actually visible in this frame. | Eligible to become a finding if it belongs to the primary region. |
| `suspicious` | A plausible indication exists, but the frame is inconclusive. | Must remain accounted for; investigate further when possible, otherwise create a review candidate. |
| `context_only` | The frame helps interpret the sequence but contains no plausible indication of supported content itself. | Never becomes a finding, candidate, or handoff observation by itself. |
| `clear` | No supported content or plausible suspicion is visible. | No evidence output. |

### 4.2 Field rules proposed for the first schema revision

- `frame_index`: required non-negative integer, unique within the response.
- `assessment`: required enum value from the four values above.
- `category`: required; one of `nudity`, `sexual_activity`, `violence`, `gore`, or `null`.
- `subcategory`: optional; only valid when a supported category is present.
- `reason`: required non-empty string describing the current frame.

Category consistency:

- `qualifying` and `suspicious` require a supported, non-null category.
- `clear` and `context_only` require `category: null` and must not have a subcategory.
- A subcategory must be valid for its category.
- A suspicious category describes the type of content being investigated; it does not mean the content is confirmed.
- No category may be inferred by Python from free-text reasoning.

The existing supported subcategories are:

- `nudity`: `female_breast`, `male_genitalia`, `female_genitalia`, `buttocks`, `pubic_hair`
- `sexual_activity`: `same_sex_kissing`

Confidence is intentionally omitted. The distinction between `suspicious` and `qualifying` is the operational confidence distinction; a numerical model score would imply calibration that has not been demonstrated and would add another failure point. The result model should not require a synthetic or uncalibrated confidence value.

## 5. Frame coverage and indexing invariants

For every model turn:

1. Python supplies an ordered assessment-target list and, optionally, a separate list of context-only images.
2. `frame_index` refers only to the assessment-target list and is zero-based.
3. Every assessment target must be represented exactly once; context-only images must not be assessed.
4. The preferred response has exactly the indices `0` through `N-1`, in input order, where `N` is the number of assessment targets.
5. Python applies two narrow, deterministic safeguards for common off-by-one mistakes before strict validation:
   - If the response contains every valid index `0` through `N-1` exactly once plus exactly one extra record at index `N`, Python may discard only that extra terminal record. This is permitted only when all real targets are already covered exactly once, no valid index is duplicated, and the extra index is exactly the target count. Record a diagnostic warning with the raw extra record.
   - If the response contains exactly the sequence `1` through `N` once each, with no index `0` and no other indices, Python may normalize this unmistakable 1-based sequence to `0` through `N-1`. Record the normalization in diagnostics. Do not apply this to partial, mixed, duplicated, or otherwise ambiguous index sets.
6. Any other missing, duplicate, negative, non-integer, boolean, or out-of-range index is a validation failure. Never shift individual indices, infer a missing assessment, or discard an extra record at any other index.
7. After either permitted normalization, strict validation must confirm exact one-to-one coverage and input order.

These narrowly bounded cases prevent an isolated count/index confusion from failing a run while ensuring no real frame assessment is silently reassigned or lost. They are deterministic Python compatibility handling, not model-directed guessing.

Python retains the mapping from each submitted index to its actual sampled-frame identity and timestamp. The model never supplies or invents timestamps.

## 6. Temporal reasoning and frame-level evidence

The simplified prompt must retain the visual reasoning rules that are essential to detection quality:

- Interpret the ordered sequence as a whole when context helps clarify an ambiguous image.
- Re-identify the subjects, setting, viewpoint, and visible action in each current frame.
- Do not copy a description or classification forward merely because the scene continues.
- A frame is qualifying only when supported content is actually visible in that frame.
- Do not use nearby frames as evidence merely because they belong to the same scene.
- Do not overlook a brief exposure solely because it is fleeting.
- Content visible on a monitor, photograph, screen, or other in-frame display counts as content in the current frame.
- A silhouette, shadow, reflection, texture, obstruction, or suggestive shape is not proof by itself.
- Do not infer start times, end times, durations, or scene continuity. Pass 1 records frame-level evidence; Pass 2 determines refined scene boundaries.

The existing category definitions and inclusion/exclusion rules remain the source for classification. This redesign is not intended to broaden or narrow the content taxonomy.

## 7. Evidence history across iterative turns

Every additional sampling turn resubmits accumulated evidence. Python maintains a durable ledger keyed by actual sampled-frame identity/timestamp, with assessment history and model-turn provenance retained.

Evidence history is retained for auditability, but it does not make an assessment permanently sticky. A later valid assessment of the same frame may replace the current assessment for that frame. The prior assessment remains in the audit history, not as a competing candidate or finding. In particular, a later `clear` or `context_only` assessment can resolve an earlier `suspicious` assessment when the same frame is reassessed with additional context. A `qualifying` assessment replaces `suspicious` as the current assessment for that frame. A qualifying assessment must not erase unrelated suspicious evidence on other frames.

If a later assessment changes category, the latest valid assessment is authoritative for that frame; the prior category and reason remain in the audit trail. Python must never merge categories or infer a category from the reason text.

**Ownership rule:** each sampled frame has exactly one owning window, assigned by Python before model assessment. The owning window alone may turn that frame's assessment into a finding or review candidate. A frame in a window's handoff/overlap region is owned by the successor window, not the current window. The current window may receive such a frame as visual context, but it is not an assessment target for that window and cannot produce an observation, finding, or candidate from it. The successor assesses it as part of its primary region. This is deferred ownership, not sticky evidence.

## 8. Python-owned orchestration and derived outputs

The model response contains no workflow decision. Python derives the workflow from validated assessments and the current pipeline context.

### 8.1 Primary-region evidence

- Each primary-region `qualifying` assessment is eligible to produce a confirmed frame-level finding.
- Each primary-region `suspicious` assessment remains unresolved and is eligible for additional sampling.
- If useful sampling remains, Python selects additional timestamps deterministically.
- If no useful sampling remains, unresolved suspicious evidence becomes a review candidate.
- `clear` and `context_only` assessments do not produce findings or candidates.

Findings and candidates must cite only the exact frames that support them. No start/end times or scene durations are generated in Pass 1.

### 8.2 Overlap and deferred ownership

There are no model-authored handoff observations in v3. Python assigns every frame to exactly one window before assessment.

- The current window assesses only frames it owns in its primary region.
- Frames belonging to the successor window may be supplied separately as context images when needed for temporal interpretation, but they are not assessment targets in the current window.
- The current window cannot create findings, candidates, or deferred observations for successor-owned frames.
- The successor window assesses those frames as primary-owned evidence.
- The final movie window has no successor-owned region.

This makes overlap a context/continuity mechanism, not shared evidence ownership. It also removes the ambiguity in which one window records suspicion and the next window independently labels the same frame clear. Only the owning window's assessment determines the frame's Pass 1 evidence state.

### 8.3 Derived result status

Python derives result status from the owning window's primary evidence and sampling state:

- `request_more`: internal orchestration state only; never model-authored.
- `complete`: no unresolved primary suspicious evidence remains.
- `uncertain`: unresolved primary suspicious evidence remains after sampling is exhausted or cannot usefully proceed.
The `defer` status is no longer needed for overlap handling: successor-owned frames are assessed by the successor, not emitted as observations by the preceding window. Result statuses describe only the owning window's primary evidence and sampling state.

## 9. Sampling policy

Sampling is a Python policy, not part of the model response.

For the initial migration, retain the current configured limits unless tests or a separate performance review justify changing them:

- Initial image budget: 12.
- Additional image budget: 4.
- Maximum additional request rounds: 2.

Python should:

1. Select suspicious primary-region frames from the validated assessment ledger.
2. Generate candidate timestamps near those frames using a documented deterministic policy.
3. Exclude timestamps already sampled and targets likely to decode to duplicate presentation frames.
4. Spread limited requests across distinct suspicious portions of the window rather than spending all requests around one cluster.
5. Enforce the total remaining image budget and request-round limit before extraction.
6. Validate the provider's returned frame count and timestamps.
7. Re-submit all accumulated frames in timestamp order for the next model assessment.

The model may explain why a frame is suspicious, but it does not choose request timestamps or control the decoder.

## 10. Validation and failure behavior

Validation remains strict. The redesign reduces what the model must produce; it does not relax what Python accepts.

A response must fail validation for:

- Invalid JSON or a non-object top-level value.
- Missing or unsupported top-level fields.
- Missing, duplicate, invalid, or malformed frame assessments.
- Invalid assessment values.
- Invalid category/subcategory combinations.
- Category/status contradictions.
- Empty or non-string reasons.
- Frame references that do not map to the exact submitted image list.

Python must not guess a category from a reason, invent a missing assessment, remap an invalid index, or silently discard valid suspicious evidence.

### Response repair policy

Permit exactly one narrowly bounded format-repair attempt when the initial response fails structural or schema validation. The repair request must include the original response and precise validation errors and instruct the model to correct formatting/schema only, preserving every existing frame index, assessment, category, subcategory, and reason verbatim wherever present. It must not ask the model to inspect the images again, reconsider visual judgments, add missing visual conclusions, or infer evidence.

A repair may correct JSON syntax, quoting, escaping, or field structure. It may restore a value only when that value is mechanically implied by existing content (for example, adding `category: null` to an existing `clear` assessment). It must not invent a missing assessment, infer a category for a `suspicious` or `qualifying` assessment, write a missing reason, change an existing judgment, or drop an assessment. Any repair that exceeds those limits is rejected. If the response cannot be repaired without semantic invention, the window fails safely and remains resumable. Preserve the raw response, validation error, repair prompt/response, semantic comparison, and final disposition in diagnostics.

## 11. Decisions and remaining design details

The following decisions were confirmed during design review:

1. **Confidence:** Omit numerical confidence. `suspicious` and `qualifying` are the meaningful evidence classes; do not preserve a misleading or uncalibrated confidence field in the result model.
2. **Overlap ownership:** Defer ownership. Every frame has one owning window. A successor-owned overlap frame may be supplied to the preceding window only as context, never as an assessment target or evidence output. The successor assesses it in its primary region.
3. **Suspicion resolution:** Suspicion is not sticky as a current decision. A later valid reassessment of the same owned frame replaces the current assessment; earlier assessments remain in the audit history. A later clear/context-only assessment can resolve prior suspicion.
4. **Format repair:** Permit one strictly format-only repair attempt with semantic preservation checks. Reject repairs that invent or alter visual judgments; fail safely and remain resumable if repair cannot succeed.
5. **Finding granularity:** Each qualifying frame produces its own finding. Python may deterministically group uninterrupted qualifying frame findings into an event later, preserving each exact frame/timestamp and without model-inferred scene boundaries.

These remaining schema choices are also settled:

6. **Out-of-range entries:** Apply only the two deterministic safeguards in section 5: discard a single terminal `N` record only when all `0..N-1` records are already present exactly once, or normalize a complete unambiguous `1..N` sequence. Reject all other malformed index sets.
7. **Category changes:** The latest valid assessment is authoritative for the current state of that frame; earlier values remain in the audit history. Python never merges categories.
8. **Reason length:** Maximum 300 characters. Overlong reasons fail validation and may use the single format-only repair attempt; Python must not truncate them silently.
9. **Ordering:** Require assessments in the same order as the submitted assessment targets. Do not silently reorder model output.

## 12. Milestone 1 regression-fixture plan

Before changing runtime code, build fixtures for the following contract and state cases.

### Schema and frame coverage

- Valid response for clear, context-only, suspicious, and qualifying frames.
- Missing top-level field, unsupported top-level field, malformed JSON, and non-object response.
- Missing assessment, duplicate index, negative index, boolean index, non-integer index, and out-of-range index.
- For 12 targets, accept a complete `0..11` response plus one terminal `12` record by discarding only the extra `12` with a warning; reject it if any valid index is missing or duplicated.
- For 12 targets, normalize a complete `1..12` sequence to `0..11`; reject mixed, partial, or duplicate variants.
- Reject other extra indices, including `13`, and reject ambiguous `0..10,12` coverage.
- Missing/empty reason, wrong field types, and reasons longer than 300 characters.
- Invalid assessment enum.
- Missing category for suspicious or qualifying.
- Non-null category on clear/context-only.
- Invalid category, invalid subcategory, and subcategory without category.
- Assessment order and exact coverage of the submitted frame list; reject reordered responses.

### Evidence history

- A later clear reassessment replaces the current suspicious state but preserves the earlier suspicious assessment in the audit history.
- A later context-only reassessment replaces the current suspicious state but preserves the earlier suspicious assessment in the audit history.
- A later qualifying assessment replaces the current suspicious state while preserving the earlier assessment in the audit history.
- A later assessment with a different category becomes current for that frame; prior category remains only in audit history.
- Reassessment does not change the frame's original timestamp, identity, or owning window; frames are reassessed only by their owner.
- Duplicate frame timestamps or reindexed batches cannot cause evidence to be attributed to the wrong image.

### Python-owned sampling

- Suspicious evidence triggers sampling when budget and rounds remain.
- No sampling occurs when no primary suspicious evidence exists.
- Budget exhaustion creates candidates without dropping suspicious evidence.
- Request-round exhaustion creates candidates without another model request.
- Requests never target already-sampled or duplicate-decode timestamps.
- Selection spreads requests across a cluster of suspicious timestamps.
- Provider count/range/duplicate failures remain strict and diagnosable.

### Ownership and derived results

- Primary qualifying frames become findings.
- Primary suspicious frames become candidates when unresolved.
- Successor-owned overlap frames are context-only inputs to the preceding window and are not assessed or emitted as evidence there.
- Successor-owned overlap frames are assessed by the successor as primary-region frames.
- No frame produces evidence from more than one owning window.
- No output invents temporal boundaries or merges evidence from unrelated frames.

### Failure and recovery

- Malformed model output is retained in diagnostics.
- A failed window remains resumable without losing completed windows or evidence artifacts.
- A format repair cannot silently alter existing assessment/category/reason semantics or invent missing visual judgments.
- One window cannot emit findings/candidates for frames owned by its successor.
- The parser never guesses categories or reassigns evidence to make a response pass.

## 13. Implementation boundary for Milestone 2

Implementation may begin after the remaining schema details in section 11 are resolved and the revised regression fixtures are agreed.

Milestone 2 should introduce the new validated assessment model and Python-owned orchestration behind focused tests. The current protocol should remain available until the replacement passes contract tests and a targeted runtime test. No full-movie Alien run is required to validate the contract design.

The Pass 1 review interface remains a false-positive elimination tool. EDL generation remains downstream of Pass 2 scene refinement and is outside this redesign.
