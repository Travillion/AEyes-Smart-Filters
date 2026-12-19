# AEyes Project Database v1 — Assessment and Review Cardinality

**Branch:** `feature/project-database-foundation`  
**Status:** validated in the isolated SQLite prototype; repository integration remains pending.

## Model assessment cardinality

The database now enforces:
- At most one DSA Boolean assessment for a given invocation/frame pair.
- At most one Pass 1 finding for a given invocation/frame/category/subcategory tuple.
- DSA's Boolean conclusion remains distinct from Pass 1's positive category findings; the two are not coerced into a common meaning.

The Pass 1 uniqueness key treats a missing subcategory as an explicit empty value so SQLite's normal NULL uniqueness behavior cannot allow duplicate category-level findings.

## Human review cardinality

A frame/review-scope pair has one root human assessment. Corrections remain append-only successors, and the existing supersession rule still requires that a correction point to the current assessment for the same frame and scope.

This encodes the current single-reviewer design. If multi-reviewer workflows are introduced later, the schema will need a reviewer identity and the root/successor uniqueness rules will need to be scoped by reviewer or review stream.

## Tests

The existing 24-test scratch suite now additionally checks duplicate DSA Boolean assessment rejection and duplicate human review roots. All 24 tests pass.

No repository source files or existing workflow persistence have been changed.
