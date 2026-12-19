# AEyes Project Database v1 — Workflow Input Semantics

**Branch:** `feature/project-database-foundation`  
**Status:** isolated prototype validated; repository source integration remains pending.

## Workflow-specific frame-set purpose

Frame sets now have enforced workflow meaning at the point they are attached to a workflow:

- DSA requests require a sealed frame set whose purpose is `dsa_input`.
- Pass 1 model runs require a sealed frame set whose purpose is `pass1_window_input`.
- Pass 2 vision model runs require a sealed frame set whose purpose is `handoff_input`.

The existing source-revision and sealed-set constraints remain in force. This prevents a technically valid frame set from being attached to the wrong workflow simply because its frames happen to belong to the same movie.

## Validation

Two new negative tests verify that DSA cannot consume a Pass 1 window set and Pass 1 cannot consume a DSA input set. The isolated prototype suite now passes **38 tests**. The broader test suite also covers subsequent provenance, Handoff, Pass 2, artifact, and source-integrity safeguards.

This remains scratch-only validation. No repository runtime code or existing workflow persistence has been modified.
