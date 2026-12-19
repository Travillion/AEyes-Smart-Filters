# AEyes Project Database v1 — Integrity Review Notes

**Branch:** `feature/project-database-foundation`  
**Status:** review findings validated in the isolated SQLite prototype; not yet integrated into repository source.

## Additional guards added to the prototype

1. Completed frame coverage must reference the same frame in an `invocation_frame` row whose `processing_status` is `assessed`. An invocation's overall success is not sufficient.
2. The completed-coverage condition is enforced on both INSERT and UPDATE, so unresolved coverage cannot be promoted to completed for a missing/invalid frame.
3. Coverage's resolving invocation must belong to the same model run on both INSERT and UPDATE.
4. Coverage's frame must remain within the model run's sealed input frame set on both INSERT and UPDATE.
5. Model-run workflow scope is revalidated on UPDATE, preventing a valid DSA run from being retargeted to a different request/revision.
6. Pass 2 run input identity/hashes, Pass 2 boundary task identity, Handoff source/selection provenance, range-selection origin, and Block Builder decision frame membership receive update-time protection.

## Validation

The isolated prototype still passes all 17 focused pytest tests after these changes. The coverage test now checks both invalid insertion and invalid status promotion; the DSA run test checks that workflow scope cannot be changed after creation.

These results are not repository test results. The SQL, Python package, and tests remain in the scratch prototype pending repository integration. Existing workflow persistence has not been changed.

## Remaining review targets

- Exercise Handoff range provenance and acquisition ownership with focused tests.
- Exercise Pass 2 boundary task/result ownership and cut-interval ordering.
- Review remaining mutable lifecycle tables for insert-only invariants that need update-side equivalents.
- Add project verification for asset hashes, frame-set/Handoff membership hashes, and reconstruction dependency cycles.
