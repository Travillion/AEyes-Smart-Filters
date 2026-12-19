# AEyes Project Database v1 — Current Handoff

**Updated:** 2026-12-19  
**Branch:** `feature/project-database-foundation`  
**PR:** not created  
**Implementation status:** fresh repository reconstruction underway; schema, database package, semantic hashing, verifier, lifecycle guards, worker-lease services, focused tests, and cross-platform CI are committed. The latest completed cross-platform Python 3.12 run passed all 63 focused tests on both Ubuntu and Windows. Ruff lint, wheel build, installation without dependencies, and installed-wheel schema initialization also passed. No existing workflow or project data has been migrated.

## Scratch prototype recovery status

A follow-up recovery check found no copy of the original scratch SQL/Python package in the active container, temporary workspace, current conversation files, or repository branches inspected at that time. The original scratch kernel and `/tmp/aeyes-schema-check` directory are no longer available. The current `src/aeyes/project/` implementation is a fresh reconstruction committed after that recovery check, not recovered scratch source.

Therefore the previously reported 38 passing scratch tests and wheel smoke test remain historical validation results; they cannot currently be rerun or used as evidence for the files now present. The exact 82,921-character SQL source and 1,453-line test file have not been recovered. Do not claim source integration or current reproducibility.

Because the scratch source was not recoverable, the DDL and Python package have been freshly reconstructed from the committed schema design and integrity contracts, with new adversarial tests. The earlier scratch counts remain historical notes only, not acceptance criteria.

## Fresh reconstruction progress

The repository rebuild is now in its implementation and validation phase. This is a new implementation derived from the committed contracts, not a recovery of the missing scratch files.

Current source files:
- `src/aeyes/project/schema.sql`: first-pass v1 DDL covering the project/source/frame foundation, workflow definitions and runs, model invocation/assessment/coverage, human review, range selection, Handoff, Block Builder, Pass 2, and artifact reconstruction entities.
- `src/aeyes/project/database.py`: connection setup, foreign-key/busy-timeout configuration, and guarded atomic initialization without `executescript()`.
- `src/aeyes/project/__init__.py`: public package exports.
- `src/aeyes/project/fingerprint.py`: deterministic `sampled-sha256-v1` source fingerprinting over one open file handle, with optional full-file SHA-256 and before/after file-stability checks.
- `src/aeyes/project/hashing.py`: canonical compact JSON and versioned domain-separated SHA-256 helpers.
- `src/aeyes/project/semantics.py`: explicit semantic payload/hash builders for frame sets, range selections, Handoffs, Block Builder revisions, and Pass 2 configuration/results.
- `src/aeyes/project/verification.py`: read-only verifier for SQLite integrity/FKs, schema version, semantic hashes, source fingerprints, artifact containment/size/digests, review scopes, human assessment provenance, operation leases, model-run coverage, Pass 2 inputs/results, and reconstruction cycles.
- `src/aeyes/project/creation.py`: atomic project creation and initial source registration from FFprobe metadata and sampled fingerprint.
- `src/aeyes/project/report.py`: read-only project inventory summary.
- `src/aeyes/project/operations.py`: savepoint-safe compare-and-swap claim, heartbeat, finish, interruption, and validated-resume APIs for worker leases.
- `src/aeyes/main.py`: read-only `aeyes project verify` command with human-readable and JSON output, standard/deep profiles, and exit codes.
- `tests/test_project_database.py`: initial initialization, transaction-safety, packaging-path, and sealed-frame-set tests.
- `tests/test_project_fingerprint.py`: sampling offsets, empty files, deterministic fingerprints, optional full digest, sampled-byte sensitivity, canonical serialization, and domain separation.
- `tests/test_project_semantics.py`: ordered semantic payloads, uniqueness/cardinality, CUT/KEEP vocabulary, and Pass 2 result hashing.
- `tests/test_project_verification.py`: read-only behavior, missing schema, semantic hash mismatch, artifact path traversal, review-scope validation, lease diagnostics, and profile validation.
- `tests/test_project_operations.py`: worker claim/heartbeat/finish, expired lease interruption, validated resume, owner checks, and caller-transaction preservation.
- `tests/test_project_cli.py`: clean verification JSON, error exit behavior, and missing-database handling.
- `pyproject.toml`: includes `schema.sql` as package data.

The current reconstructed schema defines 42 tables, 143 triggers, and 5 explicit indexes, and includes guards for canonical-frame/source/stream ownership, sealed frame-set membership, workflow-specific input-set purposes, invocation/acquisition provenance, assessed-only model assessments, completed coverage, append-only human-assessment supersession, selected-range Handoff provenance, Handoff sealing, Block Builder finalization, Pass 2 Handoff/boundary ownership, source verification, and artifact dependency cycles.

**Validation status:** 80 focused tests passed on both Ubuntu and Windows with Python 3.12. Ruff lint, wheel build, wheel installation, and packaged-schema initialization passed. The full repository suite also passed on Ubuntu/Python 3.12 with FFmpeg: 791 passed, 84 warnings, in 27.27 seconds. All warnings are existing PyAV deprecations in `ffmpeg_normalization.py` (`VideoStream.width`, `.height`, `.pix_fmt`; PyAV recommends `VideoStream.cctx`). Validation on the user's own Windows/Python 3.12.2 environment remains outstanding. The full repository suite and validation on the user's own Windows/Python 3.12.2 environment remain outstanding. The sampled fingerprint implementation follows the proposed 10 × 64 KiB deterministic sampling policy; full-file SHA-256 remains opt-in. Semantic payload builders are now connected to verifier checks for frame sets, range selections, Handoffs, Block Builder revisions, and Pass 2 configuration/results. The current DDL is intentionally a starting reconstruction. The semantic hash helpers and read-only verifier are present and have passed the initial focused runtime tests, but they still need broader adversarial review. Remaining contract details include additional composite ownership checks, full lifecycle/report coverage, required-artifact policy, CLI report output, and CLI/report integration. Table-specific hash payloads must be treated as versioned contracts and reviewed against real persisted records before integration.

## Executive status

The project database schema design has progressed into a detailed, previously validated but no-longer-recoverable executable SQLite scratch prototype. Integrity review has covered source identity, frame identity, workflow-specific input sets, model input provenance, DSA/Pass 1 semantics, human review, Handoff, Block Builder, Pass 2 boundaries, artifacts, and reconstruction dependencies.

The latest scratch prototype contains:
- 42 tables;
- 121 triggers;
- 16 indexes;
- 38 focused pytest tests, all passing;
- a successful setuptools wheel build and installed-package smoke test using the `schema.sql` package resource.

**Important:** the SQL, Python database package, and tests are still only in the isolated scratch workspace. The feature branch currently contains design/review documentation, not those source files. No existing DSA, Pass 1, Block Builder, or Pass 2 workflow code has been changed.

## Architecture decisions to preserve

- One `.aeyes` SQLite project per movie, with a managed external asset directory.
- SQLite is the authoritative index for source identity, workflow history, human review, editorial revisions, Pass 2 results, artifact registry, and reconstruction recipes.
- DSA is the primary workflow. Pass 1 remains secondary/legacy and must not dictate DSA semantics or review behavior.
- DSA conclusions are Boolean and tied to an exact target revision. Pass 1 stores positive taxonomy findings only; successful completed coverage with no positive finding means clear for that Pass 1 scope.
- Human assessments are independent ground truth, append-only, and reused across runs only when review scope matches.
- Handoff prepares ordered canonical frames, preserving selected-range provenance. Padding/gap-fill frames are explicit origins and require editorial decisions.
- Block Builder revisions are immutable after finalization and contain one decision for every Handoff frame.
- Pass 2 pins the exact Handoff and finalized Block Builder revision hashes. Scene detection is primary; vision boundary resolution is optional and tied to exact invocation provenance.
- Missing external artifacts do not erase historical analysis or review records.

## Integrity rules now exercised in the prototype

### Source and frame identity
- Canonical frame identity is source revision + stream + signed PTS; stream owns the time base.
- Active source revision must be verified.
- Source revisions may only supersede an earlier revision in the same project.
- A source revision has at most one current location, and a current location requires a verified source revision.
- Stream rational metadata is validated.

### Frame sets and model input
- Frame sets are draft then sealed; sealed membership is immutable.
- DSA requests require sealed `dsa_input` frame sets.
- Pass 1 model runs require sealed `pass1_window_input` frame sets.
- Pass 2 vision model runs require sealed `handoff_input` frame sets.
- Each `invocation_frame` records the exact `frame_acquisition` used, rather than only a canonical frame ID.
- Processed invocation frames require a matching acquired image from the model run's source revision.
- Model assessments require an invocation frame marked assessed.
- Completed coverage requires same-run invocation ownership, membership in the run's input set, and an assessed invocation-frame outcome. Insert and update paths are guarded.

### Review and Handoff
- Human assessment corrections form one linear supersession chain per frame/review scope; duplicate root assessments are rejected.
- DSA Boolean assessments and Pass 1 category/subcategory findings have separate cardinality constraints.
- Handoff range associations must reference the exact selected range revision and the associated frame must fall within the inclusive endpoints on the same stream.
- Every analysis-origin Handoff frame needs range provenance; every selected range must contribute Handoff frames before sealing.
- Ready Handoffs are immutable.

### Block Builder and Pass 2
- Finalized Block Builder revisions and decisions are immutable.
- Decision frames must belong to the revision's Handoff.
- Pass 2 requires a finalized Block Builder revision for the same Handoff/source and exact stored hashes.
- Boundary task frame identities are pinned to the Handoff.
- Cut intervals must reference the correct start/end boundary task types from the same Pass 2 run and must have positive duration.
- Pass 2 boundary results and cut intervals are immutable.

### Artifacts and reconstruction
- Artifact dependencies cannot introduce cycles.
- Reconstruction recipes and dependency edges are immutable provenance.
- External artifact availability/hash/path checks remain the responsibility of the project verifier.

## Validation results

Latest isolated test run:
```
38 passed in 0.36s
```

Environment:
- Python 3.13.5 (not the user's Python 3.12.2);
- SQLite 3.46.1;
- isolated scratch package at `/tmp/aeyes-schema-check`.

Packaging:
- A scratch setuptools wheel was built with `[tool.setuptools.package-data]` including `aeyes.project = ["schema.sql"]`.
- The wheel contained `aeyes/project/schema.sql`.
- The wheel was installed into an isolated target and successfully initialized an in-memory project database from the packaged resource.
- The actual repository `pyproject.toml` still needs the package-data declaration.

These are not repository test results and not a Windows/Python 3.12 validation.

## Documentation committed on this branch

- [Schema v1 design and implementation handoff](project-database-schema-v1.md)
- [Integrity review notes](project-database-schema-v1-integrity-review.md)
- [Autonomous integrity review update](project-database-schema-v1-autonomous-review.md)
- [Coverage and workflow identity review](project-database-schema-v1-coverage-review.md)
- [Artifact graph review](project-database-schema-v1-artifact-graph.md)
- [Assessment cardinality review](project-database-schema-v1-assessment-cardinality.md)
- [Handoff range provenance review](project-database-schema-v1-handoff-provenance.md)
- [Workflow input semantics](project-database-schema-v1-workflow-inputs.md)
- [Packaging smoke test](project-database-schema-v1-packaging-smoke-test.md)
- [Initialization safety review](project-database-schema-v1-initialization-safety.md)
- [Taxonomy review scope verification](project-database-schema-v1-taxonomy-review.md)
- [Exact model input provenance](project-database-schema-v1-model-input-provenance.md)
- [Source location integrity](project-database-schema-v1-source-location.md)
- [Source revision integrity](project-database-schema-v1-source-revision-integrity.md)
- [Verification/reconstruction contract draft](project-database-verification-contract-draft.md)
- [Verification and canonical hash contract](project-database-verification-and-hash-contract.md)
- [Source fingerprint and relocation policy](project-database-source-fingerprint-policy.md)
- [Lifecycle and completion policy](project-database-lifecycle-and-completion-policy.md)
- [Verifier implementation contract](project-database-verifier-implementation-contract.md)

## Next work

1. Complete the current cross-platform CI run, including Ruff and wheel/resource smoke checks.
2. Finish adversarial review of the new lifecycle and review-scope guards:
   - `src/aeyes/project/schema.sql`
   - `src/aeyes/project/database.py`
   - `src/aeyes/project/__init__.py`
   - `tests/test_project_database.py`
   - `tests/test_project_operations.py`
3. Complete remaining verifier coverage and add report/CLI adapters.
4. Run the full AEyes test suite after the focused foundation tests and package smoke checks are stable.
5. Validate on the user's Python 3.12.2 / Windows environment before calling the foundation integrated.
6. Review the resulting repository diff and schema contract before any workflow migration.
7. Keep existing workflow JSON/manifests untouched until migration is separately designed and approved.

## Open decisions to revisit before production use

- Final canonical JSON/hash payload format for frame sets, range selections, Handoffs, and Block Builder revisions.
- Whether editorial notes participate in Block Builder revision identity.
- Exact source fingerprint modes (sampled fingerprint, full SHA-256, or selectable).
- Shallow versus deep artifact verification defaults for large 4K movie projects.
- Which remaining lifecycle transitions should be enforced in SQL versus the application service layer; core operation/model/Pass 2 transitions are now guarded.
