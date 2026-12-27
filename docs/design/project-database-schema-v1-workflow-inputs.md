# AEyes Project Database v1 — Workflow Input Semantics

**Branch:** `feature/project-database-foundation`  
**Status:** constraints are implemented in the project schema. Live workflow integration is pending.

## Workflow-specific frame-set purpose

Frame sets now have enforced workflow meaning at the point they are attached to a workflow:

- DSA requests require a sealed frame set whose purpose is `dsa_input`.
- Pass 1 model runs require a sealed frame set whose purpose is `pass1_window_input`.
- Pass 2 vision model runs require a sealed frame set whose purpose is `handoff_input`.

The existing source-revision and sealed-set constraints remain in force. This prevents a technically valid frame set from being attached to the wrong workflow simply because its frames happen to belong to the same movie.

## Validation

The repository project tests reject mismatched workflow purposes, enforce
source and sealed-set identity, and check exact invocation response coverage.
The [workflow compatibility report](project-database-v1-workflow-compatibility.md)
documents how each legacy input maps to the project layer, including
request-local image IDs and ordered context versus target evidence.
Live workflows continue to use their existing manifests.
