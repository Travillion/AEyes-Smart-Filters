# AEyes Project Database v1 — Verification and Reconstruction Contract (Draft)

**Branch:** `feature/project-database-foundation`  
**Status:** design draft based on the current schema prototype; not implemented.

## Operating principles

- `verify` is read-only. It reports defects and never repairs or deletes records.
- `report` summarizes project identity, source verification, workflows, review, Handoff, Pass 2, artifacts, and rebuildability.
- `rebuild` is an explicit operation. It creates new artifacts from recorded recipes and never silently overwrites historical outputs.
- `export` writes selected deliverables (for example EDL and reports) from authoritative project records.
- Missing media assets do not erase historical model results, human assessments, editorial decisions, or cut-boundary provenance.

## Verification layers

### 1. Database integrity
- Confirm the supported schema version and migration history.
- Run `PRAGMA integrity_check` and `PRAGMA foreign_key_check`.
- Confirm required SQLite pragmas and required tables/indexes/triggers.
- Detect unknown or partially initialized schema objects.

### 2. Source integrity
- Verify the active source revision belongs to the project.
- Recompute file size and configured fingerprint from an available source location.
- Treat modification time as a hint, not source identity.
- Distinguish verified, missing, and mismatched source revisions.
- Never reuse canonical frame identities or analysis results for a mismatched source revision.

### 3. Logical collection integrity
- Recompute ordered frame-set membership digests and compare member counts.
- Recompute Handoff membership and provenance digests.
- Verify every analysis-origin Handoff frame has selected-range provenance.
- Verify every selected range contributes frames.
- Verify finalized Block Builder decisions cover every Handoff frame.
- Verify Pass 2's stored Handoff and Block Builder hashes match the exact referenced revisions.

### 4. Artifact integrity
- Resolve artifact paths relative to the managed asset root.
- Reject absolute paths, traversal, and symlink escapes outside the managed root.
- Check existence, file size, and SHA-256 where available.
- Report missing, corrupt, obsolete, staging, and available artifacts distinctly.
- Never delete a database record merely because its file is missing.

### 5. Reconstruction integrity
- Confirm dependency graph acyclicity.
- Check that all required inputs for a recipe are available and verified.
- Report recipes that are structurally valid but currently unrebuildable.
- Preserve software/model/configuration versions used to produce each artifact.
- Record rebuild attempts as new project operations and outputs as new artifacts.

### 6. Recovery integrity
- Identify operations left in running/verifying/committing states after interruption.
- Compare staged outputs with expected artifact metadata before reconciliation.
- Reconcile only when the operation's inputs, outputs, and checksums establish a safe outcome.
- Leave ambiguous operations unresolved for explicit user review; never guess whether a partial output is valid.

## Deterministic digest convention — proposed

Use a versioned canonical JSON encoding:
- UTF-8;
- object keys sorted lexicographically;
- compact separators (no insignificant whitespace);
- no floating-point values;
- integer timestamps/PTS and explicit nulls;
- arrays sorted by their defined sequence number before serialization;
- SHA-256 over the resulting bytes.

Each digest payload starts with a distinct schema/version marker, such as `aeyes-frame-set-v1`, `aeyes-range-selection-v1`, `aeyes-handoff-v1`, or `aeyes-block-builder-v1`. This makes future canonicalization changes explicit rather than silently changing the meaning of an existing hash.

### Frame-set digest payload

Include project ID, source revision ID, purpose, and ordered members. Each member is represented by sequence number and canonical frame identity (stream ID plus signed PTS), not by a transient decoded image.

### Range-selection revision digest payload

Include project/source identity, ordered inclusive start/end canonical frame identities, and the requested padding configuration. Actual acquired padding frames are represented by the Handoff, not folded into the range-selection digest.

### Handoff digest payload

Include project/source identity, range-selection revision digest, and ordered Handoff frames. Each frame includes canonical identity, origin type, and the ordered range-entry associations that explain why it is present.

### Block Builder revision digest payload

Include Handoff digest and one editorial CUT/KEEP decision per Handoff frame, ordered by Handoff sequence. Include decision source and any content-bearing editorial note only if notes are intended to affect the revision's identity; this choice should be finalized before implementation.

## Report severity

- **Error:** database corruption, invalid ownership, source mismatch, broken required references, invalid digest, or impossible reconstruction relationship.
- **Warning:** missing/corrupt external asset, interrupted operation, unverified source location, or recipe with unavailable inputs.
- **Information:** optional artifact absent, disposable output expired, or a workflow has not yet been run.

## Open implementation decisions

- Whether source fingerprint verification is fast sampled hash only, full SHA-256, or both selectable modes.
- Whether artifact verification always hashes large files or uses size/mtime first with configurable deep verification.
- Whether project reports are generated as JSON, Markdown, or both.
- Whether a repair/reconcile command is allowed to update availability/status metadata, distinct from the read-only verifier.
- Whether editorial notes participate in Block Builder revision hashes.
