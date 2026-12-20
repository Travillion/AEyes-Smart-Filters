# AEyes Project Database v1 — Current Handoff

**Updated:** 2026-12-19 (latest code-validation checkpoint: `eefbe3ad3b99f20c41f905745c6ce77209a18b2d`; latest documentation head: `7fbb2e7ce1ce134d6a376e4789b8f9059854fcd7`)  
**Branch:** `feature/project-database-foundation`  
**PR:** not created; branch has not been merged.  
**Status:** fresh repository reconstruction is implemented through initial project creation, source relocation, read-only verification/reporting, and focused/full-suite validation. Existing analysis workflows and project data remain untouched.

## Scratch prototype recovery

The original isolated SQL/Python scratch prototype could not be recovered from the active container, temporary workspace, conversation files, or inspected repository branches. The scratch kernel and `/tmp/aeyes-schema-check` are gone. The exact 82,921-character SQL source and 1,453-line test file were not recovered.

Historical scratch results remain useful design notes only: 42 tables, 121 triggers, 16 indexes, 38 tests passing, and a wheel/resource smoke test under Python 3.13.5 / SQLite 3.46.1. They are not the current implementation and must not be represented as current validation.

The current `src/aeyes/project/` package is a fresh reconstruction from the committed schema and integrity contracts.

## Current implementation

The schema contains **42 tables, 143 triggers, and 6 explicit indexes**.

| Module | Responsibility |
|---|---|
| `schema.sql` | Project, source, frames, DSA, Pass 1, model runs, review, Handoff, Block Builder, Pass 2, artifacts, reconstruction |
| `database.py` | Foreign-key connections, busy timeout, atomic guarded initialization, packaged schema loading |
| `creation.py` | Atomic `.aeyes` creation, initial source registration, and subsequent same-source relocation / changed-encode revision registration using FFprobe and sampled fingerprints |
| `fingerprint.py` | Deterministic `sampled-sha256-v1` (10 × 64 KiB samples), optional full SHA-256, file stability checks |
| `source.py` | Verified source relocation while preserving source revision identity and location history |
| `paths.py` | Default sibling asset-root path: `<project-stem>.assets` |
| `hashing.py` | Canonical compact JSON and versioned domain-separated SHA-256 |
| `semantics.py` | Versioned hash payloads for frame sets, ranges, Handoff, Block Builder, and Pass 2 |
| `operations.py` | Transaction-safe worker claim, heartbeat, finish, interruption, and validated resume |
| `verification.py` | Read-only integrity, semantic, provenance, lifecycle, source, artifact, Pass 2, and reconstruction checks |
| `report.py` | Read-only inventory summary of sources, frames, workflows, reviews, editorial work, and artifacts |
| `main.py` | Project create, verify, report, relocate, and add-source CLI commands |

### CLI surface

Create a new project and register its first source:

```powershell
aeyes project create "Alien.aeyes" --source "D:\\Movies\\Alien.mkv"
```

The command requires FFprobe, registers all video streams and their rational time bases/color metadata, computes a sampled source fingerprint, and makes the initial verified source revision active. Full-file SHA-256 is opt-in with `--full-source-hash`.

Verify and report without modifying the database:

```powershell
aeyes project verify "Alien.aeyes"
aeyes project verify "Alien.aeyes" --deep --json
aeyes project report "Alien.aeyes"
```

The default asset directory is a sibling named `Alien.assets`. The verifier checks it when artifact records exist; `--assets-root` overrides the default.

Move the movie file while preserving its source revision:

```powershell
aeyes project relocate "Alien.aeyes" --source "E:\\Movies\\Alien.mkv"
```

Relocation checks file size and sampled fingerprint, and also checks full SHA-256 if one was stored. It retains the previous locator as history. A mismatch is rejected without changing the database.

Register a source candidate, relocating it when identical or creating a new immutable revision when it is a different encode:

```powershell
aeyes project add-source "Alien.aeyes" --source "<path-to-new-encode>"
```

The implementation is in `register_source_media()` and is covered by `tests/test_project_source.py`, including same-source relocation and changed-encode supersession. A new revision preserves the previous revision and its analysis history, registers the new video streams, and updates the active source revision.

## Important integrity behavior

- One `.aeyes` database per movie; large media/image assets stay outside SQLite in a managed sibling directory.
- Source revision identity is separate from path. Relocation preserves identity; `add-source` creates a new superseding revision for a different encode while preserving old history.
- DSA requests and Pass 1 scans pin exact source revisions, target/profile revisions, and sealed input frame sets. Each links one-to-one to its model run; lifecycle status is synchronized.
- DSA remains prompt-directed Boolean analysis. Pass 1 remains positive taxonomy findings only.
- Model runs require exact frame coverage to complete. Partial runs are explicit; skipped/unsupported/failed outcomes do not silently count as assessed.
- Human review is independent ground truth, append-only, and tied to an exact review scope. Corrections form a linear successor chain.
- Handoff frames are unique, with range provenance stored separately. Padding/gap-fill frames remain unassessed and need editorial decisions.
- Ready Handoffs and finalized Block Builder revisions are immutable.
- Pass 2 pins the exact Handoff and Block Builder hashes. Boundary tasks/results and half-open cut intervals preserve provenance and stream time bases.
- Artifact dependency cycles are rejected. The verifier checks path traversal, absolute/UNC paths, symlink/reparse escapes, file presence/size, and deep digests.
- Verification is read-only. It does not repair, delete, recover, or mutate state.
- Initialization rejects non-empty databases and active caller transactions; schema creation is atomic. `schema.sql` is included as a wheel package resource.

## Validation

Latest CI run: [Project database foundation — run 50558035035](https://github.com/Travillion/AEyes-Smart-Filters/actions/runs/50558035035), on commit `eefbe3ad3b99f20c41f905745c6ce77209a18b2d`:
- **104 focused project-database tests passed on Ubuntu and Windows**, Python 3.12.
- **815 full-repository tests passed on Ubuntu**, with 84 existing PyAV deprecation warnings.
- Ruff passed on both platforms.
- Wheel build and installed-wheel schema-resource smoke test passed.
- The full repository suite has not been run on Windows.

The focused Windows CI result is not a substitute for validation on the user's own Windows/Python 3.12.2 machine.

Validation on the user's own Windows/Python 3.12.2 machine remains outstanding.

## Artifact and reconstruction audit

The observed DSA, Pass 1 legacy/v3, Block Builder, and Pass 2 output families have now been inventoried in `docs/design/project-database-v1-artifact-inventory-and-reconstruction-policy.md`. The document separates immutable analytical provenance, human-authored decisions, canonical reusable frames, rebuildable evidence caches, optional downstream outputs, and operational manifests/checkpoints. It also records the current schema/service gaps without changing existing workflow behavior.

Important findings:
- Source revision creation for a changed encode is implemented and tested; the earlier remaining-work item was stale.
- The schema has an artifact registry and immutable recipe/dependency records. The read-only planner is implemented; no versioned required-role policy, production handler registry, dispatcher, or executor exists yet.
- The verifier now checks required schema tables, triggers, indexes, and critical columns; invocation terminal-state and invocation-frame consistency; review-scope taxonomy provenance; human-assessment supersession integrity/cycles; active-source ownership; frame-acquisition and invocation-frame provenance; DSA assessment presence; run-coverage ownership/outcomes; artifact paths/sizes/deep digests; and reconstruction recipe/dependency integrity.
- Recipe dependency edges model artifact inputs; immutable database-native inputs are separately pinned in recipe configuration and validated by the planner. No production handler or execution/publication contract exists yet.
- Existing manifests remain necessary for current workflow resume behavior; they cannot be retired until database operations/checkpoints replace that behavior.

## Reconstruction planner implementation

A first pure planner now exists in `src/aeyes/project/reconstruction.py`, exported as `plan_reconstruction()`. It returns deterministic `ready`, `blocked`, `unsupported`, and `already_available` items without mutating the database or filesystem. It evaluates artifact dependencies recursively, detects cycles, checks safe paths/recorded sizes (and optional deep digests), validates allowlisted database-native input references and semantic pins, and checks handler/tool capabilities supplied by trusted code.

Recipe configuration v1 is constrained to `schema_version`, `database_inputs`, and `parameters`. Recipe JSON cannot select code, shell commands, or executables. Supported database input types are source revision, frame set, range-selection revision, Handoff, finalized Block Builder revision, and completed Pass 2 run. `database_input_hash()` provides deterministic pins.

Important limitation: there are not yet any production handler implementations or executor. A handler specification supplied to the planner describes an allowlisted capability; `ready` means prerequisites validate, not that a rebuild has been executed. Unknown output availability blocks planning unless the asset root is inspected or a persisted availability state is present. No workflow was migrated.

Latest validation is the CI run above: **104 focused project-database tests passed on Ubuntu and Windows; 815 full-repository tests passed on Ubuntu; Ruff, wheel build, and installed-wheel schema-resource smoke test passed.**

## Reconstruction execution contract

A separate execution contract now defines the safe boundary between the read-only planner and a future executor. It specifies a strict versioned operation checkpoint, trusted handler interface, input revalidation, private staging, output schema/size/digest verification, atomic no-overwrite publication, immutable artifact registration, and explicit crash recovery. The first vertical slice is a deterministic Pass 2 cut-interval JSON export derived from completed database-native results; it is not required for analytical completion and does not rerun analysis.

This is a design contract only. No executor, production handler, staging implementation, or publication code has been added. The latest documentation commits are awaiting CI run [50574186326](https://github.com/Travillion/AEyes-Smart-Filters/actions/runs/50574186326). The earlier documentation head `b25eecf2c95e29fb35569cc26b1f66def03fc178` passed CI in run [50573898288](https://github.com/Travillion/AEyes-Smart-Filters/actions/runs/50573898288).

## Remaining work

1. Finalize the versioned required-artifact-role policy and stable role vocabulary based on the artifact inventory; distinguish analytical completion from optional previews/exports.
2. Implement and test the first allowlisted deterministic recipe handlers (JSON export and Pass 2 preview/EDL are initial candidates), then design atomic staging, output verification, and immutable artifact publication.
3. Add a read-only CLI adapter for reconstruction plans; do not add implicit rebuild execution.
4. Finish verifier edge cases: Pass 1 v3 clear semantics are now documented as an assessed invocation frame with no positive category rows (the parser-accepted original response is the evidence); review whether this is sufficiently auditable for v1. Inspect operation checkpoint/staging only if a concrete persisted contract is introduced; `state_json` currently has no defined checkpoint schema. Probe remaining taxonomy/review lifecycle and filesystem TOCTOU edge cases. Required schema objects, invocation terminal consistency, review provenance, and human correction-chain checks are implemented.
5. Review minimum SQLite version and Windows path/URI behavior on the user's own Python 3.12.2 machine; focused project tests pass on Windows CI, but the full repository suite remains Ubuntu-only.
6. Complete a branch-wide API/schema contract review before planning any workflow migration.

## Explicitly not done

- No existing DSA, Pass 1, Block Builder, or Pass 2 workflow was migrated.
- No existing JSON manifests or user movie files were modified.
- No automatic artifact cleanup or reconstruction executor is enabled.
- No PR has been created for this foundation branch and nothing from it has been merged to `main`.
