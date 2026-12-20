# AEyes Project Database v1 — Verifier Implementation Contract

**Status** — The verifier, inventory report and API planner are read-only. Explicit execution exists for Pass 2 interval JSON only.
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
- Required table names, migration-history compatibility, required trigger and index names, and critical columns across core project, source, acquisition, model-run/invocation, assessment, review, operation, and reconstruction records.
- All database-resident semantic counts, ownership relationships, and canonical hashes.
- Source existence, readability, size, and sampled fingerprint when the source is available.
- Artifact path containment, existence, regular-file type, and recorded byte length.
- Reconstruction dependency graph cycles, recipe JSON/type validity, and availability of declared artifact inputs. The separate planner validates database-native recipe references, semantic pins, allowlisted handler capabilities, and toolchain requirements.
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
1. Resolve the recorded current path and capture a filesystem metadata snapshot.
2. Compare its size with the immutable source revision size.
3. Recompute the configured sampled fingerprint using `fingerprint_file()`.
4. Re-check the path's metadata snapshot after sampling; report the source as unstable if the file changed during the read.
5. Compare the result with the stored fingerprint.

Fingerprinting reads a single open file and compares file metadata across the observation. FFprobe and the final locator update are separate operations guarded by snapshots. Concurrent external modification remains possible.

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

Artifact observations pin directory handles from the volume root, reject unsafe path components and reparse points, and check a single-link regular file before and after reading. Size and digest come from the opened file. Recheck the visible name and directory identities. Inaccessible or changed paths produce structured diagnostics. An observation grants no future file authority.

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
- model-run completion against declared per-frame coverage, including invocation-frame ownership and completed-assessment provenance;
- frame acquisitions against canonical frame/source identity, and invocation frames against the model run's source/project;
- DSA Boolean assessments and Pass 1 category/subcategory assessments against workflow type and the pinned taxonomy revision;
- DSA assessed frames against the presence of one Boolean visibility assessment;
- Pass 1 v3 clear semantics: a successfully assessed invocation frame with no positive `pass1` model-assessment rows represents a clear frame; positive rows represent only qualifying/suspicious categories. The verifier validates assessed-frame/invocation consistency and every persisted positive finding's pinned taxonomy provenance. Because clear categories are intentionally not stored as negative rows, the relational schema cannot independently prove category-by-category model coverage; it relies on the parser-established `processing_status='assessed'` and preserved invocation response. Do not invent negative rows or require one row per taxonomy category;
- Pass 2 completion against terminal boundary tasks and valid cut intervals;
- operation state, lease/heartbeat, terminal timestamps, and lifecycle consistency (checkpoint/staging cross-checks remain incomplete).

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

Pass 1 v3 intentionally uses positive-only category assessments: an empty category list is a valid clear result, not missing coverage. A frame can be trusted as assessed only when its invocation-frame processing state is `assessed` and its invocation completed; the original response remains the evidence for the empty list. The current relational model does not persist explicit negative category rows, so the verifier must not infer them. Skipped/unsupported coverage remains unauthorized by default unless a future explicit, versioned policy is introduced. This contract does not authorize changing existing DDL by assumption.

## 10. Test matrix before production use

At minimum, test:
- read-only behavior on both clean and corrupt databases;
- missing, unreadable, mismatched, and changing source files;
- sampled-match/full-digest-mismatch precedence;
- artifact path traversal, symlink/junction escape, missing file, wrong size, wrong digest, and non-regular file;
- deterministic semantic hashes across insertion-order differences;
- semantic hash mismatch without automatic mutation;
- completed run with pending, failed, skipped, or unsupported frames;
- Pass 1 v3 clear frame represented by an assessed invocation frame with no positive category rows; incomplete/malformed response handling must be enforced by the parser before the frame is marked assessed;
- Pass 2 complete state with unresolved boundary task or invalid interval;
- stale operation lease without state mutation;
- deterministic JSON output and exit codes;
- Windows and Python 3.12 behavior.


## Initial reconstruction coverage

The current `verify_database()` implementation checks:

- SQLite integrity, foreign keys, required table names, migration version, required trigger/index names, and critical-column presence;
- sealed frame-set member counts and semantic hashes;
- range-selection, Handoff, Block Builder, and Pass 2 configuration/result hashes;
- Handoff provenance, finalized Block Builder decision coverage, and Pass 2 input pins, boundary-task completion, invocation provenance, and interval integrity;
- DSA/Pass 1 parent-to-model-run identity and status linkage;
- operation lease/lifecycle checks, terminal timestamps, model-run coverage, invocation terminal-state consistency, invocation-frame completion consistency, and unsupported/skipped coverage warnings;
- active source revision ownership/verification, current source location state, sampled fingerprints, and optional deep source digests;
- canonical-frame acquisition source identity, invocation-frame source/acquisition provenance, model-assessment workflow/taxonomy provenance, review-scope taxonomy provenance, DSA assessment presence, run-coverage ownership/outcome consistency, and human-assessment supersession integrity/cycle detection;
- artifact path containment, existence, regular-file type, byte length, stored-versus-observed availability state, and deep digests;
- reconstruction recipe type/JSON shape, artifact dependency project ownership, dependency cycles, and availability of declared artifact inputs when an asset root is available.

The planner validates typed database inputs, semantic pins, handler declarations and tools without execution. Dependency traversal is iterative. The built-in JSON recipe requires exact configuration, output role and type, zero artifact inputs and a recomputed Pass 2 chain. Verification, reporting and planning borrow a caller transaction or establish their own read snapshot. The verifier reconciles v1 and v2 envelopes and registered links independently of cache loss. It never scans staging or repairs interrupted work.

Remaining verifier work includes establishing a defensible Pass 1 clear/coverage and versioned-exclusion policy from actual persisted semantics, reviewing operation checkpoint/staging cross-checks, probing remaining taxonomy/review edge cases, and hardening path/open-handle TOCTOU behavior. Verification remains read-only and should not be described as production-complete.

Latest CI checkpoint on commit `eefbe3ad3b99f20c41f905745c6ce77209a18b2d`: **104 focused project-database tests passed on Ubuntu and Windows; 815 full-repository tests passed on Ubuntu; Ruff, wheel build, and installed-wheel schema-resource smoke test passed.** The full repository suite has not been run on Windows.

## CLI adapter status

A read-only CLI adapter is now implemented:

```text
aeyes project verify "Movie.aeyes"
aeyes project verify "Movie.aeyes" --assets-root "Movie.aeyes-assets"
aeyes project verify "Movie.aeyes" --deep --json
```

The command opens the database through SQLite URI `mode=ro`, never initializes or repairs it, and returns exit code 0 when no errors are present, 1 when verification findings include errors, and 2 when the database cannot be opened or does not exist. JSON output includes the database path, profile, overall status, and structured findings. Human output summarizes errors/warnings/info and lists findings. `aeyes project report` is a separate read-only inventory summary; `aeyes project create` and `aeyes project relocate` are explicit mutating commands.


## Default asset-root convention

The default root is the sibling `<database-stem>.assets`. The CLI accepts an explicit `--assets-root`. No rows require no directory. Missing optional-only roots produce a warning. Missing roots for unclassified roles are errors. The verifier never creates a directory.

## Readiness and enforcement

Compare database object definitions with the packaged schema on the same
SQLite runtime. Report missing columns and stop dependent projections if
table structure is incompatible. Original v1 files need the supported writer
to supply supplemental connection guards. A same-name altered guard is an
error. An intentionally empty schema can pass structural verification with
`movie_ready=false`. Movie readiness additionally requires one supported
project and an active video stream. This is structural readiness, independent
of playback, media availability and permission to integrate a writer.
