# AEyes Project Database v1 — Coverage and Workflow Identity Review

**Branch:** `feature/project-database-foundation`  
**Status:** latest scratch prototype validation; repository integration remains pending.

## Correction to earlier review notes

An earlier note stated that completed frame coverage was already guarded by the prototype. A fresh inspection of the actual SQL found that this had not yet been implemented; the then-current test only checked that a resolving invocation belonged to the same model run. The claim was premature. The prototype has now been corrected and the tests exercise the full condition.

## Completed-coverage rule now encoded

A `run_frame_coverage` row may be marked `completed` only when:
- its resolving invocation belongs to the same model run;
- its frame belongs to that model run's sealed input frame set; and
- the invocation has an `invocation_frame` row for that exact frame with `processing_status='assessed'`.

The checks apply to both INSERT and UPDATE. A successful invocation without a recorded assessed outcome for a particular frame is not enough to establish coverage. This protects the Pass 1 interpretation that successful coverage with no positive finding is clear for the applicable scan scope; it also prevents incomplete DSA frame processing from being represented as completed.

## Additional workflow identity protections

- Range-selection origin/source identity cannot be retargeted after creation; its lifecycle status can still change.
- Review-scope definitions are immutable.
- Model-run workflow/source/request/frame-set/target/profile/model/configuration identity is immutable; lifecycle status and completion time remain updateable.
- DSA request identity and Pass 1 scan identity are immutable while their lifecycle status remains updateable.
- Coverage resolution ownership and frame-set membership are revalidated on update.

## Latest isolated test result

**23 focused pytest tests pass** against the scratch prototype. The suite includes explicit completed-coverage INSERT and UPDATE rejection until the exact invocation frame is marked assessed, same-run resolver ownership on INSERT and UPDATE, Handoff acquisition consistency, Block Builder decision membership, Pass 2 boundary task identity, and cut interval boundary-type/order checks.

These are scratch-prototype tests only. They are not repository tests and do not constitute a full AEyes test-suite run.

## Remaining risks before repository integration

- Add a cycle-prevention check or mandatory verifier for reconstruction dependency graphs.
- Add tests for taxonomy hierarchy and all optional taxonomy associations, including review scopes.
- Verify lifecycle transitions are constrained (not just individual row identity), especially project operations, workflow records, and model invocations.
- Add wheel/sdist package-data checks because `schema.sql` is loaded as an importlib resource.
- Add tests for frame-set/Handoff hash calculation and verification. The database can check stored counts but cannot independently trust a caller-supplied digest without application recomputation.
