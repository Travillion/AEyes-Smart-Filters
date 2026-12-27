# AEyes Project Database v1 — Handoff Range Provenance Review

**Branch:** `feature/project-database-foundation`  
**Status:** scratch prototype validated; repository source integration is still pending.

## Selected-range provenance

The Handoff now verifies more than foreign-key membership:

- Each frame-to-range association must point to an entry in the exact range-selection revision pinned by the Handoff.
- The associated frame must use the same video stream as the selected range endpoints.
- Its signed PTS must fall inclusively between the selected start and end PTS.
- Before a Handoff can transition from `preparing` to `ready`, every `analysis` frame must have at least one selected-range association.
- Every range entry in the selected range revision must contribute at least one Handoff frame.
- Padding and gap-fill frames remain distinct origins and do not need to masquerade as analysis-selected frames.

The frame-to-range check is enforced on both INSERT and UPDATE. The final provenance completeness check is enforced when sealing the Handoff.

## Test result

The isolated SQLite suite now passes **26 tests**. Two new tests verify that an out-of-range frame cannot be associated with a selected range and that an analysis-origin frame cannot be sealed into a ready Handoff without range provenance.

This is scratch-only validation. The SQL, Python package, and tests have not yet been committed as repository source.
