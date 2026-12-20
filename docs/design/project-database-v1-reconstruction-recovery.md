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

## Minimal extension proposal

Use a separate opt-in operation type `artifact_reconstruction.v2` in the existing
SQLite table. Retain v1 as the default. No DDL, migration, new executable recipe
parameters or automatic behavior. Add four fields to the strict envelope.

- `attempt_number` must match the operation row. Only a validated re-claim can
  change it. Only an empty prepared attempt can change its staging namespace.
- `origin_pin` binds the original operation, project, recipe, source, semantic
  input, allocated output and pinned asset root at preparation.
- `stage_pin` is first recorded at staged, after exclusive creation and flush.
  Bind the origin, original staging path and parent identities, native file
  identity and intended content. Preserve it across subsequent phases.
- `publication_pin` is first recorded at published, after exclusive install
  and reopen. Bind the origin, destination, parent identities, native file
  identity and verified content. Never synthesize this evidence from a path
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
