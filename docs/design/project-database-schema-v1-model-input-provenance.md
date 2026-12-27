# AEyes Project Database v1 — Exact Model Input Provenance

**Branch:** `feature/project-database-foundation`  
**Status:** validated in isolated SQLite prototype; repository source integration remains pending.

## Invocation-to-acquisition linkage

A canonical frame can have multiple acquisition attempts. Merely storing the canonical frame ID on an invocation therefore does not identify which decoded/normalized image was actually supplied to the model.

The prototype now adds `acquisition_id` to `invocation_frame`. This records the exact acquisition used for each frame in each model invocation.

Database rules:
- A processed invocation frame must reference an acquisition.
- The acquisition must belong to the same canonical frame and the same source revision as the model run.
- For assessed, missing-result, or invalid-result outcomes, the referenced acquisition must have succeeded.
- An execution-failed outcome may omit the acquisition when acquisition never completed.
- A model assessment can only be attached to an invocation frame whose processing status is `assessed`.

This preserves the distinction between canonical frame identity, individual decode/acquisition attempts, and the actual image supplied in a particular model invocation.

## Validation

The isolated suite now passes **34 tests**. A new test verifies that an invocation cannot reference an acquisition for a different frame, cannot mark a processed frame without an acquisition reference, and cannot attach a model assessment to a frame recorded as missing from the model response.

This remains scratch-only validation; repository runtime code and existing workflows have not been modified.
