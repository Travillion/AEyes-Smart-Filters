# AEyes Project Database — Schema v1 Design and Implementation Handoff

**Status:** schema prototype validated in scratch; repository source integration pending  
**Branch:** `feature/project-database-foundation`  
**Scope:** new per-movie `.aeyes` SQLite project database. No existing analysis persistence is migrated or modified in this phase.

## Design intent

The project database is the authoritative index for one movie. Large image/video assets remain in a managed external asset directory. The database preserves analysis history, human decisions, editorial revisions, provenance, and reconstruction metadata even when derived media assets are unavailable.

DSA is the primary workflow. Pass 1 remains a secondary category-oriented workflow and must not dictate DSA semantics or review behavior.

## Core entities

### Project and source identity
- `project`: stable project identity, format version, name, settings, status, and active source revision.
- `source_media_revision`: immutable source identity/revision, import-time path provenance, size, sampled fingerprint, optional full hash, duration, stream/container metadata, verification state, and supersession link. Current and alternate locators belong in `source_media_location`; a path is not source identity.
- `video_stream`: stream index and immutable stream properties, including rational time base and color metadata.
- `canonical_frame`: project/source/stream frame identity using signed PTS. The stream owns the time base; requested timestamps and image hashes are provenance/integrity data, not identity.
- `frame_acquisition`: each attempt to obtain a frame, including requested time, actual PTS, decoder/normalization configuration, status, and optional image artifact.
- `frame_set` and `frame_set_member`: ordered collections reused by model runs. A frame set is assembled as a draft and sealed with a verified count/hash before it can be used as model input.

### Analysis definitions and workflows
- Taxonomy, taxonomy revisions, categories, and subcategories are immutable versioned definitions.
- DSA targets and target revisions hold the specific prompt-directed question, exclusions, and optional taxonomy association.
- Pass 1 scan profiles and profile revisions hold category-oriented scan configuration.
- `dsa_request` and `pass1_scan` are durable workflow groupings. `project_operation` records resumable execution state and does not replace these domain records.
- `model_run` represents an independent execution for DSA, Pass 1, or Pass 2 vision work.
- `model_invocation` records each exact request/response attempt, including retries and validation failures. A submitted invocation may transition to a terminal outcome; completed invocations are immutable.
- `invocation_frame` records each frame's outcome within one invocation.
- `model_assessment` stores valid per-frame conclusions. DSA uses a Boolean tied to the exact target revision. Pass 1 stores positive category findings only.
- `run_frame_coverage` independently records effective per-run coverage. For Pass 1, completed coverage plus no positive finding means clear for the applicable taxonomy. Failed, invalid, or unprocessed work is not clear.

### Human review and editorial preparation
- `review_scope` pins a human assessment to an exact DSA target revision or taxonomy revision/category/subcategory.
- `human_assessment` is append-only. A correction creates a successor linked to the current assessment; it does not overwrite the old decision.
- `range_selection`, its immutable revisions, and range entries record inclusive selected frame endpoints and requested/actual padding.
- `handoff` is a prepared input for Block Builder. It is assembled while preparing, then sealed as ready. `handoff_frame` contains each canonical frame once; `handoff_frame_range` preserves associations to all contributing selected ranges.
- Newly acquired padding/gap frames remain explicitly unassessed. They still require editorial CUT/KEEP decisions.
- `block_builder_revision` and `block_builder_decision` preserve a complete editorial snapshot. Finalization requires a ready Handoff and a decision for every Handoff frame.

### Pass 2 and artifacts
- `pass2_run` pins the exact source, Handoff, finalized Block Builder revision, and both hashes.
- Pass 2 vision execution is represented as a `model_run` with workflow type `pass2`, linked back to its parent `pass2_run`. It is optional when scene detection resolves all boundaries.
- Boundary tasks/results preserve independent start/end resolution, method, selected frame, and model invocation provenance where applicable.
- Cut intervals are half-open time ranges and reference their exact boundary results.
- `artifact`, `reconstruction_recipe`, and `artifact_dependency` track external assets, availability, retention class, and rebuild inputs.
- Preview configuration belongs in the immutable Pass 2 configuration snapshot; it does not require a separate table.

## Integrity rules encoded in the prototype

- SQLite foreign keys are enabled for every connection.
- Composite foreign keys and triggers guard project/source/frame ownership.
- Canonical frame uniqueness is `(stream_id, pts)`; stream time base is authoritative.
- DSA requests and model runs require sealed input frame sets.
- Invocation frames and coverage records must belong to the model run's input frame set.
- Assessment type must match workflow type; Pass 1 categories must belong to the run's taxonomy revision.
- Human assessment supersession is linear and must match frame and review scope.
- Handoff membership is unique per frame; its acquisition must identify that exact frame.
- Ready Handoff membership and range provenance are immutable.
- Block Builder decisions may only refer to frames in their Handoff.
- Finalized Block Builder revisions and historical assessment/invocation/Pass 2 result records are immutable.
- Pass 2 requires a ready Handoff and finalized Block Builder revision with matching hashes.
- Cross-row invariants use triggers or transactional application validation; SQLite `CHECK` constraints are not used for subqueries.

## Prototype validation

The latest isolated SQLite prototype has:
- 42 tables;
- 121 triggers;
- 16 indexes;
- 38 focused pytest tests, all passing;
- a successful scratch setuptools wheel build/install smoke test for the packaged `schema.sql` resource.

The 38 focused tests cover schema initialization and transaction safety; foreign keys; source, stream, and canonical-frame identity; sealed frame sets and workflow purpose; DSA/Pass 1 semantics; invocation-to-acquisition provenance; completed coverage; append-only human assessments; Handoff acquisition and selected-range provenance; Block Builder finalization; Pass 2 boundary ownership and half-open cut intervals; artifact dependency cycle rejection; source-location verification; and on-disk reopen/integrity checks.

The prototype additionally verifies that:
- every processed invocation frame pins the exact successful acquisition for the same canonical frame and source revision;
- model assessments only attach to invocation frames marked assessed;
- completed coverage points to an assessed invocation frame from the same model run and input set, on both INSERT and UPDATE;
- every analysis-origin Handoff frame has selected-range provenance before sealing, and every selected range contributes frames;
- Pass 2 boundary results originate from the vision run attached to the same Pass 2 run;
- artifact dependency edges cannot create cycles;
- initialization rejects active caller transactions and non-empty databases, enables foreign keys, and applies schema plus migration record atomically.

**Validation boundary:** these are isolated scratch tests, not repository tests. The scratch environment is Python 3.13.5 and SQLite 3.46.1, not the user's Windows/Python 3.12.2 environment. The full repository test suite has not been run against the prototype. Ruff did not complete because the executable attempt failed with a permission error. Repository integration remains pending.

## Remaining implementation and validation work

The latest 38-case prototype suite now covers taxonomy/review-scope consistency, Handoff acquisition and range provenance, Pass 2 boundary ownership and cut interval semantics, artifact dependency cycles, and source-location/revision integrity. These are no longer outstanding test gaps.

Before calling the foundation production-ready:
- Implement the read-only project verifier for stored semantic hashes, source verification, external artifact containment/size/digests, and reconstruction readiness.
- Finalize and implement canonical hash payloads for frame sets, range selections, Handoffs, and Block Builder revisions.
- Implement the source fingerprint/relocation policy, including sampled versus full-file verification.
- Define lifecycle transition rules and the model-run completion/coverage policy, including intentional skips and unsupported frames.
- Add schema migration/upgrade tests and explicit failure/rollback tests.
- Validate SQLite minimum version, Windows path/URI behavior, and Python 3.12 compatibility.
- Integrate the scratch SQL/Python/tests into the repository, then run targeted and full repository test suites.
- Keep existing DSA and Pass 1 JSON/manifests untouched until migration strategy is separately designed and approved.

## Next step

Complete the remaining data-contract decisions and verifier design, then integrate the validated SQL as a readable versioned migration under `src/aeyes/project/`, add the database connection/initialization module and repository tests, run the targeted tests and full suite, and review the resulting schema diff before any workflow migration.
