# AEyes Project Database v1 — Lifecycle and Completion Policy

**Status:** initial database-level lifecycle rules implemented in the reconstructed v1 schema; parent DSA/Pass 1 workflow lifecycle and application orchestration remain incomplete.  
**Scope:** clarify the difference between a durable workflow request, an execution operation, model attempts, and analytical completion. This document deliberately specifies transition principles before mapping them onto the exact status enums in the scratch DDL.

## 1. Keep four lifecycles separate

A single status field must not try to describe all of these:

1. **Workflow intent** — a DSA request, Pass 1 scan, or Pass 2 run exists and identifies what work is requested.
2. **Execution operation** — a resumable attempt to perform work is queued, running, interrupted, or terminal.
3. **Model run/invocation** — a configured model execution and its individual request/response attempts.
4. **Analytical outcome** — which frames were actually assessed, which coverage is complete, and whether the requested analysis is complete.

This separation prevents an operation that crashed from making the underlying request disappear, and prevents a model invocation returning successfully from being mistaken for complete movie coverage.

## 2. General transition rules

Use these rules across lifecycle-bearing records:

- State changes are explicit and validated against an allowed transition graph.
- Terminal states are not silently reopened. A new execution attempt or a new revision is created when work must be repeated.
- Record timestamps and the reason/actor for terminal transitions.
- A process crash is not a successful failure or completion. It leaves an operation requiring recovery/reconciliation.
- Recovery must inspect persisted inputs/outputs and may resume only from a known-safe checkpoint. It must not guess that partially written artifacts are complete.
- Cancellation is distinct from failure and interruption.
- Database constraints enforce simple invariants and immutable identity; a transaction-aware application service coordinates multi-record transitions. Triggers should guard critical ownership/immutability, not encode a sprawling orchestration engine.

## 3. Workflow intent records

### DSA request and Pass 1 scan

These records represent the durable requested analysis scope, not one process invocation.

Proposed conceptual lifecycle:

`created → active → completed`

with terminal alternatives `cancelled` and `failed`.

- `created`: scope/configuration/input set is recorded and validated, but execution has not begun.
- `active`: at least one operation has started; work may be partially complete.
- `completed`: all required input coverage has reached a valid terminal outcome under the workflow's completion policy.
- `cancelled`: explicitly abandoned by the user/operator; partial results remain inspectable but are not represented as complete.
- `failed`: the workflow cannot continue because of a non-recoverable configuration, source, or processing error.

A transient worker crash should not mark the workflow failed. The request/scan remains active or recovery-pending while its operation records explain what happened.

Do not equate "no positive finding" with completion. For DSA, a valid Boolean assessment is target-specific. For Pass 1, a frame is clear for the applicable categories only when the scan's required coverage is complete and no positive finding exists for that scope.

### Pass 2 run

A Pass 2 run is an immutable analytical request pinned to one ready Handoff and one finalized Block Builder revision. Its execution may be resumed, but its source/Handoff/Block Builder identity cannot be retargeted.

Completion requires all required boundary tasks to have a terminal analytical outcome and the cut intervals to be internally consistent. A preview-rendering failure should not erase or invalidate already completed boundary analysis; preview is a separate downstream artifact/operation.

## 4. Execution operation lifecycle

A `project_operation` represents one resumable execution activity, not the workflow's overall truth.

Proposed conceptual states:

- `queued`: durable operation created; no worker has claimed it.
- `running`: a worker owns the operation and may persist checkpoints.
- `interrupted`: execution stopped unexpectedly or the process disappeared before a terminal commit.
- `completed`: operation's declared outputs and checkpoint are committed and verified.
- `failed`: operation ended with a recorded non-recoverable error.
- `cancelled`: operation was explicitly cancelled.

Allowed transitions:

- queued → running or cancelled
- running → completed, failed, cancelled, or interrupted
- interrupted → running (resume after recovery validation), failed, or cancelled
- terminal states → no further transition

If an operation needs a fresh attempt rather than safe resumption, create a new operation linked to the same workflow intent. Do not recycle a terminal operation row.

An operation's completion means only that its declared work unit finished. It does not automatically mean the parent model run, scan, or Pass 2 workflow is complete.

## 5. Model run and invocation lifecycle

### Model run

A model run is the configured analysis execution over a sealed input frame set and exact workflow scope. Its identity/configuration is immutable.

Conceptual states:

- `created`: configuration and input set pinned.
- `running`: at least one invocation/processing operation has begun.
- `completed`: every input frame has a terminal processing outcome and the run satisfies its declared coverage policy.
- `partial`: processing stopped with some frames assessed and some unresolved, but the partial results are intentionally retained.
- `failed`: no safe continuation is possible due to a non-recoverable run-level failure.
- `cancelled`: explicitly stopped.

Do not mark a model run completed merely because the final API call returned successfully. Completion is derived from the input set and per-frame processing outcomes.

### Invocation

Each `model_invocation` is one exact request/response attempt. Its request, response, model identity, and validation outcome become immutable once finalized.

A retry is a new invocation, not a transition that overwrites the previous invocation. The run may therefore retain failed/invalid attempts alongside a later valid assessment. This does not reintroduce retries into Pass 2 boundary resolution; it describes the general provenance model for model calls where a workflow explicitly permits multiple attempts.

## 6. Frame processing and coverage policy

Use a small, explicit vocabulary for per-frame processing outcomes. The exact enum names should align with the DDL, but the meanings must remain distinct:

| Meaning | Counts as assessed? | Counts as terminal for run completion? |
|---|---:|---:|
| Valid assessment produced | Yes | Yes |
| Intentionally skipped by declared policy | No | Yes, only if policy explicitly allows it |
| Unsupported input/frame | No | Yes only when explicitly classified as an accepted exclusion |
| Model/decoder/validation failure | No | No |
| Not attempted / still pending | No | No |

A valid DSA `visible=false` assessment is still an assessment of the exact target; it is not a global "clear" conclusion.

For Pass 1, successful coverage with no positive finding is clear only for the applicable category/taxonomy scope. A skipped, unsupported, failed, or unprocessed frame must never be silently converted into clear.

The schema should store enough information to distinguish intentional exclusion from execution failure: a stable reason code, optional explanatory detail, and the policy/version that authorized the exclusion.

## 7. Pass 2 boundary-task completion

Keep analytical outcomes distinct from execution errors:

- A task may resolve to a scene-detection boundary.
- A task may resolve to a vision-selected boundary.
- If the search completes but no acceptable vision boundary is found within the Block Builder-defined range, use the original Block Builder KEEP frame as the specified fallback.
- A decoder/model/validation failure is not the same as a completed search with no acceptable candidate. It must remain an execution error or unresolved task until explicitly handled; do not silently label it as the normal fallback.
- No confidence outcome and no boundary-search retry state are introduced.

A Pass 2 run is analytically complete only when each required start/end task has either a valid detected/vision boundary or the defined Block Builder KEEP fallback, and resulting cut intervals pass validation.

## 8. Atomic transitions and concurrency

Application services should update related rows in one transaction:

- claiming an operation and recording its worker/lease;
- committing an invocation and its frame outcomes;
- recording assessments and updating coverage;
- finalizing a Handoff or Block Builder revision;
- completing Pass 2 boundary tasks and cut intervals;
- marking a parent workflow complete after checking all required child work.

Use compare-and-swap predicates on the prior status (and, where useful, a version counter) so two workers cannot both claim or finalize the same work. SQLite write transactions should be short; long decoding/model inference happens outside the transaction, with durable checkpoints committed between work units.

## 9. Verifier responsibilities

The read-only project verifier should report, not repair:

- parent workflows marked complete while required frame coverage or child tasks remain unresolved;
- operations left running beyond their lease/heartbeat or in interrupted state;
- model runs marked complete with non-terminal input frames;
- skipped/unsupported frames lacking an allowed reason/policy;
- Pass 1 "clear" interpretations that rely on incomplete coverage;
- Pass 2 completion with unresolved boundaries or invalid cut intervals;
- timestamps/status combinations that are impossible under the transition graph.

A separate recovery command may reconcile interrupted operations after inspecting their checkpoints and staged outputs. Recovery must be explicit and auditable.

## 10. Decisions to settle before implementation

1. Which intentional skip/unsupported conditions are acceptable terminal outcomes for DSA and Pass 1, and whether any are allowed by default.
2. Whether a partial model run is a first-class state or represented as a completed run with incomplete coverage (recommendation: preserve an explicit partial state).
3. Whether request/scan lifecycle states are stored directly or derived from child runs/operations (recommendation: store a durable parent state, but calculate completion only from child coverage).
4. Operation lease/heartbeat fields and stale-worker detection policy.
5. Which exact transition guards belong in SQL triggers versus the Python service layer.

Until these decisions are resolved, do not change status enums or add triggers based only on this proposal. First map the current prototype's exact CHECK constraints and update/delete triggers to this conceptual contract, then add tests for every allowed and rejected transition.


## 11. Initial v1 mapping now implemented

The reconstructed schema maps the core operation/model/Pass 2 rules as follows:

- New `project_operation` rows start `queued`. A `running` operation must carry a non-empty worker owner, heartbeat, start time, and expiry later than its heartbeat. Lease fields are cleared on leaving `running`. Only an `interrupted` operation may resume in place, and its attempt number must increment by exactly one. Completed/failed/cancelled operations are immutable and cannot be deleted.
- New `model_run` rows start `pending`; identity/configuration is immutable. A `completed` run requires a sealed input set and completed coverage for every input frame. Skipped/unsupported/failed coverage does not count as completed. `partial` requires both some completed frames and some unresolved frames. No skip/unsupported policy is accepted by default. Terminal runs are immutable.
- A model invocation is one `submitted` attempt followed by exactly one terminal state (`completed`, `invalid`, or `execution_failed`). Invocation and frame-processing history cannot be deleted or reopened.
- Frame acquisitions are immutable identity records with one allowed `pending` to `acquired`/`failed` outcome. Actual decoder/PTS/artifact outcome fields can be finalized during that transition.
- Pass 2 has explicit run and boundary-task states. Tasks are defined before execution, resolve once from one immutable result, and cannot be retargeted. Vision results require invocation provenance from a completed Pass 2 vision model run. Completion requires all tasks resolved, one start/end task pair per cut interval, valid stream time bases, timestamps, and a result hash.
- Immutable definitions, assessments, review decisions, range revisions, finalized Handoffs/Block Builder revisions, Pass 2 results, and reconstruction provenance have update/delete guards.

The database verifier now reports expired/invalid operation leases, interrupted operations, incomplete model-run coverage, unauthorized skipped/unsupported coverage, and Pass 2 configuration/result hash mismatches.

### Deliberate limitations

Parent states follow the linked model run. Recovery requires an explicit request. The Pass 2 interval JSON is optional. Role mappings and versioned exclusions for future workflow adapters remain open.


### Worker service API

The first application-facing lease layer is implemented in `aeyes.project.operations`:

- `claim_operation` claims queued work. A validated generic resume increments the attempt. Reconstruction resumption is reserved for `recover_reconstruction`.
- Supply `attempt_number=lease.attempt_number` to heartbeat and finish. Omission identifies the first attempt only. The service acquires the writer reservation before sampling time.
- Generic finish clears an owned live lease. Only the registration transaction can advance reconstruction to registered and complete it.
- `interrupt_expired_operation(...)` explicitly moves an expired running operation to interrupted. It does not restart work.
- These helpers use SQLite savepoints so they preserve an outer caller transaction rather than committing it.

Checkpoint versions are bound to their operation type. Only v2 permits recovery of an incomplete reconstruction. See the [recovery matrix](project-database-v1-reconstruction-recovery.md).


### DSA and Pass 1 parent workflow linkage

The v1 schema now requires each DSA model run to reference exactly one pending DSA request, and each Pass 1 model run to reference exactly one pending Pass 1 scan. Each parent pins the exact project, source revision, immutable target/profile revision, and sealed input frame set. A parent cannot be retargeted or deleted. Model-run state transitions automatically synchronize the parent status; direct status changes that disagree with the linked run are rejected. Requests/scans without a model run may only terminate as failed or cancelled.

The model-run table enforces one-to-one linkage to DSA requests and Pass 1 scans. Pass 2 remains a distinct parent workflow and is linked through its own Pass 2 run identifier.

## Evidence closure for the project layer

A submitted invocation belongs to a running model run. Its assessed frames
require matching acquired inputs. DSA and Pass 1 completion checks the original
response against the submitted frame IDs in input order. DSA requires a Boolean
and reason. Pass 1 requires exact category findings with assessments and reasons.
An empty array can establish a clear only in a valid completed response.
Late findings and coverage changes are forbidden. Preserve invalid attempts.
The current project fixture uses canonical frame IDs. A future adapter must
map opaque model IDs and context frames explicitly and prove parser equivalence
before writing production evidence. No legacy model behavior changes here.
