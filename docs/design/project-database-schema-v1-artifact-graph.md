# AEyes Project Database v1 — Artifact Graph Review

**Branch:** `feature/project-database-foundation`  
**Status:** validated in isolated SQLite prototype; repository integration remains pending.

## Reconstruction dependency integrity

The schema now rejects a reconstruction dependency that would create a cycle. Each recipe declares one output artifact and zero or more input artifacts. On insertion of a dependency edge, a recursive query walks the existing output-to-input graph and rejects the edge if the recipe output is already reachable from the proposed input.

The database also treats reconstruction recipes and dependency edges as immutable provenance. Correcting a recipe should create a new recipe/output artifact rather than silently rewriting the history used to produce an existing artifact.

This prevents circular rebuild instructions such as:
- recipe A produces artifact A using artifact B;
- recipe B produces artifact B using artifact A.

## Test

A focused test creates two artifacts and two recipes, accepts the first dependency edge, then verifies that the reciprocal edge is rejected as a cycle.

The full isolated prototype suite now passes **24 tests**. This remains scratch-only validation, not repository test execution.

## Project verifier still required

Database triggers protect relationship integrity, but the project verifier still needs to:
- recompute and compare artifact SHA-256 values;
- detect missing, truncated, or corrupt files;
- verify frame-set and Handoff membership counts and hashes against ordered membership;
- verify that recipe inputs are available before attempting reconstruction;
- report unavailable dependencies without deleting historical records;
- validate managed relative paths and prevent traversal outside the project asset root.

The database should preserve the recipe and dependency graph even when some assets are missing. Missing files affect rebuildability, not the validity of historical analysis records.
