# Project database remediation ledger

Baseline — [foundation audit](project-database-v1-foundation-audit.md) at d8c53ba.
All findings were checked against the branch before changes, using the audit's
disposable fixtures and code review. No user database or media was used.

| Order | Findings | Baseline observation | Scope |
|---|---|---|---|
| 1 | C1, H1, H3 | Replacement erased a human root. Draft children entered sealed collections. Cross-project acquisitions and owners were accepted. | Protect history and ownership |
| 2 | C2, H2, H4 | KEEP-only export registered, changed ranges kept a stale pin, invalid or late evidence counted. | Close evidence and validate editorial intent |
| 3 | H5, H6 | Prepared work completed without registration. Reused names and lock waits bypassed leases. | Fence mutations |
| 4 | H7, H8 | Unbound fingerprints were accepted. Failed creation left a clean-looking database. | Bind observations and create atomically |
| 5 | M1–M7 | Schema and plan false positives, path inconsistencies, mixed snapshots and recursion failure reproduced. Role, metadata and digest limits confirmed. | Align readers and bound work |
| 6 | L1, L2 | Duplicated projections and stale contract status confirmed. | Simplify, reconcile, audit again |

The implementation record follows the dependency order above. No migration is part of this work.

## Implementation log

- 634e3a5 · C1, C2, H1–H4. History, ownership and evidence guards, real
  KEEP–CUT–KEEP fixture and independent ancestor checks. Focused CI passed
  on both systems in run 50681534251. Historical v1 tables and hashes retained.
- 3967aa8 · H5–H8 and M6. Attempt fencing, registration-only completion,
  post-lock clock, source re-observation, single-commit creation and explicit
  sampling strength. Runs 50681833232 and 50681833240 succeeded. Full Windows
  run 50681534342 and full Ubuntu suite for 634e3a5 also succeeded.
- 13eac69 · M1–M5, M7, L1. Derived schema checks, movie readiness, pinned
  observations, strict built-in eligibility, bounded generation, snapshots,
  batched graph traversal and identifier-only digest control. Local 307 passed.
  CI was superseded by the Windows hardening change.
- d7d95a2 · M4. Pinned Windows owner and protected DACL checks. Ubuntu passed.
  Windows jobs 156391238266 and 156391151037 caught two stale test assumptions.
  The substituted staging directory now fails at DACL verification. The positive
  frame fixture must use a managed directory. Both controls retain the ACL check.
- 0624ce9 · Follow-up to C1, H1, H3, H4, M1, M4. Guard owner replacement and
  foreign draft insertion, enforce ordered frame responses, detect changed
  schema bodies on writer open, and distinguish permissions from file identity
  in the Windows fixtures. Runs 50682889792 and 50682889762 passed all jobs.
- f671ddb · H2, H5, H8, M2–M5, L1. Recompute pins even outside dispatch,
  check incomplete envelopes against current recipes, reject locator conflicts,
  batch verifier projections and exercise both sides of the creation commit.
  Local focused suite passed 314 with 11 Windows skips. See validation below.
- a0c3aa0 · L2. Reconciled status, CLI examples, identity strength, executable
  policy and validation contracts. Accepted product behavior is unchanged.

## Disposition of the original findings

All 19 observations were confirmed. No finding was dismissed as a false
positive. A fixed entry covers the supported project services. The v1 schema
does not make a database controlled by an arbitrary external writer trustworthy.
Test names below refer to files under `tests/`. Implementation paths are
relative to `src/aeyes/project/` unless stated otherwise.

| ID | Disposition and commits | Enforcement and regression evidence |
|---|---|---|
| C1 | Fixed · 634e3a5, 0624ce9 | `database.py` requires foreign keys and recursive triggers. `schema.sql` protects root, successor, PK and owner conflicts. `test_history_survives_replace_and_reopen` keeps both decisions on correction. `test_completed_checkpoint_must_reconcile_after_cache_loss` challenges artifact, recipe, run and revision replacement. |
| C2 | Fixed for representable blocks · 634e3a5, f671ddb | Task, selection, interval and completion guards plus `editorial.validate_editorial_chain`. Real KEEP–CUT–KEEP lifecycle succeeds. `test_all_keep_cannot_authorize_cut` and `test_two_cut_blocks_cannot_cross_an_interior_keep_or_swap_results` reject fictitious cuts, incorrect fallback and cross-pairing. Unsupported outer limits stay blocked. |
| H1 | Fixed · 634e3a5, 0624ce9 | Initial states, fixed scope, order and frozen children guard both sides of a move. `test_closed_members_and_exact_acquisition` exercises an outer transaction. Reparenting during finalization and reusing a parent ID cannot change the protected scope. |
| H2 | Fixed for supported inputs · 634e3a5, 13eac69, f671ddb | Range membership closes on first Handoff. JSON export recipes never allow artifact inputs. Standalone hash, planning, execution, recovery, registration and cleanup recompute collection evidence. `test_range_membership_locked_and_recomputed_for_legacy_rows` covers all four downstream pins. Opaque future recipe types have no generic seal or execution authority. |
| H3 | Fixed · 634e3a5, 0624ce9 | Verify actual PTS separately from requested time, exact source/stream, acquisition artifact and stable owners. Guard foreign edges, INSERT, UPDATE and replacement. `test_replacement_cannot_reparent_owners_or_inject_foreign_drafts` and acquisition tests cover both paths. |
| H4 | Fixed for project-native input IDs · 634e3a5, 0624ce9, f671ddb | Open attempts, ordered targets, valid response shape, taxonomy and assessment agreement precede coverage. Tests `test_pass1_clear_requires_exact_response_and_closes_findings` and `test_dsa_terminal_coverage_requires_exact_evidence` cover invalid JSON, missing evidence, duplicate keys, wrong Boolean, clear and late additions. Legacy opaque identifiers require explicit mapping. |
| H5 | Fixed · 3967aa8, f671ddb | Generic success and registered checkpoint calls are rejected. Registration is atomic. The verifier checks envelope and immutable registry links. `test_reconstruction_requires_registration_and_unique_json` and real registration crash tests cover bypass and restart. |
| H6 | Fixed · 3967aa8 | Writer reservation precedes clock sampling. Attempt number fences stale heartbeat and finish calls. `test_same_worker_cannot_use_prior_attempt`, `test_heartbeat_clock_sampled_after_writer_lock` and repeated recovery cover both reproductions. |
| H7 | Fixed · 3967aa8 | Public relocation always observes the candidate. Active selection is checked again under the transaction. `test_relocation_rejects_unbound_fingerprint_and_changed_selection` covers caller-supplied evidence and interleaving. |
| H8 | Fixed · 3967aa8, f671ddb | Validate stream indices first and commit schema, source, streams and active location together. `test_creation_process_restart_has_no_partial_movie` exits the process on each side of commit. Pre-existing nonempty files remain protected. |
| M1 | Fixed · 13eac69, 0624ce9 | Packaged definitions drive structural checks. Dependent projections stop on incompatible tables. TEMP key guards protect supported writers. `test_schema_definition_and_movie_readiness_are_distinct` and `test_legacy_open_protects_without_persistent_upgrade` cover inert triggers, missing columns, schema-only and original v1. |
| M2 | Fixed · 13eac69, f671ddb | `reconstruction_evidence.validate_builtin` enforces the handler envelope and provenance. `test_ineligible_builtin_never_prepares_or_verifies` confirms blocked plans leave zero operations and files. Capability-only recipes cannot invoke code. |
| M3 | Bounded policy implemented · 13eac69, f671ddb, a0c3aa0 | `artifact_policy.py` and the inventory define optional export loss, conflicting paths and explicit selection by registered ID. `test_optional_export_loss_and_conflicting_paths` exercises missing roots and aliases. Legacy roles remain proposals until adapters demonstrate equivalence. |
| M4 | Hardened · 13eac69, d7d95a2, 0624ce9, f671ddb | Shared pinned observation, no-follow opens, single-link checks, directory and name rechecks, Windows DACL, owner and stream validation. See `test_reader_detects_replacement_while_hashing`, `test_unmanaged_windows_parent_and_redirected_reader_are_blocked` and hard-link tests. Physical qualification remains outstanding. |
| M5 | Fixed reproductions · 13eac69, f671ddb | Read snapshots preserve caller work. Iterative component traversal, batched edges, scoped execution observation and capped encoding replace recursive and unbounded paths. `test_wal_report_preserves_snapshot` and `test_long_graph_is_iterative_and_batched` pass. See measurements below. |
| M6 | Clarified and guarded · 3967aa8, a0c3aa0 | Source CLI distinguishes sampled evidence from a full hash. Project import rejects unreported and duplicate stream indices. Sampling collisions are an accepted limitation of the existing policy. No automatic frame reuse or reacquisition was added. |
| M7 | Intentional distinction tested · 13eac69, a0c3aa0 | `test_result_semantics_are_distinct_from_export_bytes` proves an identifier-only difference can change SHA-256 while preserving the semantic pin. Exact file identity still requires verified bytes. No hash format changed. |
| L1 | Targeted simplification · 3967aa8, 13eac69, f671ddb | Shared source projection, JSON uniqueness, schema catalog, graph traversal, snapshots, file observation and handler eligibility. Keep independent verification and last-moment checks at mutation boundaries. No universal executor or extra log. |
| L2 | Reconciled · a0c3aa0 and this handoff | README separates relocation from inspection. AGENTS and D-012 describe actual scope. Schema, fingerprint, lifecycle, inventory, verifier, execution, recovery and hash documents distinguish implemented and proposed behavior. |

## Second audit of the remediated layer

Review target `f671ddb8bd180fadd999955495d6a20f4961db23`. The baseline
audit is preserved as historical evidence. Rechecked the applicable writer,
independent diagnostic, lifecycle tests and persisted records. Compared the
28 changed source and test files in the workspace against their branch blobs.
Used disposable fixtures exclusively. No model calls or user media were needed.

### Additional problems found and corrected

- **High, owner replacement.** With foreign keys and recursive triggers enabled,
  replacing a DSA target using the same key still moved it to a different
  project because its parent had no delete guard. Foreign draft frame sets and
  range selections also inserted successfully. Reproduced directly, then
  closed the INSERT routes and added owner comparisons in the verifier.
  Repeating the replacement against an original v1 file failed at the TEMP guard.
- **High, standalone pin validation.** An execution-only fix left the public
  pin helper reading a stored hash. After appending an extra range in a
  deliberately damaged fixture, range, Handoff, builder and run pins now all
  reject. Explicit cleanup returned a changed-range diagnostic before any
  deletion. Both the staged and published bytes remained.
- **High, evidence ambiguity.** A field-count check alone missed duplicate
  JSON keys, target order and late terminal evidence. Tightened both response
  mapping and verifier projection. Verified duplicate checkpoint keys separately
  with a real prepared v2 operation. Generic completion failed before registration.
- **Medium, path substitution and scale.** Testing the Windows ACL rule found
  two fixtures that depended on inherited access. Both were corrected without
  allowing that access. Replaced duplicate recursive human history queries,
  batched Handoff and decision projections and guarded locator collisions.

### Independent observations

- On Linux, Python 3.12 and SQLite 3.53.1, an in-memory linear chain of 1,050
  distinct missing artifacts, one recipe each and 1,049 dependency edges
  yielded 1,050 ready items for an explicitly supplied synthetic capability.
  Planning used six traced statements, 0.158 s and 1,754,535 peak traced
  Python bytes. Standard verification returned success in 93 statements,
  0.219 s and 2,074,089 peak traced bytes. These are single synthetic runs.
  They exclude SQLite native memory, media I/O and physical disk contention.
- Two explicit v2 rebuilds of one missing export produced three distinct
  artifact IDs and three paths including the original. Deep verification
  succeeded. Recovery returned `already_registered`. Linux cleanup remained
  blocked. The registered operation and new recipe provide the lookup path.
  Neither operation superseded or rewrote the original.
- The SQLite catalog contains 42 tables, 188 persistent triggers and six
  explicit indexes. Existing files are never backfilled. Reopening the original
  schema rejected replacement while its bytes stayed unchanged on a read-only
  visit. Dropped or altered required base definitions block supported writer
  open. Earlier data loss is not recoverable by enabling guards.
- Rechecked DSA, Pass 1, Handoff, Block Builder and Pass 2 boundaries against
  existing response contracts and planner behavior. No analysis source, prompt,
  runner, workflow manifest, CI definition or media was changed. The shared
  probe adds index-presence metadata for project validation. Project-only CLI
  messages distinguish strength and movie readiness.

### Readiness and residual risks

**Ready for isolated, read-only comparison with synthetic workflow outputs.
Hold live writers, migrations and automatic actions.** No reproduced critical
or high-severity counterexample remains in the supported slice. This finding
does not authorize broader use. The following sequence keeps each decision bounded.

1. Exercise disposable local NTFS under a non-admin Windows 11 account,
   including Python 3.12.2, antivirus sharing conflicts, short names, junctions,
   long Unicode paths, alternate streams and cold restarts. CI covers process
   exits, not power-loss durability. Keep unavailable guarantees blocked.
2. Define exact legacy target/context ID mappings and parser equivalence for
   DSA and Pass 1. Confirm taxonomy version, category spelling, evidence
   retention and required roles against representative isolated fixtures.
   A valid empty category array is meaningful only after that mapping.
3. Compare canonical stream/PTS, Handoff associations, block limits and
   rational intervals without writing through an adapter. A range-edge cut
   with no outer KEEP or a start fallback on KEEP lacks a safe v1 encoding.
   Retain it for explicit design review before enabling that case.
4. Qualify real-size metadata, lease headroom, write contention, multi-stream
   selection and decoder normalization before any frame-based handler. A full
   digest cannot be inferred from a historical sampled match. File snapshots
   cannot exclude a cooperating external writer restoring metadata.
5. Evaluate writer integration separately after those gates. Continue retaining
   existing manifests. Generic recipes are descriptive only. There is no
   automatic replacement choice, background traversal, orphan adoption,
   recursive cleanup or Linux name-based deletion.

## Validation record

The final implementation at [f671ddb](https://github.com/Travillion/AEyes-Smart-Filters/commit/f671ddb8bd180fadd999955495d6a20f4961db23)
passed [both focused jobs and full Ubuntu](https://github.com/Travillion/AEyes-Smart-Filters/actions/runs/50683327280)
and [full Windows](https://github.com/Travillion/AEyes-Smart-Filters/actions/runs/50683327282).
Both focused jobs ran project Ruff, wheel build, wheel installation without
dependencies and packaged schema initialization. Ubuntu focused passed 314
with 11 Windows skips. Windows focused passed 325. Full Ubuntu passed 1,025
with 11 skips and 84 warnings. Full Windows passed 1,036 with 84 warnings.
See [current branch runs](https://github.com/Travillion/AEyes-Smart-Filters/actions?query=branch%3Afeature%2Fproject-database-foundation)
for subsequent documentation-only checks.

## Integration qualification follow-up

The [read-only compatibility report](project-database-v1-workflow-compatibility.md)
records evidence and dispositions for the editorial and provenance limits
identified in the second audit. The [Windows 11 runbook](project-database-v1-windows-qualification.md)
covers the physical machine check. Hosted CI and an isolated Linux smoke
run passed the generated-media and compatibility fixtures. See the
[handoff validation record](project-database-v1-current-handoff.md#validation)
for exact counts. Physical qualification and the writer integration gates
remain open.
