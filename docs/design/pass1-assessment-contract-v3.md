# Pass 1 Model Assessment Contract v3

**Status:** Finalized Milestone 1 design proposal; pending review; not implemented  
**Base branch:** `test/alien-630s-malformed-response-regressions`  
**Design branch:** `design/pass1-assessment-contract-v3`

## 1. Purpose

Replace the current model-authored decision protocol with a smaller contract in which the vision model reports what is visible in each supplied frame and Python owns all workflow, sampling, evidence, and window-ownership decisions.

The central rule is:

> The model interprets images. Python manages evidence and the analysis workflow.

This is the approved v3 design specification. The companion prompt document defines the v3 system and user prompt templates. Production runtime behavior, parser, and existing artifacts remain unchanged until the separately tested implementation milestone.

## 2. Problems in the current contract

The current model response combines two overlapping representations:

- `frame_assessments`: a classification and explanation for each supplied image.
- Decision-specific fields: `findings`, `candidates`, `requests`, and `observations`.

The model must keep these representations consistent while also selecting a workflow decision, choosing timestamps, respecting sampling limits, and observing primary/handoff ownership. The parser primarily validates the decision-specific fields, while the pipeline separately inspects frame assessments. The existing correction prompt adds another schema description and can ask for a decision that is no longer available at the current request round.

The v3 contract removes these duplicated responsibilities from the model response.

## 3. Responsibility boundary

### Vision model owns

- Inspecting supplied target and context images. Context images may help interpret temporal or visual context, but only assessment-target images receive frame records or category assessments.
- Interpreting the ordered sequence to clarify what is visible.
- Assessing each target frame independently for each supported content category.
- Returning zero or more positive/suspicious category assessments for each target frame.
- Giving a concise, frame- and category-specific explanation.
- Describing multiple subjects, instances, or applicable nudity details together in the reason when relevant.

The model does not return explicit negative assessments. An empty category-assessment list means the frame contains no plausible indication of any supported category.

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

Each assessment-target image must have exactly one corresponding frame record, in submitted-target order. Each record contains the exact opaque `frame_id` assigned by Python and a `category_assessments` array. Python identifies context images separately from assessment targets; the model may inspect context images to understand temporal or visual context, but only targets are assessed and receive frame records. Context images have no assessment `frame_id` in that turn. A frame ID identifies one specific submitted assessment-target image; it is not a timestamp, list position, or value the model may construct or modify. Python assigns IDs and maintains their mapping to the authoritative sampled-frame identity and timestamp.

A frame record with an empty `category_assessments` array is clear: there is no plausible indication of any supported category in that frame. The model does not emit explicit negative/clear entries. Each array entry represents one qualifying or suspicious category assessment.

Proposed example:

```json
{
  "frame_assessments": [
    { "frame_id": "F001", "category_assessments": [] },
    {
      "frame_id": "F002",
      "category_assessments": [
        {
          "category": "nudity",
          "assessment": "suspicious",
          "reason": "Possible exposed anatomy is partly obscured."
        }
      ]
    },
    {
      "frame_id": "F003",
      "category_assessments": [
        {
          "category": "violence",
          "assessment": "qualifying",
          "reason": "The head is visibly separated from the body."
        },
        {
          "category": "gore",
          "assessment": "qualifying",
          "reason": "Graphic blood release and exposed tissue are visible."
        }
      ]
    },
    {
      "frame_id": "F004",
      "category_assessments": [
        {
          "category": "nudity",
          "assessment": "qualifying",
          "reason": "Two subjects have exposed breasts, and one also has visible genitalia."
        }
      ]
    }
  ]
}
```

### 4.1 Category assessment values

Each category assessment has exactly three fields:

- `category`: one of `nudity`, `sexual_activity`, `violence`, or `gore`.
- `assessment`: either `qualifying` or `suspicious`.
- `reason`: a concise, frame- and category-specific explanation, maximum 300 characters.

`qualifying` means supported content is actually visible in this frame. `suspicious` means a plausible indication exists, but the frame is inconclusive. A suspicious category identifies what type of content is being investigated; it does not mean the content is confirmed.

### 4.2 Category cardinality and reason rules

- Every target frame has exactly one frame record.
- A frame may have zero, one, or multiple category assessments.
- Each supported category may appear at most once in a frame.
- Multiple subjects or instances within one category are described together in that category's reason; the model is not asked to enumerate or identify individual instances.
- If one or more instances clearly meet the taxonomy and other instances of the same category remain suspicious, `qualifying` takes precedence for that frame/category. The reason may describe both the qualifying instance and any additional unresolved instance(s). Use `suspicious` only when no instance of that category can be confirmed.
- All four categories have the same flat structure. The taxonomy retains its detailed definitions and distinctions as classification guidance, but it defines no subcategories and the model emits no subcategory identifiers.
- Categories are assessed independently. A frame may qualify for both violence and gore, or for both nudity and sexual activity. One category must not suppress or determine another.
- An empty `category_assessments` array means no plausible indication of any supported category.
- No negative assessment entries, frame-level status, frame-level category, frame-level reason, subcategory field, or numerical confidence field are emitted.
- No category may be inferred by Python from free-text reasoning.

The taxonomy's detailed content definitions and distinctions remain part of classification guidance, but there are no taxonomy subcategories. Numerical confidence is omitted because it would imply calibration that has not been demonstrated and add another failure point.

## 5. Frame identity and coverage invariants

For every model turn:

1. Python assigns a unique opaque string `frame_id` to each assessment-target image before submission. IDs are stable for that sampled-frame identity across reassessments and are not derived from timestamps or list positions.
2. Python supplies the ordered target IDs alongside the corresponding images. Context images are identified separately and are not assessment targets; they do not receive assessment records in that turn.
3. The model must echo each supplied target ID exactly as given. It must not create, alter, normalize, or infer IDs. IDs should be short, visually distinct strings (for example, `F001`) to reduce transcription mistakes.
4. Every assessment target must be represented exactly once, in the same order as the submitted target IDs.
5. Missing IDs, duplicate IDs, unknown IDs, malformed IDs, extra records, or reordered records are validation failures. No ID is shifted, normalized, substituted, or silently discarded.
6. Python resolves each accepted ID through its own manifest to the authoritative sampled-frame identity, timestamp, and owning window. The model never supplies or determines timestamps.

Because IDs are explicit opaque identifiers rather than numeric positions, there are no zero-based/one-based conventions, terminal-N exceptions, or off-by-one normalization safeguards. A response either covers the exact submitted target IDs in order or fails validation.

## 6. Temporal reasoning and frame-level evidence

The simplified prompt must retain the visual reasoning rules that are essential to detection quality:

- Interpret the ordered sequence as a whole only when temporal or visual context helps resolve ambiguity in a target image. Context may clarify what an image depicts; it cannot supply category evidence that is absent from that target.
- Assess every target frame independently and afresh for every category. Re-identify the visible subjects, setting, viewpoint, composition, and action in the current image rather than carrying forward a scene-level description or prior category result.
- A `qualifying` assessment requires the category's qualifying visual evidence to be present in that exact target frame. A `suspicious` assessment also requires a plausible visual indication in that exact frame; uncertainty in a neighboring frame is not enough.
- Each category reason must identify the specific visible feature, action, or ambiguity supporting that assessment in the current target frame. Do not use a reason that describes only the scene generally or relies on what was visible before or after it.
- Do not carry a category assessment forward because the scene, subject, action, or camera viewpoint continues. If the category's supporting visual evidence is no longer visible in a target frame, omit that category from that frame's `category_assessments`, even when the same subject and scene remain.
- Apply the same independence when evidence first appears: assess it in the frame where it is visible, and do not require it to persist into adjacent frames. Do not overlook a qualifying exposure or event solely because it is brief.
- Nearby target frames may help resolve what an ambiguous feature in the current frame represents, but they are not evidence for the current frame merely because they show the same scene, subject, or event.
- Content visible on a monitor, photograph, screen, or other in-frame display counts as content visible in the current target frame.
- A silhouette, shadow, reflection, texture, obstruction, or suggestive shape is not proof by itself. Suspicion must still be grounded in a plausible visual indication in the current frame.
- Do not infer start times, end times, durations, or scene continuity. Pass 1 records frame-level evidence; Pass 2 determines refined scene boundaries.

The existing category definitions and inclusion/exclusion rules remain the source for classification. This redesign is not intended to broaden or narrow the content taxonomy.

## 7. Evidence history across iterative turns

Every additional sampling turn resubmits accumulated evidence. Python maintains a durable ledger keyed by actual sampled-frame identity/timestamp, with complete frame-assessment history and model-turn provenance retained.

Evidence history is retained for auditability, but it does not make an assessment permanently sticky. A later valid assessment of the same frame replaces that frame's complete current category-assessment set. The prior frame record remains in the audit history, not as competing current evidence. A later empty `category_assessments` array therefore clears all current category assessments for that frame. A later frame record containing one category replaces the prior category set for that frame; categories omitted from the new record are no longer current. This whole-frame replacement rule makes the latest complete assessment authoritative while preserving prior turns for audit.

Within each frame record, each category may appear at most once. Python must never merge category assessments across turns or infer a category from reason text.

**Ownership rule:** each sampled frame has exactly one owning window, assigned by Python before model assessment. The owning window alone may turn that frame's current assessments into findings or review candidates. A frame in a window's handoff/overlap region is owned by the successor window, not the current window. The current window may receive such a frame as visual context, but it is not an assessment target for that window and cannot produce an observation, finding, or candidate from it. The successor assesses it as part of its primary region. This is deferred ownership, not sticky evidence.

## 8. Python-owned orchestration and derived outputs

The model response contains no workflow decision. Python derives the workflow from validated assessments and the current pipeline context.

### 8.1 Primary-region evidence

- Each primary-region `qualifying` frame/category assessment produces its own confirmed frame-level finding.
- Each unresolved primary-region `suspicious` frame/category assessment produces its own review candidate when sampling is exhausted or cannot usefully proceed; while useful sampling remains, it is eligible for additional sampling.
- If useful sampling remains, Python selects additional timestamps deterministically.
- If no useful sampling remains, unresolved suspicious evidence becomes a review candidate.
- Frames with an empty `category_assessments` array do not produce findings or candidates.

Findings and candidates must cite only the exact frames that support them. No start/end times or scene durations are generated in Pass 1.

### 8.2 Overlap and deferred ownership

There are no model-authored handoff observations in v3. Python assigns every frame to exactly one window before assessment.

- The current window assesses only frames it owns in its primary region.
- Frames belonging to the successor window may be supplied separately as context inputs when needed for temporal interpretation. The model may inspect them, but they are not assessment targets and receive no frame records or assessments in the current window.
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

The exact schema is:

- Top-level object: exactly `frame_assessments`.
- Each frame record: exactly `frame_id` and `category_assessments`.
- Each category assessment: exactly `category`, `assessment`, and `reason`.
- `frame_id`: nonempty string exactly matching one Python-supplied target ID.
- `category`: exactly one of `nudity`, `sexual_activity`, `violence`, or `gore`.
- `assessment`: exactly `qualifying` or `suspicious`.
- `reason`: nonempty string, maximum 300 characters.
- No category may occur more than once in a frame.
- Frame records must cover all target IDs exactly once and remain in submitted-target order, with no normalization or exceptions.
- An empty `category_assessments` array means no plausible indication of any supported category.
- No subcategory, frame-level status/category/reason, confidence, or explicit negative entries are allowed.

A response must fail validation for:

- Invalid JSON or a non-object top-level value.
- Missing or unsupported top-level fields.
- Missing, duplicate, unknown, malformed, extra, or reordered frame IDs/records.
- Missing or unsupported fields in a frame record or category assessment.
- Duplicate category entries within a frame.
- Invalid assessment values or categories.
- Empty or non-string reasons, or reasons longer than 300 characters.
- Frame IDs that do not map to the exact submitted image list.

Python must not guess a category from a reason, invent a missing frame/category assessment, remap an invalid frame ID, or silently discard valid suspicious evidence.

### Malformed-response policy

### Independent retry policy

A malformed or contract-invalid model response receives at most one independent re-analysis attempt. This is not a correction or repair request.

1. Preserve the first raw response and its precise parse/validation diagnostics.
2. Submit the exact same ordered assessment-target images, context images, frame IDs, system prompt, and user prompt again in a fresh model interaction. Do not include the first response, its validation errors, or any indication that the previous attempt failed.
3. Apply the identical strict parser and validator to the second response. Do not relax validation, normalize identifiers, infer missing assessments, or reconcile the two responses.
4. If the second response is valid, use it as the window's accepted assessment provisionally and set `manual_review_required` to true. The window must remain visibly flagged until a human reviews the accepted retry.
5. If the second response is also invalid, fail the window safely and leave it resumable. Do not make a third model attempt.

The retry applies only to parsing or contract-validation failures. Transport failures, timeouts, and infrastructure errors remain governed by their separate operational retry policies. A normal resume after a failed window is a new run-resumption operation, not an additional in-request model retry.

Persist both raw responses and both sets of diagnostics. Record these fields with the following semantics:

- `retry_triggered`: boolean; false when the first response is valid, true when the independent second request is made.
- `retry_succeeded`: present only when `retry_triggered` is true; true when the second response passes validation, false when it does not.
- `initial_error_class`: present when the first response fails parsing or contract validation and a retry is triggered.
- `retry_error_class`: present when the second response also fails parsing or contract validation; absent when the retry succeeds.
- `manual_review_required`: boolean; true for a valid second response, false otherwise.
- `manual_review_status`: present only when manual review is required, with one of `pending`, `approved`, or `rejected`.

Do not add `attempt_count`: with a single bounded retry it duplicates `retry_triggered` without adding information.

The error-class fields use stable machine-readable values derived from the parser/validator, not free-text model output or raw exception messages:

- `invalid_json`: response cannot be parsed as JSON.
- `invalid_top_level`: parsed JSON has an invalid top-level type or top-level field set.
- `frame_coverage`: target frame records are missing, duplicated, unknown, extra, or out of order.
- `invalid_frame_record`: a frame record has an invalid type, identifier, or field set.
- `invalid_category_assessment`: a category-assessment entry has an invalid shape, category, assessment value, or duplicate category.
- `invalid_reason`: a reason is missing, non-string, empty, or longer than 300 characters.
- `other_contract_validation`: a deterministic contract failure not covered above.

Keep the complete validator diagnostic alongside the classification so aggregation never replaces the information needed to investigate a specific failure.

## 11. Decisions and remaining design details

The following decisions were confirmed during design review:

1. **Confidence:** Omit numerical confidence. `suspicious` and `qualifying` are the meaningful evidence classes; do not preserve a misleading or uncalibrated confidence field in the result model.
2. **Overlap ownership:** Defer ownership. Every frame has one owning window. A successor-owned overlap frame may be supplied to the preceding window only as context, never as an assessment target or evidence output. The successor assesses it in its primary region.
3. **Suspicion resolution:** Suspicion is not sticky as a current decision. A later valid reassessment of the same owned frame replaces the current assessment; earlier assessments remain in the audit history. A later frame record with an empty category-assessment array can resolve prior suspicion.
4. **Malformed responses:** Permit one independent fresh analysis of the exact same evidence and prompt after a parse/contract-validation failure. Never tell the model about the failure or provide its previous response. Apply the same strict validator. A valid retry is provisionally accepted but requires manual review; a second invalid response fails the window and remains resumable. Preserve both responses and diagnostics.
5. **Finding granularity:** Each qualifying frame produces its own finding. Python may deterministically group uninterrupted qualifying frame findings into an event later, preserving each exact frame/timestamp and without model-inferred scene boundaries.

These remaining schema choices are also settled:

6. **Frame identity:** Use unique opaque frame IDs assigned by Python. Require exact one-to-one ID coverage in submitted order; reject missing, duplicate, unknown, malformed, extra, or reordered IDs.
7. **Category changes:** The latest valid assessment is authoritative for the current state of that frame; earlier values remain in the audit history. Python never merges categories.
8. **Reason length:** Maximum 300 characters. Overlong reasons fail validation; Python must not truncate them silently.
9. **Ordering:** Require frame records in the same order as the submitted assessment targets. Do not silently reorder model output.
10. **Nested assessments:** Each target frame has one frame record containing zero or more category assessments. No frame-level status, category, or reason is emitted; an empty category-assessment array means clear.
11. **Category uniqueness:** Each category appears at most once per frame. Multiple subjects or instances are summarized in one reason rather than emitted as repeated entries.
12. **Flat taxonomy:** No category has subcategories. The detailed definitions and distinctions remain in the four category definitions; for example, the same-sex mouth-to-mouth kissing rule remains within `sexual_activity`. The model response contains no subcategory field.
13. **Mixed instance assessments:** Within one frame/category, any confirmed qualifying instance takes precedence over suspicious instances of that same category. The assessment is `suspicious` only if no instance can be confirmed; the reason can describe the mixture.
14. **Finding/candidate granularity:** Each qualifying frame/category pair produces its own finding. Each unresolved suspicious frame/category pair produces its own review candidate. Multiple categories on one frame remain separate pairs.

## 12. Milestone 1 regression-fixture plan

Before changing runtime code, build fixtures for the following contract and state cases.

### Schema and frame coverage

- Valid response for frames with empty, single-entry, and multiple-entry category-assessment arrays.
- Missing top-level field, unsupported top-level field, malformed JSON, and non-object response.
- Assign unique opaque IDs to all 12 targets and accept an exact response containing each ID once in submitted order.
- Reject missing, duplicate, unknown, malformed, extra, and reordered IDs; verify that no ID is normalized or silently remapped.
- Missing/empty category reason, wrong field types, and reasons longer than 300 characters.
- Invalid assessment enum.
- Invalid category and repeated category entries within one frame.
- Assessment order and exact coverage of the submitted frame list; reject reordered responses.
- Valid empty category-assessment arrays representing clear frames.
- Multiple positive categories on one frame, including independent nudity/sexual-activity and violence/gore overlap.
- Multiple subjects or exposed body parts represented in one nudity assessment reason, without repeated category entries.
- A frame/category with one qualifying instance and another suspicious instance is assessed as qualifying, with both reflected in the reason.
- Separate frame/category pairs produce separate findings or review candidates, even when they share a frame.

### Evidence history

- A later empty category-assessment array replaces the current suspicious state but preserves the earlier suspicious assessment in the audit history.
- A later qualifying assessment replaces the current suspicious state while preserving the earlier assessment in the audit history.
- A later assessment with a different category becomes current for that frame; prior category remains only in audit history.
- Reassessment does not change the frame's original timestamp, identity, or owning window; frames are reassessed only by their owner.
- Duplicate frame timestamps, changed batch positions, or reassessments cannot cause evidence to be attributed to the wrong image because the Python manifest resolves each stable frame ID.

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
- Successor-owned overlap frames may be supplied as context inputs to the preceding window and may be inspected for context, but are not assessment targets, do not receive frame records, and are not emitted as evidence there.
- Successor-owned overlap frames are assessed by the successor as primary-region frames.
- No frame produces evidence from more than one owning window.
- No output invents temporal boundaries or merges evidence from unrelated frames.

### Failure and recovery

- A valid first response is accepted normally and does not trigger manual review solely because of retry policy.
- A malformed first response is retained with its parse/validation diagnostics.
- A parse/contract-validation failure triggers exactly one independent re-analysis using the identical prompt and evidence, without exposing the prior failure to the model.
- The second response is subjected to the same strict validation; no repair, normalization, guessing, merging, or reconciliation is permitted.
- A valid second response is provisionally accepted and flagged for manual review; an invalid second response fails the window and leaves it resumable.
- Tests verify that the retry uses identical prompt bytes, frame IDs, image order, and image content; the second request contains no first response or validation error; and no third request is made.
- Tests verify both responses and their separate validation diagnostics are persisted, retry metadata follows the field semantics above, and manual-review status transitions only from pending to approved or rejected.
- Transport failures and timeouts do not trigger this model-response retry policy.
- A failed window remains resumable without losing completed windows or evidence artifacts.
- One window cannot emit findings/candidates for frames owned by its successor.
- The parser never guesses categories, repairs model output, or reassigns evidence to make a response pass.

## 13. Implementation boundary for Milestone 2

Implementation may begin after the contract and companion v3 prompt templates are approved and the revised regression fixtures are agreed.

Milestone 2 should introduce the new validated assessment model, activate the v3 system/user prompts, and implement Python-owned orchestration behind focused tests. The production v2 prompt/parser pairing must remain intact until the v3 prompt and parser are switched together; do not deploy the v3 prompt against the v2 parser. The current protocol should remain available until the replacement passes contract tests and a targeted runtime test. The Pass 1 review interface remains a false-positive elimination tool. EDL generation remains downstream of Pass 2 scene refinement and is outside this redesign.
