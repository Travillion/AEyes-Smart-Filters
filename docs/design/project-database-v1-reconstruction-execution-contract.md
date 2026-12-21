# AEyes Project Database v1 — Reconstruction Execution Contract

**Status:** execution contract. Explicit Pass 2 reconstruction is implemented through the `registered` checkpoint and `completed` operation status. Explicit recovery is available for new opt-in v2 operations. A separate cleanup service can assess completed v2 operations and remove a proven temporary payload on supported local NTFS volumes.  
**Branch:** `feature/project-database-foundation`

This contract follows the read-only planner. It defines how an allowlisted handler may turn a `ready` plan into one immutable registered artifact without allowing recipe data to execute code, overwrite evidence, or silently repair project state.

## 1. Scope and safety boundary

The first executor is intentionally narrow:

- It executes one registered recipe at a time.
- The recipe type resolves only through a Python handler registry owned by trusted application code.
- Recipe JSON is data only. It cannot name imports, functions, shell commands, executables, output paths, or arbitrary filesystem locations.
- The handler receives a validated, typed context and returns bytes plus a declared output description. It does not write to the final destination or mutate SQLite directly.
- The executor owns the operation lease, staging, verification, publication, artifact/recipe registration, and operation completion.
- The executor revalidates every input immediately before generation. A read-only plan is advisory and can become stale.

No existing DSA, Pass 1, Handoff, Block Builder, or Pass 2 workflow is invoked or migrated by this executor.

## 2. First vertical-slice handler

The supported export derives Pass 2 cut intervals directly from the database.

- Input: one completed `pass2_run`, pinned by its existing result hash.
- Payload: ordered cut intervals and their exact rational stream-time-base values, with stable identifiers and a versioned export schema.
- Output: UTF-8 JSON with canonical key ordering, compact separators, no NaN/Infinity, and a final newline policy fixed by the export schema.
- Classification: derived/export output, not required for analytical completion and not canonical evidence.
- No video decode, model call, external executable, or source-movie copy is required.

This is a deliberate plumbing test: it exercises database-native semantic pins, a trusted handler, deterministic output bytes, staging, digest verification, immutable publication, and artifact registration without risking historical analytical evidence. A Kodi EDL writer or frame reacquisition handler can follow only after this vertical slice proves the executor lifecycle.

The pure builder is implemented as `aeyes.project.build_pass2_cut_interval_export()`. It accepts a database connection and completed Pass 2 run ID, recomputes the Pass 2 semantic result hash from the persisted boundary and interval rows, rejects a mismatch, and returns canonical UTF-8 JSON bytes. Exact seconds are represented as reduced integer numerator/denominator pairs rather than floating-point values. The trusted capability declaration is `PASS2_CUT_INTERVAL_EXPORT_HANDLER_SPEC`; neither component writes to disk or changes the database.

### Preconditions verified throughout execution

The sole handler accepts one completed Pass 2 run, strict JSON with unique keys,
empty or absent parameters, zero artifact dependencies and the exact optional
export role and media type. Recompute ordered range membership, Handoff links,
builder decisions, configuration and result. Each CUT block needs a start and
end task bounded by adjacent KEEP frames. Pairs follow editorial order. Require
the selected PTS to match interval endpoints and never include KEEP in a cut.
An actual fallback must select the specified KEEP. A missing outer limit or a
start fallback that includes KEEP cannot be represented safely by this v1
half-open export. Block those cases without modifying editorial decisions.
The original semantic hash domain is unchanged. Export bytes include local
record IDs and have their own length and SHA-256. The upper bound is 16 MiB.

## 3. Operation checkpoint envelope

The existing `project_operation.state_json` is the durable checkpoint location for this executor. Define a strict, versioned envelope for operation type `artifact_reconstruction.v1`:

```json
{
  "schema_version": 1,
  "kind": "artifact_reconstruction",
  "phase": "prepared",
  "recipe_id": "…",
  "output_artifact_id": "…",
  "relative_path": "exports/pass2/…json",
  "role": "pass2.cut_intervals.export",
  "media_type": "application/json",
  "byte_length": null,
  "sha256": null,
  "staging_path": ".staging/<operation-id>/<attempt>/payload.tmp"
}
```

Allowed phases:

1. `prepared`: operation, recipe/output identities, final relative path, role, media type, and staging path are fixed before bytes are written.
2. `staged`: handler bytes have been written to a newly created staging file and flushed.
3. `verified`: byte length and SHA-256 have been calculated and validated; those values are now pinned in the checkpoint.
4. `published`: the final path exists and its bytes match the pinned size and digest.
5. `registered`: artifact and recipe provenance are committed and the operation is completed in the same SQLite transaction.

Checkpoint updates must be compare-and-swap transitions under the active operation lease. Unknown keys, unknown phases, wrong operation types, absolute paths, traversal components, or paths outside the operation's dedicated staging namespace are rejected. The checkpoint contains no executable instructions.

### Opt-in v2 envelope

See the [recovery matrix and evidence contract](project-database-v1-reconstruction-recovery.md).
The default v1 format is unchanged. With `recoverable=True`, the operation type
is `artifact_reconstruction.v2` and `schema_version` is 2. The envelope adds
`attempt_number`, `origin_pin`, `stage_pin` and `publication_pin`. The origin
is required from preparation. The other pins are null until the staged and
published transitions respectively. Each pin is a lowercase 64-character
hex digest. A recorded pin is immutable. The verified length and digest
remain separate fields first set at verification.

A validated recovery claim increments both attempt counters under the same
writer lock. Only an empty prepared operation may receive a fresh staging
namespace. Once a payload is staged, the original staging path remains fixed
regardless of which later attempt owns the lease.

## 4. Execution and publication sequence

1. Re-run the planner against the current database and asset root. Require the exact recipe/output item to remain `ready`; validate its handler and configuration again.
2. Create a queued operation with a fresh operation ID and the strict `prepared` checkpoint. Claim its lease.
3. Resolve all pinned database inputs again and compare semantic hashes. Resolve artifact dependencies and verify their recorded size/digest. Snapshot the relevant source/recipe identities.
4. Ask the trusted handler for bytes. Enforce output size limits and media-type/role contract before writing.
5. Create the staging file exclusively under `.staging/<operation-id>/<attempt>/`. Never follow symlinks or reparse points. Write, flush, and fsync the file; then checkpoint `staged`.
6. Reopen the staged file, calculate byte length and SHA-256, validate the output schema/content, and checkpoint `verified`.
7. Publish without replacing an existing file. Use an atomic same-filesystem no-overwrite primitive (for example, an exclusive hard-link publication where supported). If the platform/filesystem cannot provide the required no-overwrite guarantee, fail closed rather than falling back to a racy existence-check-plus-rename. Reopen the published path and verify size and digest; then checkpoint `published`.
8. In one short SQLite transaction, revalidate the active lease and all pinned identities, insert the immutable artifact record with `availability_status='available'`, insert immutable recipe provenance and dependency edges, set checkpoint phase to `registered`, and finish the operation as `completed`.
9. Stop after registration. Cleanup is a separate explicit request and cannot change registration or completion.

The final path is selected by trusted role/path policy and generated artifact identity, not by recipe JSON. A new rebuild receives a new artifact ID and a new immutable destination; it never updates or replaces an older artifact record or payload.

### Ownership and completion

Heartbeat and finish compare operation, worker and attempt under a writer
reservation before testing expiry. Omitted attempts mean attempt one.
Recovery alone may reclaim a reconstruction. Generic checkpoint calls cannot
advance to registered. Only registration may finish reconstruction successfully.
On Windows verify the current token owner and protected owner-only inherited
access policy of every managed child directory on its pinned handle.
A substituted, ambiguous or inaccessible parent blocks the action.

### Registration boundary

The registration service takes the live publication result, the latest worker lease
and the same trusted asset root. The result retains the file and directory identities
observed during publication. These are process-local checks. They do not extend
the v1 checkpoint or authorize recovery from a serialized checkpoint.

Registration acquires a SQLite writer lock before reading current state. It requires
the current validated attempt, a matching unexpired lease, the exact published
checkpoint, and an unused output ID and path. It opens the existing destination
under pinned ancestors, validates the file identity, size, digest, role, media type
and schema, and independently checks Pass 2 provenance and the pinned result hash.
It holds the file and directory handles through commit and rechecks the bytes after
the operation writes. The transaction cannot prevent subsequent filesystem changes.

The original recipe continues to describe its original output. The checkpoint
retains that recipe ID and the new artifact ID. The new immutable recipe has
a fresh ID, the new artifact as its output, and the same validated type and
configuration. Dependency edges describe actual input artifacts. The first
handler consumes only a pinned database run, so the new recipe has no edges.
The service rejects any artifact input for this handler.

Only a single commit makes the available artifact, new recipe, registered
checkpoint and completed operation visible. Errors roll back all four writes.
The service leaves both the final and staged files in place.

## 5. Crash recovery and orphan policy

Recovery is an explicit service call. Incomplete v1 operations lack durable
ownership evidence and remain blocked. Completed registration is authoritative
for both versions. For v2 the following rules apply.

- Crash before publication: the registered operation checkpoint identifies its private staging path. Recovery may resume only after validating the checkpoint, current inputs, lease expiry, and staged bytes.
- Crash after the filesystem install but before checkpoint commit: the checkpoint can still be `verified` with a file at the intended destination. Preserve both paths for explicit investigation. An occupied destination alone does not prove this operation created it.
- Crash after the `published` checkpoint but before artifact registration: the checkpoint is `published`; recovery verifies the exact final path, byte length, and digest, then completes the registration transaction. It does not regenerate or overwrite the file.
- Crash after registration commit: the artifact row and completed operation are authoritative. A separate cleanup request must prove both the final artifact and the temporary file before deleting anything.
- Unregistered files that cannot be tied to a valid operation checkpoint are orphans. Orphan scanning remains future work. The service never deletes or adopts these files.

The recovery service never runs on opening a project, verifying, planning or running analysis. The verifier remains read-only. An interrupted operation is never resumed merely because its lease expired; the checkpoint and staged/published output must be validated before `claim_operation(..., resume_validated=True)`.

### Explicit staging cleanup

Call `assess_reconstruction_cleanup(connection, project_id, operation_id, asset_root=root)`
on an idle connection for a read-only assessment. A committed SQLite snapshot
and existing files are sufficient. No directory is created. The returned
`CleanupAssessment` gives the status, exact asset-relative staging path when
trusted, `eligible_files`, `evidence`, `blocked` paths and reasons, and
`removed_files`. A block without a path means no checkpoint path could be
trusted. Only inspect the requested operation. List unknown entries by name,
leave them in place and never descend into them.

Call `cleanup_reconstruction(connection, project_id, operation_id, asset_root=root)`
separately. It always assesses first. It takes no caller-selected file path
or cached authorization. For an eligible candidate, acquire `BEGIN IMMEDIATE`
and repeat the checks under that lock using fresh handles. Require the same
evidence. Neither call updates SQLite. Planning, opening, verifying, executing,
registering and recovering never invoke cleanup.

1. Require a completed, lease-free, registered v2 operation. Recheck the
   original recipe, source and Pass 2 semantic pins, independent output
   recipe, dependencies and artifact. Require availability of the registered
   Pass 2 JSON export. Reopen it under the pinned destination directories,
   check native identity, size, digest and canonical schema including the
   exact intervals. Require the same root and origin as at preparation.
2. Only consider `.staging/<operation>/<original-attempt>/payload.tmp`.
   The namespace can predate a recovered lease. Require exactly that attempt
   under the operation and exactly that file in the attempt. Validate the
   stage pin, the parent chain, independent single-link file identities
   and identical verified bytes. Reject symlinks, reparse points, substitutions,
   extra data streams and overlapping registered paths.
3. On a fixed local Windows NTFS volume hold all ancestors and the export
   against replacement. Open the payload exclusively with read and delete
   access. Recheck the open objects and directory inventory. Request
   `FileDispositionInfoEx` with delete and POSIX semantics on that handle.
   A failed disposition has no pathname fallback.
4. On Ubuntu retain the payload even when the evidence matches. Linux
   `unlinkat` does not support `AT_EMPTY_PATH` for deletion by file descriptor.
   A pinned parent still permits a different object to take the final name
   after a check. Report this platform block with the verified evidence.
5. Never delete a directory. The v2 stage pin combines the file and its
   ancestor identities. Once the payload is absent it cannot independently
   establish directory ownership. See the [interruption cases](project-database-v1-reconstruction-recovery.md#cleanup-interruptions).

## 6. Required invariants

- No handler writes outside the provided in-memory/output contract.
- No recipe-supplied path, command, import, or callable is executed.
- Input hashes and artifact dependencies are rechecked at execution time.
- Every staging and final path is contained within the configured asset root and rejects symlinks/reparse points.
- The managed layout uses regular files and directories. Execution must work without symlink creation privileges or elevation.
- Staging files are created exclusively and final publication is atomic and no-overwrite.
- Output bytes are checked against the handler's declared schema and pinned digest before registration.
- Artifact identity/content metadata, recipe rows, and dependency edges remain append-only.
- Availability observations may change; artifact identity, relative path, role, size, and digest do not.
- Operation checkpoints are versioned and validated; opaque, ad hoc `state_json` is not accepted for reconstruction operations.
- A failed operation preserves diagnostic state and never marks an output available unless registration committed.
- The executor never deletes prior artifacts, source media, or unknown files.

## 7. Tests required before enabling execution

- Handler allowlist rejects unknown recipe types and malicious configuration fields.
- Planner-ready input changed after planning is rejected before generation or publication.
- Missing/corrupt dependencies, source revision mismatch, and semantic-pin mismatch block execution.
- Staging path traversal, absolute/UNC paths, symlinks, reparse points, and path swaps are rejected.
- Exclusive staging prevents collisions between operation IDs/attempts.
- Output schema, byte length, digest, and media type are checked before publication.
- Existing final destination is never overwritten, including a concurrent collision.
- Injected crashes at every phase recover only from validated checkpoint state.
- A file installed before checkpoint commit remains blocked. A proven published checkpoint can be registered without regeneration or overwrite.
- Crash after DB commit leaves a valid artifact and a completed operation.
- SQLite registration failure leaves no artifact row marked available.
- Concurrent workers cannot publish/register the same operation twice.
- Windows and Linux CI exercise the actual no-overwrite publication primitive.
- The verifier reports interrupted operations and invalid or conflicting checkpoints. It never enumerates staging or assumes orphan ownership.

## 8. Deliberate exclusions

This contract does not define required-artifact-role completion policy, generic workflow orchestration, legacy manifest migration, automatic orphan cleanup, arbitrary command execution, model reruns, or the first source-frame reacquisition handler. Those require separate evidence and policy decisions.
