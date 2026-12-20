# AEyes Project Database v1 — Artifact Inventory and Reconstruction Policy

**Status:** repository-output audit completed on `feature/project-database-foundation`; this document records observed behavior and a proposed v1 policy. It does not migrate or modify existing workflow outputs.

## 1. Governing principles

- The `.aeyes` SQLite database is the authoritative project record. A sibling `.assets` directory holds large binary payloads; the source movie remains external and is registered by source revision and location.
- Workflow manifests and summaries are compatibility exports/checkpoints, not competing long-term authorities. While legacy workflows still consume them, preserve them unchanged.
- Distinguish analytical evidence from rebuildable presentation/cache files. Re-running a model is not reconstruction of the original result.
- Missing external bytes do not erase the database record that explains what they were. A rebuild creates a new artifact/version and never silently overwrites historical evidence.
- Reconstruction planning is read-only. Execution, publication, and recovery are separate explicit operations.

## 2. Observed artifact inventory

### Source and project

| Current item | Role | Authority / retention | Rebuildability |
|---|---|---|---|
| `Movie.aeyes` | Project identity, source revisions, workflow records, review/editorial history, artifact registry | Authoritative; preserve | Not an artifact to rebuild. Back up as the project database. |
| `Movie.assets/**` | Managed image/video/report payloads | External payload store; role-specific | Depends on each registered artifact and recipe. |
| Source movie | Original media input | External source, pinned by immutable source revision | Never copied into the asset root by project creation. A missing source blocks source-dependent recipes. |

### Directed Scene Analysis (DSA)

| Current item | Role | Authority / retention | Rebuildability |
|---|---|---|---|
| `scene-specification.json` | User-authored scene scope, target description, filters, and exclusions | Input definition; promote its meaning into an immutable DSA target revision | Can be exported from the database after migration; do not infer it from model output. |
| `archive-manifest.json` | Canonical archive identity, movie/scene/sampling metadata, ordered frame schedule, paths and image digests | Archive provenance/index; preserve until all dependent runs and review history are migrated | Re-exportable from canonical frame records and artifact registry. |
| `frame-archive/*.jpg` | Canonical decoded frames shared by model runs, human review, and calibration | Retain as canonical evidence payloads; image hashes are recorded in the archive manifest | Reacquirable from the exact source revision, stream/PTS/time base and decode/normalization settings. Reacquisition is a new acquisition/artifact version; do not claim byte-identical output without verifying its digest. |
| `runs/<run>/run-manifest.json` | Model-run configuration, sessions, batch status, retry/resume state and aggregate counts | Operational checkpoint while the run is active; database workflow/operation records should supersede it | Summary can be exported from database records; active resume state must be migrated before the JSON can be retired. |
| `runs/<run>/responses/batch-*-attempt-*.json` | Exact request/response attempt, validation outcome and model metadata | Immutable analytical provenance; preserve every recorded attempt | Not reproducible as the same result. A new inference is a new invocation, not reconstruction. |
| `review/decisions.json` | Human Flag/Clear decisions and decision history | Human-authored ground truth; highest retention priority; migrate as append-only review events | Cannot be regenerated from model output. It can only be exported from preserved database review history. |
| `review/human-reference.json` | Reusable reference export derived from reviewed decisions | Derived export | Rebuildable from the canonical human decisions and archive identity. |
| `review/block-configurations/revision-*.json` | Immutable Block Builder editorial revision | Authoritative input to current Pass 2; preserve exact revision history until database migration | Re-exportable from immutable database revision and ordered CUT/KEEP decisions after migration. |

### Pass 1 legacy window workflow

| Current item | Role | Authority / retention | Rebuildability |
|---|---|---|---|
| `window-*.json` | Window analysis, observations, model interactions and raw responses | Canonical analytical record; preserve | Not reproducible as the same model result. |
| `cutsheet/frames/*.png` | Selected suspicious/qualifying/follow-up frame images | Evidence cache; retain while useful for review | Reacquirable from source plus recorded frame timestamps/PTS and decode settings. |
| `cutsheet/manifest.json` | Cutsheet frame index, window membership and reasons | Derived index | Rebuildable from window artifacts and the retained/reacquired image payloads. |
| `cutsheet/index.html` | Human-facing cutsheet page | Presentation export | Rebuildable from cutsheet manifest and images. |
| Response-error diagnostics | Malformed/failed response context | Diagnostic provenance; preserve when present | Not necessarily reproducible; a retry is a new model attempt. |

A cutsheet is configured per run. When enabled, its configured outputs are written before the completed window artifact is published, so they are part of that run's completion contract. They are not universally required for runs with cutsheets disabled.

### Pass 1 v3 movie workflow

| Current item | Role | Authority / retention | Rebuildability |
|---|---|---|---|
| `run-manifest.json` | Movie-level window plan, configuration revisions, sessions, per-window status and artifact references | Operational checkpoint while the run is active; database workflow/operation records should supersede it | Exportable from database state once all plan, revision and checkpoint details are represented there. |
| `window-*.json` | Validated window result, exact input manifest, submitted frame metadata, raw model response and per-frame assessments | Canonical analytical record; required for each completed window; preserve | Not reproducible as the same model response. |
| `attempts/window-*-attempt-*.json` | Failed/invalid request attempts and validation diagnostics | Preserve when present as invocation history. A successful first attempt is folded into the canonical window artifact and its temporary attempt file is removed after publication. | Not reproducible as the same attempt. |
| `review/evidence/*.png` | Evidence snapshots for qualifying/suspicious assessed target frames | Rebuildable review cache; currently persisted before the window is marked complete | Reacquirable from the exact source revision and submitted frame PTS/time base/dimensions. Does not require rerunning inference. |
| Evidence path metadata in window artifact | Links findings to their stable evidence image paths and submitted frame provenance | Database evidence/artifact relationship should be authoritative | Re-exportable from database findings and artifact records. |

### Pass 2

| Current item | Role | Authority / retention | Rebuildability |
|---|---|---|---|
| `review/pass2/<run>/blocks/*.json` | Per-block boundary evidence, scdet detections, vision candidate history, final start/end results and half-open CUT interval | Immutable analytical output; required for a block to be complete; preserve | Not reproducible as the same analysis without the original saved evidence. The database should store the analytical records and register the JSON as an export. |
| `pass2-manifest.json` | Pinned inputs/configuration, block statuses, resume/recovery state, preview/EDL status | Operational checkpoint while running or resumable; database Pass 2 and operation records should supersede it | Re-exportable from database records and per-block artifacts after migration. |
| `run-summary.json` | Compact final run/result summary | Derived export | Rebuildable from Pass 2 records, block results and downstream artifact status. |
| `cut-preview.mp4` | Edited preview containing KEEP footage inside the padded outermost CUT bounds | Optional downstream review artifact; not a prerequisite for boundary-analysis completion | Explicitly rebuildable from the immutable block artifacts and unchanged source movie using `tools/build_pass2_cut_preview.py`. Rebuilt media is a new artifact version. |
| Same-basename `.edl` beside source movie | Kodi EDL export of finalized half-open CUT intervals | User-facing export; protect existing user EDLs | Rebuildable from finalized CUT intervals. Export must retain the current explicit overwrite protection. |

## 3. Requiredness and retention policy proposal

The schema currently records an artifact's role, path, media type, size, digest, availability and retention class, but it does not yet define a versioned required-artifact policy. The following defaults are proposed for review and implementation:

| Class | Examples | Policy |
|---|---|---|
| Database-native analytical provenance (not an external artifact role) | DSA model invocation/request/response records; human assessments; finalized Block Builder decisions; Pass 2 boundary tasks/results/intervals | Store authoritative records in `.aeyes`. They are protected by database lifecycle/immutability rules and must never be replaced by a model rerun. Do not create duplicate required file artifacts merely to preserve these records. |
| External immutable analytical payloads | Pass 1 canonical window JSON while the legacy file workflow remains active; Pass 2 per-block JSON until its evidence is represented natively in the database | Preserve exact historical bytes as immutable artifacts during the compatibility period. After migration, database records become authoritative and JSON becomes an export unless a specific binary payload remains essential. |
| Canonical reusable evidence | DSA canonical frame JPEGs and their acquisition metadata | Retain while referenced by runs, reviews, calibration or reconstruction recipes. If missing, report the dependency and offer explicit reacquisition from the exact source revision. |
| Rebuildable evidence/cache | Pass 1 evidence PNGs, legacy cutsheet images | Missing bytes affect review convenience and rebuildability, not the validity of the analytical record, provided exact frame provenance remains. |
| Downstream derived output | Pass 2 cut preview, Kodi EDL, human-reference export | Optional relative to upstream analytical completion. Give each its own generation operation and artifact status. |
| Operational export/checkpoint | DSA/Pass 1/Pass 2 manifests and run summaries | Required by current legacy runners while active/resumable. Once database orchestration replaces them, manifests/summaries become reproducible exports. |
| Transient staging | Temporary files and unpublished outputs | Not registered as completed artifacts. Verifier/recovery reports them; it does not clean them up. |

A workflow's analytical completion must be based on its database-native records and required provenance, not the presence of every optional preview or HTML export. Artifact roles apply only to external payloads registered in the `artifact` table; database rows such as model responses, human decisions and editorial revisions are not artifacts. During migration, preserve current runner-specific completion behavior until equivalent database transactions exist.

## 4. Reconstruction recipe contract

The current schema provides one output artifact per `reconstruction_recipe`, plus artifact-to-artifact dependency edges. It rejects dependency cycles at insertion time. The application layer now includes a read-only planner and a narrow versioned recipe configuration envelope; stable production recipe types and handlers remain to be defined.

The schema rejects dependency cycles on insert, and the current verifier independently detects cycles in persisted graphs. A recipe should capture, at minimum:

- stable `recipe_type` and recipe schema/version;
- producing AEyes algorithm/code version and relevant external tool versions;
- exact output role/media type and expected relative destination policy;
- immutable database input identities (for example source revision, frame/acquisition IDs, model run, Handoff, Block Builder revision or Pass 2 run);
- ordered artifact input dependencies, represented by `artifact_dependency`;
- canonical JSON configuration containing exact parameters, stream/PTS/time-base data, normalization settings and deterministic ordering;
- whether output is expected to be byte-deterministic or only semantically equivalent.

The current `reconstruction_recipe` table does not have dedicated columns or foreign keys for source revisions and other database-native inputs. The implemented v1 approach is validated typed references in versioned recipe configuration JSON, with artifact bytes continuing to use `artifact_dependency`. The planner validates a small allowlist of database-native input kinds and their semantic pins. Keep this deliberately narrow; avoid a generic workflow engine.

### Planner outcomes

The implemented read-only reconstruction planner returns one of:

- **ready** — every declared input is present and verified, source identity is available, and an allowlisted handler capability is registered;
- **blocked** — a required input/source is missing, corrupt, mismatched, unverified or unavailable;
- **unsupported** — recipe type/version or handler is unavailable, the output path is unsafe, or the dependency graph is ambiguous/cyclic;
- **already available** — a valid output artifact already exists.

The plan should include the missing/corrupt output, selected recipe, all dependencies, blockers, expected output role/path policy, and the exact operation that would be needed. Planning must not write files or database rows.

## 5. Reconstruction planner contract

The first read-only planner is implemented in `aeyes.project.reconstruction` and exported through the project package.

### Recipe configuration v1

Recipe configuration is a JSON object with this deliberately narrow envelope:

```json
{
  "schema_version": 1,
  "database_inputs": [
    {
      "kind": "source_revision",
      "id": "immutable-record-id",
      "semantic_hash": "sha256-pin"
    }
  ],
  "parameters": {}
}
```

Only `schema_version`, `database_inputs`, and `parameters` are accepted at the top level. The planner never interprets commands, module paths, executable names, or callable references from recipe JSON. A trusted, allowlisted handler specification declares its supported configuration version, allowed parameter keys, accepted database-input kinds, and required tools.

Supported database-input kinds are `source_revision`, `frame_set`, `range_selection_revision`, `handoff`, `block_builder_revision`, and `pass2_run`. Inputs must belong to the same project, be in the required terminal/immutable state, and match their pinned semantic hash. Source revisions use a domain-separated hash over immutable identity fields; paths and mutable verification status are intentionally excluded. `database_input_hash()` exposes the deterministic pin calculation to recipe authors.

### Planning behavior

`plan_reconstruction()` is read-only and returns one item per registered recipe:

- `already_available`: the output is present and size-valid (or the stored availability state says available when no asset root is supplied).
- `ready`: a missing/corrupt output has exactly one allowlisted handler, valid configuration, matching database pins, available artifact dependencies, and all required tools.
- `blocked`: an input is missing/unverified, a dependency cannot currently be supplied, or a required tool is unavailable.
- `unsupported`: no handler is registered, configuration is invalid/unknown, the output path is unsafe, multiple recipes target one output, or a dependency cycle exists.

Missing artifact dependencies are evaluated recursively when another recipe can produce them. Cycles are detected before traversal so every participating output is marked unsupported. Supplying `asset_root` causes the planner to inspect safe paths and recorded sizes; `deep=True` additionally checks registered SHA-256 values. Without an asset root, only the stored availability state is available, and `unknown` blocks planning rather than being treated as missing.

The planner currently accepts handler capability specifications from trusted calling code. No production recipe handlers, executor, output staging, or publication workflow exists yet. A `ready` plan means its declared prerequisites and handler capabilities validate; it does not mean that an executor is installed or that rebuilding has occurred. Planning does not write database rows or files.

## 6. Important schema/service gaps discovered

1. No versioned required-artifact-role policy exists yet. The verifier checks registered paths, sizes and (in deep mode) recorded SHA-256 values, but does not decide whether a missing role makes a workflow incomplete.
2. The verifier checks persisted recipe graph/configuration integrity. The planner additionally validates allowlisted database-native references, semantic pins, handler capabilities and required tools.
3. Schema-level artifact dependencies remain binary artifact-to-artifact edges; immutable database-native inputs are separately pinned in recipe configuration JSON.
4. No production recipe handler, dispatcher, executor, atomic staging, or immutable publication workflow exists yet. Never execute arbitrary code or shell commands from recipe JSON.
5. Manifests are still needed by current runners for resume. Database integration must replace their checkpoint semantics before treating them as disposable exports.
6. Current source-revision registration (including changed-encode supersession) is implemented in `register_source_media()` and covered by `tests/test_project_source.py`.

## 7. Safe implementation sequence

1. Finalize the required-role policy and assign stable artifact role names to the observed outputs above.
2. Implement the first allowlisted deterministic recipe handlers (start with JSON exports and Pass 2 preview/EDL); never execute arbitrary recipe instructions.
3. Add atomic staging, output verification, new artifact-version publication and operation history.
4. Integrate planner output into a concise read-only project CLI command, with no implicit execution.
5. Only then plan integration of DSA, Pass 1 and Pass 2 writers with the project database. Existing workflows/manifests remain untouched until that migration is deliberately designed and tested.

## 9. Reconstruction execution contract

The first executor's safety and recovery contract is specified separately in [Reconstruction Execution Contract](project-database-v1-reconstruction-execution-contract.md). The first vertical slice is deliberately a deterministic database-derived Pass 2 cut-interval JSON export. It validates the end-to-end publication lifecycle without rerunning analysis, decoding the source movie, or changing any existing workflow.

The execution contract uses a versioned `project_operation.state_json` checkpoint, private per-operation staging, content verification, no-overwrite publication, and a final SQLite transaction that registers the immutable artifact/recipe provenance and completes the operation. Recovery is explicit; the verifier remains read-only. This does not yet establish required-artifact roles or analytical completion rules.

## 8. Non-goals for this phase

- No changes to DSA, Pass 1, Block Builder or Pass 2 runtime behavior.
- No automatic deletion, cleanup, or repair.
- No model reruns as a substitute for missing historical model responses.
- No cloud storage or movie upload.
- No migration of existing JSON manifests in this audit step.
