# AEyes Project Database v1 — Autonomous Integrity Review Update

**Branch:** `feature/project-database-foundation`  
**Status:** scratch prototype advanced; repository source integration still pending  
**Scope:** additive review of the v1 schema prototype. No existing DSA, Pass 1, Block Builder, or Pass 2 workflow files have been changed.

## Additional integrity work

The prototype now includes update-side validation for mutable draft records. This closes cases where an INSERT trigger was correct but a later UPDATE could bypass the same ownership rule.

- Handoff frame updates revalidate source-revision membership and ensure any selected acquisition actually acquired that exact frame.
- Handoff range-provenance updates revalidate that the range entry belongs to the Handoff's selected range revision.
- Pass 2 boundary task identity fields cannot be retargeted after creation; the allowed range and lifecycle status remain the mutable task fields.
- Pass 2 boundary task frame references are checked against the exact Handoff on insert and update.
- Block Builder decision updates revalidate that the decision still belongs to a frame in the revision's Handoff.
- Earlier update-side guards remain in place for model-run workflow scope, Pass 2 input identity, coverage resolution, and other provenance relationships.

## Focused prototype tests

The isolated prototype now passes **21 tests**:

- The original 17 schema tests.
- Completed coverage cannot be asserted for a frame whose invocation outcome is missing or invalid.
- A Handoff acquisition cannot be swapped to an acquisition for a different frame during preparation.
- A Pass 2 boundary task cannot be retargeted to another frame.
- A Block Builder decision cannot be moved to a frame outside its Handoff.
- A Pass 2 cut interval must reference a start result from a start task and an end result from an end task; zero-length intervals are rejected.

All 21 tests ran against the isolated scratch package, not the repository test suite. SQLite schema parsing and foreign-key validation also pass in that scratch environment.

## Packaging finding

The repository uses setuptools package discovery from `src`. The SQL migration will be loaded through `importlib.resources`, so the eventual repository integration must explicitly include `schema.sql` as package data (for example, `[tool.setuptools.package-data]` with `aeyes.project = ["schema.sql"]`). A source-tree test alone would not prove that an installed wheel contains the schema resource. Add a wheel/sdist inspection or installed-package smoke test before calling initialization complete.

## Still not repository-integrated

The following remain only in the isolated prototype:
- `src/aeyes/project/schema.sql`
- `src/aeyes/project/database.py`
- `src/aeyes/project/__init__.py`
- `tests/test_project_schema.py`

No production code, CLI commands, or existing workflow persistence has been modified. Do not migrate current DSA/Pass 1 artifacts as part of this schema foundation change.

## Remaining autonomous work

1. Continue reviewing all mutable tables for update/delete paths that could bypass insert-time ownership constraints.
2. Add test coverage for taxonomy hierarchy, range-selection revision immutability, Handoff provenance cardinality, Pass 2 model invocation ownership, and artifact dependency cycles.
3. Add project verification routines for stored membership hashes/counts and external artifact availability/integrity.
4. Integrate the reviewed schema/package/tests into the feature branch only after the source and package-resource checks are complete.
5. Run focused repository tests, then the full repository suite. Report clearly which tests ran in which environment.
