# AEyes Project Database v1 — Current Handoff

**Updated:** 2026-12-19  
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
| `creation.py` | Atomic `.aeyes` creation and initial source registration using FFprobe and sampled fingerprint |
| `fingerprint.py` | Deterministic `sampled-sha256-v1` (10 × 64 KiB samples), optional full SHA-256, file stability checks |
| `source.py` | Verified source relocation while preserving source revision identity and location history |
| `paths.py` | Default sibling asset-root path: `<project-stem>.assets` |
| `hashing.py` | Canonical compact JSON and versioned domain-separated SHA-256 |
| `semantics.py` | Versioned hash payloads for frame sets, ranges, Handoff, Block Builder, and Pass 2 |
| `operations.py` | Transaction-safe worker claim, heartbeat, finish, interruption, and validated resume |
| `verification.py` | Read-only integrity, semantic, provenance, lifecycle, source, artifact, Pass 2, and reconstruction checks |
| `report.py` | Read-only inventory summary of sources, frames, workflows, reviews, editorial work, and artifacts |
| `main.py` | Project create, verify, report, and relocate CLI commands |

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

## Important integrity behavior

- One `.aeyes` database per movie; large media/image assets stay outside SQLite in a managed sibling directory.
- Source revision identity is separate from path. Relocation preserves identity; a different encode requires a new source revision.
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

Latest focused foundation run:
- **80 tests passed on Ubuntu and Windows**, Python 3.12.
- Ruff passed.
- Wheel build and installation without dependencies passed.
- Installed-wheel schema initialization smoke test passed.

Latest full repository run:
- **791 passed, 84 warnings, in 27.27 seconds** on Ubuntu, Python 3.12, with FFmpeg installed.
- The 84 warnings are existing PyAV deprecations in `ffmpeg_normalization.py` for `VideoStream.width`, `.height`, and `.pix_fmt`; PyAV recommends `VideoStream.cctx`.
- The full suite has not yet been run on Windows.

Validation on the user's own Windows/Python 3.12.2 machine remains outstanding.

## Remaining work

1. Implement explicit creation of a new source revision when a movie is re-encoded. It must supersede the previous revision, preserve old analysis history, and update the active source revision. A candidate that matches the existing identity should continue to use relocation instead.
2. Define required artifact roles per workflow stage and finish reconstruction recipe execution/reporting.
3. Complete remaining verifier edge cases, especially taxonomy/review supersession, lifecycle consistency, and required-artifact policy.
4. Review minimum SQLite version and Windows path/URI behavior on the user's own Python 3.12.2 machine.
5. Run the full repository suite on Windows if the local toolchain permits it.
6. Review the complete branch diff and API/schema contract before planning any migration.

## Explicitly not done

- No existing DSA, Pass 1, Block Builder, or Pass 2 workflow was migrated.
- No existing JSON manifests or user movie files were modified.
- No source revision creation for a changed encode is implemented yet.
- No automatic artifact cleanup or reconstruction executor is enabled.
- No PR has been created and nothing has been merged to `main`.
