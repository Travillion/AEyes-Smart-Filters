# AEyes Project Database v1 — Verifier Implementation Contract

**Status:** read-only verifier and CLI adapter are implemented and runtime-tested; remaining contract gaps are listed below. Verification does not mutate project state.
**Scope:** define stable behavior for project verification and the services it will call. This supplements the canonical hash and lifecycle proposals; it does not change schema v1.

## 1. Contract

Verification is observational and read-only. It must not:
- update source-location verification state;
- mark operations interrupted or completed;
- repair hashes or counts;
- delete staging files or artifacts;
- rewrite recipes, workflow records, or migration history.

A finding is a report about persisted state, not an implicit repair request. Any future reconciliation or rebuild command must be a separate, explicit operation with its own durable history.

The verifier should expose a Python API first. CLI and report formatting should be thin adapters over the same verification result.

## 2. Verification profiles

Use two explicit profiles rather than making a default command unexpectedly hash every large file.

### Standard (default)
- SQLite integrity and foreign-key checks.
- Schema/migration compatibility and required-object checks.
- All database-resident semantic counts, ownership relationships, and canonical hashes.
- Source existence, readability, size, and sampled fingerprint when the source is available.
- Artifact path containment, existence, regular-file type, and recorded byte length.
- Reconstruction dependency graph and recipe-input availability.
- Lifecycle and coverage consistency.

### Deep
Performs all standard checks and additionally:
- Full SHA-256 of each available artifact whose digest is recorded.
- Full source SHA-256 when a full digest is recorded or the user explicitly requests it.
- Optional re-decode/reacquisition checks only when explicitly requested; these are not ordinary verification because they are expensive and may depend on decoder versions.

The report must identify the profile and state which checks were skipped. A skipped deep check is not a pass.

A future selective mode may target named artifacts or a source revision, but it should reuse the same finding model.

## 3. Finding model and stable codes

Each finding should contain:
- stable machine-readable code;
- severity: error, warning, or info;
- subject type and stable subject ID;
- concise human-readable message;
- optional expected/actual values;
- whether the finding is profile-dependent;
- optional remediation command or instruction, without executing it.

Recommended interpretation:
- **Error:** internally contradictory database state, invalid semantic hash, source mismatch, unsafe artifact path, broken required dependency, or impossible completed-workflow state.
- **Warning:** source or artifact unavailable, sampled-only identity assurance, stale/incomplete operation, missing optional evidence, or a deep check not performed.
- **Info:** optional artifact absent by policy, workflow not started, or a valid historical record whose external media is no longer retained.

Findings should be sorted deterministically by severity, subject type, subject ID, then code. This makes JSON reports diffable and testable.

## 4. Source verification

A source path is a locator, not identity. For each candidate current location:
1. Open the file and capture stable file metadata from the open handle where the platform supports it.
2. Compare its size with the immutable source revision size.
3. Recompute the configured sampled fingerprint from that same handle.
4. Re-check handle metadata after sampling; abort the check if the file changed during the read.
5. Compare the result with the stored fingerprint.

Classify outcomes distinctly:
- verified_sampled: size and sampled fingerprint match.
- verified_full: full SHA-256 matches a stored full digest.
- missing: location is unavailable or file does not exist.
- unreadable: access or I/O failure prevents verification.
- mismatch: readable candidate differs in size or fingerprint/digest.
- unstable: file identity/size changed during verification.

A sampled match is useful relocation evidence but is not proof of byte-for-byte equality. If a full digest exists, a sampled match must not override a full-digest mismatch. A mismatch must never silently create a new source revision or retarget existing records.

Do not mutate source-location status during verification. Report the observation; a separate explicit source-location confirmation operation may record it.

## 5. Artifact path safety and verification

Artifact paths stored in the database should be relative to the project asset root. Verification must:
- reject absolute paths, drive-qualified paths, UNC paths, and traversal components;
- resolve the asset root and candidate path and ensure the candidate remains beneath the root;
- reject symlinks, junctions, and other reparse-point escapes, including on Windows;
- require a regular file for file artifacts;
- compare byte length with recorded size;
- never trust a stored path merely because it begins with the asset-root text.

Path containment should be checked against resolved filesystem paths, not string prefixes. Where the platform allows it, inspect reparse-point metadata and open/verify the final file handle to reduce time-of-check/time-of-use exposure. Tests must cover Windows drive letters, UNC paths, junctions/symlinks, mixed separators, parent traversal, and case-insensitive path comparisons.

In standard mode, existence and size are checked for all available artifacts. In deep mode, hash every available artifact with a recorded digest. Missing assets do not invalidate the historical database record; they affect artifact availability and reconstruction readiness.

## 6. Semantic verification

Recompute each immutable semantic digest from an explicit allowlist and its declared hash version:
- frame-set ordered membership;
- range-selection revision and ordered entries;
- Handoff ordered unique frame membership, origins, and range associations;
- finalized Block Builder ordered decisions;
- Pass 2 immutable configuration/result identities where hashes are stored.

Never repair a missing or incorrect digest in place. Report a mismatch as an error. A future explicit re-seal/rebuild flow must create a new immutable revision rather than changing the historical object.

The verifier must also validate cardinality and coverage independently of hashes. A hash match is not a substitute for checking that a model run's required frame outcomes are complete or that a finalized Block Builder revision has exactly one decision for each Handoff frame.

## 7. Workflow and operation consistency

The verifier should cross-check:
- parent request/scan completion against child run and coverage outcomes;
- model-run completion against the declared per-frame completion policy;
- skipped/unsupported outcomes against a persisted reason and explicit policy;
- Pass 1 clear interpretations against complete applicable taxonomy coverage;
- Pass 2 completion against terminal boundary tasks and valid cut intervals;
- operation state, lease/heartbeat, checkpoint, and staging artifacts.

An expired lease is evidence that an operation may be abandoned; it is not proof that the worker is dead. Standard verification reports stale leases and does not change operation state. A separate recovery command must acquire a new lease/generation before resuming and must validate the last committed checkpoint.

## 8. Output and exit behavior

The Python verifier returns a structured immutable result. The CLI should support:
- concise human-readable summary by default;
- JSON for deterministic machine-readable output;
- a deep flag to select the deep profile;
- a nonzero exit code when any error finding exists;
- a distinct nonzero code for invocation/configuration failures, so callers can distinguish an invalid command from an unhealthy project.

Warnings alone should not fail the command by default, but the JSON output must preserve them. Do not add a repair option to verify.

## 9. Recommended policy defaults

These defaults avoid false confidence and unnecessary UHD I/O:
- sampled source verification is the standard profile; full source SHA-256 is optional and explicit;
- artifact presence and size are standard; artifact SHA-256 is deep;
- missing external artifacts are warnings unless a workflow declares that artifact required for its current purpose;
- no DSA or Pass 1 frame is intentionally skipped by default;
- unsupported or failed frames do not count as completed coverage unless a versioned workflow policy explicitly allows that exact exclusion;
- partial model runs are represented explicitly, not mislabeled as completed;
- stale operations are reported, never auto-recovered.

The skip/unsupported and partial-run defaults must be mapped to the actual v1 status vocabulary before schema or service changes. This proposal does not authorize changing existing DDL by assumption.

## 10. Test matrix before production use

At minimum, test:
- read-only behavior on both clean and corrupt databases;
- missing, unreadable, mismatched, and changing source files;
- sampled-match/full-digest-mismatch precedence;
- artifact path traversal, symlink/junction escape, missing file, wrong size, wrong digest, and non-regular file;
- deterministic semantic hashes across insertion-order differences;
- semantic hash mismatch without automatic mutation;
- completed run with pending, failed, skipped, or unsupported frames;
- Pass 1 clear state with incomplete category coverage;
- Pass 2 complete state with unresolved boundary task or invalid interval;
- stale operation lease without state mutation;
- deterministic JSON output and exit codes;
- Windows and Python 3.12 behavior.


## Initial reconstruction coverage

The first implementation of `verify_database()` checks SQLite integrity and foreign keys, required tables and migration version, sealed frame-set hashes/counts, range-selection/Handoff/Block Builder hashes, Pass 2 input pins and boundary results, assessed-frame acquisition provenance, completed coverage ownership, active source revision consistency, sampled source fingerprints, artifact containment/size (and digest in deep mode), and artifact dependency cycles.

Not yet complete: remaining edge-case lifecycle consistency, all taxonomy/review supersession invariants, every possible trigger invariant's read-side equivalent, required-artifact policy, and reconstruction recipe input availability. The verifier remains read-only and should not be described as production-complete. The focused foundation suite contains 80 tests and passes on Ubuntu and Windows with Python 3.12; Ruff, wheel/resource smoke checks, and the full Ubuntu repository suite (791 passed) also pass.


## CLI adapter status

A read-only CLI adapter is now implemented:

```text
aeyes project verify "Movie.aeyes"
aeyes project verify "Movie.aeyes" --assets-root "Movie.aeyes-assets"
aeyes project verify "Movie.aeyes" --deep --json
```

The command opens the database through SQLite URI `mode=ro`, never initializes or repairs it, and returns exit code 0 when no errors are present, 1 when verification findings include errors, and 2 when the database cannot be opened or does not exist. JSON output includes the database path, profile, overall status, and structured findings. Human output summarizes errors/warnings/info and lists findings. `aeyes project report` is a separate read-only inventory summary; `aeyes project create` and `aeyes project relocate` are explicit mutating commands.


## Default asset-root convention

Unless explicitly overridden with `--assets-root`, the CLI derives the managed asset directory as a sibling named `<database-stem>.assets`. The directory is not created for an empty project. A missing asset root is an error only when the database actually references artifacts; projects with no artifacts do not require an empty asset directory. The verifier itself never creates the directory. If no artifact rows exist, a missing sibling directory does not produce an error. The CLI defaults to this derived path unless `--assets-root` is supplied.
