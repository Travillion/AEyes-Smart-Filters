# AEyes Project Database v1 — Integrity Review Notes

**Branch:** `feature/project-database-foundation`  
**Status:** findings validated in the isolated SQLite prototype; source integration remains pending.

## Review progression

The initial design prototype was expanded through successive adversarial reviews. The current scratch implementation has 42 tables, 121 triggers, 16 indexes, and 38 focused passing pytest cases. These results are not repository test results.

## Additional integrity guards

### Exact model input provenance
- Each processed `invocation_frame` pins the exact `frame_acquisition` used.
- The acquisition must belong to the same canonical frame and source revision as the model run.
- Processed statuses other than execution failure require an acquired image.
- A `model_assessment` can only attach to an invocation frame marked assessed.

### Coverage
- Completed coverage must reference the exact frame in an invocation belonging to the same model run.
- The invocation frame must be assessed, not merely attempted or returned by a nominally successful invocation.
- The frame must belong to the model run's sealed input frame set.
- INSERT and UPDATE paths are guarded, including attempts to promote unresolved coverage to completed.

### Handoff
- Handoff membership is unique per canonical frame.
- Its acquisition must identify that exact frame.
- Range provenance must refer to an entry in the selected immutable range revision.
- The associated frame must fall within the inclusive range endpoints on the same stream.
- Every analysis-origin frame requires range provenance before the Handoff can become ready.
- Every selected range must contribute at least one frame before readiness.
- Ready Handoff membership and provenance are immutable.

### Pass 2 and Block Builder
- Boundary task frame identities are pinned to the Handoff.
- Block Builder decisions may only refer to frames in their exact Handoff.
- Boundary results must come from the vision model run linked to the same Pass 2 run.
- Cut interval start/end results must belong to the same Pass 2 run and have the correct boundary types.
- Cut intervals are positive-duration, half-open intervals and immutable.

### Artifact reconstruction
- Artifact dependency insertion is checked for cycles using a recursive query.
- Dependency edges and reconstruction recipes are immutable.

### Source identity and location
- The active source revision must be verified and belong to the same project.
- A source revision can supersede only an earlier revision in the same project.
- At most one current location exists per source revision; current location requires a verified source.
- Video stream average-rate numerator/denominator must be both absent or both positive.

### Initialization safety
- Initialization rejects an active caller transaction to avoid committing unrelated work through `executescript()`.
- It rejects databases containing existing schema objects.
- Foreign keys are enabled explicitly.
- Schema creation and migration-row insertion are wrapped in an explicit transaction with rollback on failure.

## Validation

The latest isolated test suite reports **38 passed**. It includes positive and negative cases for the safeguards above, plus an on-disk database test using a path containing spaces, reopen, SQLite integrity check, and foreign-key check.

A scratch wheel build/install test also confirms the SQL resource can be included as package data and loaded after installation.

Environment limitations:
- Python 3.13.5 and SQLite 3.46.1;
- not yet tested on Windows/Python 3.12.2;
- full repository pytest suite not run against the prototype;
- lint did not complete.

## Remaining review work

- Define exact lifecycle transition graphs for operation/request/scan/model-run/Pass 2 status fields.
- Decide model-run completion coverage policy, including intentional skips and unsupported frames.
- Finalize source fingerprint and relocation verification policy.
- Implement read-only project verification for stored hashes, external artifact integrity, and reconstruction readiness.
- Integrate the scratch schema/package/tests into the repository and run the full suite before any workflow migration.
