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
- Findings, review candidates, and deferred observations.
- Final Pass 1 decision/status and persisted artifacts.

The model is not asked to return a decision, sampling request, finding, candidate, observation, start time, end time, or duration.

## 4. Proposed v3 response shape

The response contains exactly one top-level field: `frame_assessments`.

Each supplied image must have exactly one corresponding assessment, in submitted-image order. The index is zero-based and refers to the image position in the current submitted batch—not a movie timestamp or an index from a previous model turn.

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

**Open schema detail:** the current `FrameFinding` result requires a confidence value, but the proposed minimal frame assessment does not include one. See section 11.

## 5. Frame coverage and indexing invariants

For every model turn:

1. The model receives an ordered list of images.
2. `frame_index` refers only to that exact list.
3. Every supplied image must be represented exactly once.
4. Missing indices, duplicate indices, invalid indices, and malformed assessment records are validation failures.
5. An extra out-of-range assessment must never shift, replace, or conceal a valid frame assessment.

The current implementation tolerates some extra out-of-range entries when all real frames are covered. Whether v3 should reject all extras or preserve that narrowly bounded tolerance is an explicit compatibility decision, not something to change incidentally.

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

Every additional sampling turn resubmits the accumulated evidence. Python maintains a durable ledger keyed by the actual sampled-frame identity/timestamp, with the assessment history and model-turn provenance retained.

Proposed safety invariant, consistent with existing regression behavior:

- A suspicious assessment from an earlier turn is not silently erased because a later response labels that same frame `clear` or `context_only`.
- New evidence may strengthen an unresolved assessment to qualifying.
- An earlier suspicious assessment remains available for review unless an explicit, separately specified resolution rule is approved and tested.
- A qualifying assessment must not erase unrelated suspicious evidence on other frames.
- The ledger must preserve the exact frame and timestamp that generated each assessment.

This deliberately preserves the existing test expectation that suspicious evidence from the first round survives a later clear reassessment. It prevents a later model response from accidentally making unresolved evidence disappear.

**Open behavior detail:** define how to reconcile a prior suspicious category with a later qualifying assessment of a different category on the same frame. The safe default is to preserve the original suspicious record and retain the new qualifying assessment separately until an explicit reconciliation rule is defined.

## 8. Python-owned orchestration and derived outputs

The model response contains no workflow decision. Python derives the workflow from validated assessments and the current pipeline context.

### 8.1 Primary-region evidence

- Each primary-region `qualifying` assessment is eligible to produce a confirmed frame-level finding.
- Each primary-region `suspicious` assessment remains unresolved and is eligible for additional sampling.
- If useful sampling remains, Python selects additional timestamps deterministically.
- If no useful sampling remains, unresolved suspicious evidence becomes a review candidate.
- `clear` and `context_only` assessments do not produce findings or candidates.

Findings and candidates must cite only the exact frames that support them. No start/end times or scene durations are generated in Pass 1.

### 8.2 Handoff evidence

For a window with a successor:

- A `qualifying` or `suspicious` assessment on a handoff-owned frame becomes a deferred observation for the successor window.
- Handoff observations retain the category when known and the frame-specific reason.
- `clear` and `context_only` frames never become observations merely to describe or account for the overlap.
- Handoff evidence is never promoted to a primary-region finding or candidate by the current window.
- The final movie window has no handoff region.

Primary findings/candidates and handoff observations may coexist in one window result. They are independent outputs, not mutually exclusive model decisions.

### 8.3 Derived result status

The existing result concepts can remain as Python-derived statuses for compatibility:

- `request_more`: internal orchestration state only; never model-authored.
- `complete`: no unresolved primary suspicious evidence remains.
- `uncertain`: unresolved primary suspicious evidence remains after sampling is exhausted or cannot usefully proceed.
- `defer`: at least one relevant handoff observation exists; primary findings and candidates may also be retained.

The implementation should avoid treating these result labels as mutually exclusive evidence buckets. In particular, a deferred window can also contain primary findings and unresolved candidates.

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

The current correction path asks the vision model to reconstruct a full decision-specific response. That mechanism should not be carried forward unchanged.

A schema-only repair, if retained, must not be allowed to reinterpret images or change visual conclusions. The raw response, validation error, repair response, and final disposition must remain available in diagnostics. Whether to permit one narrowly bounded format-repair attempt or fail the window safely is an open decision for Milestone 1 review.

## 11. Explicit design decisions still requiring approval

These are the remaining questions before implementation begins:

1. **Confidence:** Should qualifying frame assessments carry a model confidence value to preserve the current `FrameFinding.confidence` field, or should the result model be revised so AEyes does not imply calibration the model cannot reliably provide?
2. **Out-of-range entries:** Should v3 reject every extra assessment index, or preserve the current tolerance for extra entries when all supplied frames are still covered exactly once?
3. **Suspicion resolution:** Confirm the sticky-suspicion rule: a later clear/context-only reassessment does not erase an earlier suspicious record. Define only the narrow conditions, if any, under which a suspicious record can be explicitly resolved.
4. **Category changes:** Define how to reconcile a suspicious assessment and a later qualifying assessment with different categories on the same sampled frame.
5. **Format repair:** Choose between one strictly format-only repair attempt with semantic preservation checks, or fail-safe rejection and resumable retry.
6. **Finding aggregation:** Decide whether each qualifying frame initially creates its own finding, or whether Python groups compatible frame assessments into one frame-level finding record. Any grouping must preserve the exact supporting frames and must not infer scene boundaries.
7. **Reason length:** Set a modest maximum reason length to limit response bloat without stripping useful visual detail.
8. **Ordering:** Require the model to return assessments in input order as well as requiring exact index coverage, or accept any order and normalize in Python. Input order is preferred because it is easier for models and validators to inspect.

## 12. Milestone 1 regression-fixture plan

Before changing runtime code, build fixtures for the following contract and state cases.

### Schema and frame coverage

- Valid response for clear, context-only, suspicious, and qualifying frames.
- Missing top-level field, unsupported top-level field, malformed JSON, and non-object response.
- Missing assessment, duplicate index, negative index, boolean index, non-integer index, and out-of-range index.
- Missing/empty reason and wrong field types.
- Invalid assessment enum.
- Missing category for suspicious or qualifying.
- Non-null category on clear/context-only.
- Invalid category, invalid subcategory, and subcategory without category.
- Assessment order and exact coverage of the submitted frame list.

### Evidence history

- Suspicious evidence survives a later clear reassessment.
- Suspicious evidence survives a later context-only reassessment.
- New qualifying evidence is retained without losing unrelated suspicious evidence.
- A suspicious frame can be reassessed with new context without changing its original timestamp or identity.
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
- Handoff qualifying and suspicious frames become observations.
- Clear/context-only handoff frames create no observations.
- Primary findings/candidates coexist with handoff observations.
- Final window cannot produce handoff observations.
- No output invents temporal boundaries or merges evidence from unrelated frames.

### Failure and recovery

- Malformed model output is retained in diagnostics.
- A failed window remains resumable without losing completed windows or evidence artifacts.
- A format repair cannot silently alter assessment/category/reason semantics if repair is retained.
- The parser never guesses categories or reassigns evidence to make a response pass.

## 13. Implementation boundary for Milestone 2

Only after the decisions in section 11 are reviewed should implementation begin.

Milestone 2 should introduce the new validated assessment model and Python-owned orchestration behind focused tests. The current protocol should remain available until the replacement passes contract tests and a targeted runtime test. No full-movie Alien run is required to validate the contract design.

The Pass 1 review interface remains a false-positive elimination tool. EDL generation remains downstream of Pass 2 scene refinement and is outside this redesign.
