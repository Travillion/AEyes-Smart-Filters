# AEyes Project Database — Schema v1

**Status:** fresh repository implementation reconstructed from the committed design/integrity contracts; focused validation passed on Python 3.12 for Ubuntu and Windows.  
**Branch:** `feature/project-database-foundation`  
**Scope:** one authoritative `.aeyes` SQLite project database per movie. Existing analysis workflows, JSON manifests, and project data have not been migrated or modified.

## Design intent

The project database is the authoritative index for one movie. Large image/video assets remain in a managed external asset directory. By default it is a sibling directory named `<project-stem>.assets`; the CLI derives it from the `.aeyes` path, and `--assets-root` can override it. The database preserves analysis history, human decisions, editorial revisions, provenance, and reconstruction metadata even when derived media assets are unavailable.

DSA is the primary workflow. Pass 1 remains a secondary category-oriented workflow and must not dictate DSA semantics or review behavior. Pass 2 consumes a prepared Handoff and finalized Block Builder revision.

## Core entities

### Project and source identity

- `project`: stable project identity, format version, name, settings, status, and active source revision.
- `source_media_revision`: immutable source identity/revision, import-time path provenance, size, sampled fingerprint, optional full hash, duration, verification state, and supersession link. Current and alternate locators belong in `source_media_location`; a path is not source identity.
- `source_media_location`: immutable locator records. The current locator must carry a verification timestamp and belong to a verified source revision. Changing paths means adding a new location record, not rewriting history.
- `video_stream`: immutable stream properties, including rational time base and color metadata.
- `canonical_frame`: project/source/stream frame identity using signed PTS. The stream owns the time base.
- `frame_acquisition`: each attempt to obtain a frame, including requested time, actual PTS, decoder/normalization configuration, status, and optional image artifact.
- `frame_set` and `frame_set_member`: ordered collections reused by model runs. A frame set is assembled as a draft and sealed with a verified count/hash before use.

### Analysis definitions and workflows

- Taxonomy, taxonomy revisions, categories, and subcategories are immutable versioned definitions.
- DSA targets and target revisions hold the prompt-directed question, exclusions, and optional taxonomy association.
- Pass 1 scan profiles and profile revisions hold category-oriented scan configuration.
- `dsa_request` and `pass1_scan` are durable parent workflow records. Each pins the exact project, source revision, immutable target/profile revision, and sealed input frame set.
- A DSA model run must reference exactly one pending DSA request. A Pass 1 model run must reference exactly one pending Pass 1 scan. These parent-to-run links are one-to-one and immutable.
- `project_operation` records resumable execution state and worker leases; it does not replace domain workflow records.
- `model_run` represents an independent execution for DSA, Pass 1, or Pass 2 vision work.
- `model_invocation` records each exact request/response attempt, including retries and validation failures. A submitted invocation makes one terminal transition and cannot be reopened.
- `invocation_frame` records each frame's outcome within one invocation.
- `model_assessment` stores valid per-frame conclusions. DSA uses a Boolean tied to the exact target revision. Pass 1 stores positive category findings only.
- `run_frame_coverage` independently records effective per-run coverage. A run is completed only when every input frame has completed assessment coverage. Skipped/unsupported/failed outcomes do not count as completed under the default policy. Partial runs are explicit.

### Human review and editorial preparation

- `review_scope` pins a human assessment to an exact DSA target revision or taxonomy revision/category/subcategory.
- DSA human review must use a target from the same project as the assessed frame.
- `human_assessment` is append-only. A correction creates a successor linked to the current assessment; it does not overwrite the old decision.
- `range_selection`, its immutable revisions, and range entries record inclusive selected frame endpoints and requested/actual padding.
- `handoff` is a prepared input for Block Builder. It is assembled while preparing, then sealed as ready. `handoff_frame` contains each canonical frame once; `handoff_frame_range` preserves associations to all contributing selected ranges.
- Newly acquired padding/gap frames remain explicitly unassessed. They still require editorial CUT/KEEP decisions.
- `block_builder_revision` and `block_builder_decision` preserve a complete editorial snapshot. Finalization requires a ready Handoff and a decision for every Handoff frame.

### Pass 2 and artifacts

- `pass2_run` pins the exact source, Handoff, finalized Block Builder revision, configuration hash, and result hash.
- Pass 2 vision execution is represented as a `model_run` with workflow type `pass2`, linked back to its parent `pass2_run`. It is optional when scene detection resolves all boundaries.
- Boundary tasks are created before execution and resolve exactly once. Vision results require invocation provenance from a completed Pass 2 vision model run. Scene-detection and Block Builder fallback results do not carry model invocation IDs.
- Cut intervals are half-open time ranges, reference their exact start/end boundary results, and must use the selected stream's rational time base.
- Pass 2 completion requires all boundary tasks resolved, one start/end task pair per cut interval, contiguous ordinals, lifecycle timestamps, and a result hash.
- `artifact`, `reconstruction_recipe`, and `artifact_dependency` track external assets, availability, retention class, and rebuild inputs. Artifact content identity is immutable; availability may change.

## Implemented integrity and lifecycle rules

The schema currently contains **42 tables, 143 triggers, and 6 explicit indexes**. The most important database-enforced rules include:

- Foreign keys are enabled for every connection; initialization is atomic, rejects non-empty databases and active caller transactions, and packages `schema.sql` as a wheel resource.
- Composite ownership checks keep project/source/frame/stream relationships consistent.
- Source revision identity, canonical frames, streams, source locations, artifact content metadata, immutable definitions, assessments, review scopes, sealed frame sets, and historical results are protected against retargeting or deletion.
- Current source locations require a verification timestamp and a verified source revision. An active/current source revision cannot become unverified.
- DSA and Pass 1 parent workflows are pinned to exact source and input frame set; model-run status transitions synchronize their parent status.
- Model-run completion requires completed coverage for every input frame. A partial run must contain both completed and unresolved input coverage. Skipped/unsupported coverage produces a verifier warning and cannot satisfy completion.
- A model invocation is one submitted attempt followed by one terminal outcome. Invocation frames and coverage records are append-only after terminal processing.
- Human review scope definitions are validated against exact immutable target/taxonomy revisions; DSA assessments cannot cross project boundaries. Human assessment corrections form a linear append-only chain.
- Handoff membership and range provenance are validated before ready; ready Handoffs and finalized Block Builder revisions are immutable.
- Pass 2 task/result/interval ownership, invocation provenance, stream time bases, start/end pairing, lifecycle, and result hashes are enforced.
- Artifact dependency cycles are rejected. Artifact paths are checked by the verifier for traversal, absolute/UNC paths, symlink/reparse escapes, file presence, size, and deep digest.

## Python package and CLI

The reconstructed package is under `src/aeyes/project/`:

- `creation.py`: atomic `.aeyes` creation and initial source registration from FFprobe stream metadata and a sampled fingerprint.
- `database.py`: connection configuration, schema initialization, and path initialization.
- `fingerprint.py`: deterministic `sampled-sha256-v1` (10 × 64 KiB samples) with optional full SHA-256.
- `hashing.py`: canonical compact JSON and versioned domain-separated SHA-256.
- `semantics.py`: canonical payload/hash builders for frame sets, range selections, Handoffs, Block Builder revisions, and Pass 2 configuration/results.
- `operations.py`: savepoint-safe compare-and-swap claim, heartbeat, finish, interruption, and validated-resume APIs for worker leases.
- `paths.py`: deterministic sibling asset-root resolution.
- `report.py`: read-only inventory summary across sources, frames, workflows, review, editorial outputs, artifacts, and reconstruction records.
- `source.py`: sampled/full-digest verified relocation of unchanged source media, preserving revision identity and location history.
- `verification.py`: read-only structural, semantic, source, artifact, lifecycle, review, Pass 2, and reconstruction verification.

The CLI includes read-only verification and inventory reporting, plus initial project creation/source registration:

```text
aeyes project verify "Movie.aeyes"
aeyes project verify "Movie.aeyes" --assets-root "Movie.aeyes-assets"
aeyes project verify "Movie.aeyes" --deep --json
aeyes project report "Movie.aeyes" --json
aeyes project create "Movie.aeyes" --source "D:\\Movies\\Movie.mkv"
aeyes project relocate "Movie.aeyes" --source "E:\\Movies\\Movie.mkv"
aeyes project add-source "Movie.aeyes" --source "E:\\Movies\\Movie-new-encode.mkv"
aeyes project create "Movie.aeyes" --source "D:\\Movies\\Movie.mkv"
aeyes project relocate "Movie.aeyes" --source "E:\\Movies\\Movie.mkv"
```

Verification opens the database read-only and never initializes, repairs, or changes persisted state. Exit codes are 0 for no errors, 1 for verification errors, and 2 when the database cannot be opened.

## Validation status

The current focused suite contains **80 tests**. GitHub Actions passed all 80 on both Ubuntu and Windows with Python 3.12. Ruff lint, wheel build, installation of the wheel without dependencies, and packaged-schema initialization passed. A separate full repository run on Ubuntu/Python 3.12 with FFmpeg passed **791 tests with 84 warnings in 27.27 seconds**. The warnings are existing PyAV deprecations in `ffmpeg_normalization.py` (`VideoStream.width`, `.height`, and `.pix_fmt`; PyAV recommends `VideoStream.cctx`). Validation on the user's own Windows/Python 3.12.2 machine remains outstanding.

### Historical scratch prototype (not the current implementation)

An earlier isolated scratch prototype reported 42 tables, 121 triggers, 16 indexes, 38 passing tests, and a wheel/resource smoke test under Python 3.13.5 / SQLite 3.46.1. Its SQL/Python source and kernel were not recoverable when the repository rebuild began. Those figures are historical only; they are not the source of the current implementation and are not being counted as current validation.

## Remaining work before integration

- Complete the remaining verifier edge cases and expand project report details.
- Define required artifact roles per workflow stage and implement reconstruction recipe execution/reporting.
- Add explicit creation of new source revisions when the movie is re-encoded, preserving supersession history and updating the active revision.
- Review minimum SQLite version and Windows path/URI behavior, then validate on the user's Python 3.12.2 environment.
- Run the full AEyes repository test suite with its normal development dependencies.
- Review the entire schema/API diff before any workflow migration. Existing DSA and Pass 1 JSON/manifests remain untouched until a separate migration strategy is designed and approved.

## Next step

Finish the remaining verifier and report surface, then implement source registration/project creation. Only after those interfaces and the full repository suite are stable should workflow migration be designed.
