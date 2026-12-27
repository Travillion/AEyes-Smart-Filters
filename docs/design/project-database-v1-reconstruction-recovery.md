# Explicit Pass 2 reconstruction recovery

## Decision matrix

The existing v1 JSON omits the identities retained by the live process. A
restart loses that evidence. An operator can investigate an incomplete v1
operation or explicitly start a separate reconstruction. No existing operation
is upgraded, no file is adopted, and no phase is inferred from directory contents.

| Durable checkpoint | v1 after restart | v2 evidence required in addition to the common checks | Explicit result |
|---|---|---|---|
| prepared | Blocked | Same pinned root, no operation directory, no destination, valid original recipe and completed result | Reclaim for fresh exclusive staging in the new attempt. Any partial directory requires investigation. |
| staged | Blocked | Same original attempt directory chain and single-link payload as the committed stage evidence. Check the intended bytes, schema and provenance. No destination or publication candidate. | Reclaim, verify, and persist verified. Return the live verification result for explicit publication. |
| verified | Blocked | Same stage evidence and verified length and digest. No destination or publication candidate. | Reclaim and return a fresh live verification result. An occupied destination, even if identical, may be another writer's file. |
| published | Blocked | Committed exclusive installation evidence, same destination chain and single-link file identity, pinned size and digest, exact schema and current provenance. No competing registration. | Reclaim and register in the same transaction. Never regenerate or publish. The independent staged copy is not an input. |
| registered | Reconcile only | Completed operation and consistent immutable artifact and recipe records. No live lease. | Return already registered without a claim or writes. Registry history survives missing or changed caches. Report inconsistent records for investigation. |

Common checks for a transition include strict operation type and checkpoint
version, operation/project/output identity, attempt and staging namespace,
expired running lease or explicit interruption, trusted application root and
destination, original recipe, source revision, Handoff, Block Builder and
recomputed Pass 2 pin. Reopen required objects through pinned directories.
Reject unsafe links, substitutions, changed bytes, extra dependencies and
registry conflicts. Active leases and malformed or unsupported states block
the call. Preserve all files. Roll back the entire recovery transaction on error.

## Versioned evidence design and validation

The opt-in operation type `artifact_reconstruction.v2` uses the existing
`project_operation.state_json` column. New operations default to v1. The v2
envelope adds four fields without changing the SQLite schema or recipe format.

- `attempt_number` must match the operation row. Only a validated re-claim can
  change it. Only an empty prepared attempt can change its staging namespace.
- `origin_pin` binds the original operation, project, recipe, source, semantic
  input, allocated output and pinned asset root at preparation.
- `stage_pin` is first recorded at staged, after exclusive creation and flush.
  Bind the origin, original staging path and parent identities, native file
  identity and intended content. Preserve it across subsequent phases.
- `publication_pin` is first recorded at published, after exclusive install
  and reopen. It binds the original staging evidence, destination, parent
  identities, native file identity and verified content. Never synthesize this evidence from a path
  found after restart.

The pins use versioned, domain-separated hashes of independently observed
metadata. The trusted local database records the earlier observations. The
hashes neither authenticate an attacker-controlled database nor prove ownership
of an arbitrary file. No absolute path or open handle becomes durable authority.
A copied root, unstable filesystem identifiers or insufficient evidence must fail
closed. No explicit recovery path may call an analysis workflow, delete files or
overwrite a destination.

## Validation criteria

1. A fresh process can re-observe native identities for unchanged objects.
   A byte-for-byte copy, replaced parent or additional hard link fails.
2. A crash between exclusive install and SQLite commit leaves verified plus
   an occupied path. Neither v1 nor v2 can adopt that file.
3. New claims serialize against competing claims and live registration. An
   injected failure must preserve the previous checkpoint, lease and files.
4. Reconciliation of completed operations must be idempotent and independent
   of staged or published cache availability.

## Revalidation boundary

Recompute the source and editorial chain on a fresh snapshot before reclaim.
A completed registration must reconcile with its exact artifact and new recipe.
Missing optional bytes do not reverse that completion. Use the attempt number
on the lease returned by recovery for heartbeat and finish. A worker name may
be reused and is insufficient alone. Checkpoint verification cannot claim work.
Existing managed Windows directories require the protected owner-only DACL.
Ambiguous short or normalized Windows locators block cleanup. Retain the payload
on systems without supported handle-only disposition.

## Calling the service

Choose `recoverable=True` on `prepare_reconstruction` before starting a new
operation. This records evidence only. It never schedules recovery. Ordinary
v1 operations and existing project files require no changes.

After a process restart, explicitly call
`recover_reconstruction(connection, project_id, operation_id, worker_id, asset_root=root)`
on an idle connection. Supply the same trusted root. The return value is a
`RecoveryResult` with `action`, `checkpoint` and optional `lease`.

- `resume_staging` returns the renewed prepared checkpoint and a new lease.
  Pass that lease to `stage_reconstruction` when ready to proceed.
- `resume_publication` returns the new lease and a live `VerifiedCheckpoint`.
  Pass both to `publish_reconstruction` explicitly. Publication still uses
  exclusive native installation and revalidates its inputs.
- `registered` reports that the service validated the prior publication and
  committed registration and completion. It did not regenerate or republish.
- `already_registered` reports matching durable history. It makes no claim
  about current cache availability. Use the read-only verifier for that.

A single `BEGIN IMMEDIATE` serializes validation, interruption of an expired
worker, validated re-claim, attempt compare-and-swap and any phase transition.
An interruption with cleared lease fields is also eligible. Incomplete work
cannot be reclaimed from a queued, terminal or actively leased operation.
A prior lease cannot advance the new attempt, even for the same worker ID.
Claims can repeat if the new process also stops. Failures raise an exception
and leave the previous durable state available to inspect. Do not retry by
editing a checkpoint, moving a file or trusting an occupied name.

### Evidence limits

The root and parent pins include the normalized absolute path components and
native device and file IDs inside the hash. The file pins additionally bind
the native file ID, change time on Linux or creation time on Windows Python
3.12, length and content digest. Capture and recheck timestamps with open
handles. A relocated project, changed mount or different identity reporting
can therefore require investigation even for unchanged bytes. No claims
are made about recovering a maliciously rewritten database, cloned filesystem
identifiers or unsupported filesystems.

The initial proposal was tested with independent Python processes on Ubuntu
and Windows before enabling the opt-in format. Regression tests also terminate
a writer immediately after each checkpoint commit and before the publication
commit, wait for actual lease expiry and reopen the on-disk database. Further
cases exercise concurrent connections, interruption during registration,
stale plans, directory replacement, hard links, junctions, changed pins and
duplicate JSON keys.

## Cleanup interruptions

Recovery never removes files. The `already_registered` result confirms durable
history even when an export is missing. It cannot authorize cleanup. Use the
[separate assessment and cleanup calls](project-database-v1-reconstruction-execution-contract.md#explicit-staging-cleanup)
only for one identified operation at a time.

| Observation on a fresh assessment | Action |
|---|---|
| Incomplete, interrupted, failed, malformed, unproven v1 or inconsistent registration | Block. Preserve every remnant for investigation. |
| Committed v2 registration, validated export, exact original staged payload and no other entries | A new explicit request may revalidate and remove the payload if handle-only deletion is supported. |
| Worker exits before disposition or a competing request holds a handle | Retry explicitly from a fresh assessment. Never assume the earlier checks still hold. |
| Worker exits after disposition, leaving the attempt empty | Report `absent` and retain the directories. No second deletion or ownership claim. |
| Missing or replaced parents, unknown entries, changed export or changed payload | Keep the remnants and report the block. Never search for substitutes. |

The file removal has no corresponding SQLite transition. A crash cannot roll back
a successful disposition or invalidate the completed operation. A new request
uses current observations and never infers success from an earlier return value.
