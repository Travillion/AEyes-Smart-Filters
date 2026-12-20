# AEyes project database foundation audit

**Recommendation — hold production writes and migration.** Continue isolated, opt-in evaluation with synthetic data. Existing workflows and their manifests must remain authoritative for the work they produced. The first integration exercise should compare results read-only, after the integrity gates below pass.

**Reviewed revision** [`b3aa06c577b79921e70501ce5345f186ad9a81ad`](https://github.com/Travillion/AEyes-Smart-Filters/tree/b3aa06c577b79921e70501ce5345f186ad9a81ad) on `feature/project-database-foundation`, 2026-12-20. All file and line references refer to that revision. This pass changes documentation only. Recommendations are proposals. No approval to migrate, change hash formats, alter editorial behavior, or delete data is implied.

## Why hold integration

Two reproductions drive this recommendation. On an ordinary project connection a replacement insert discarded the only human decision for a frame and scope. In a second example both frames were KEEP, yet a cut of the first frame reached registered status. Even with correctly computed hashes, deep verification reported no errors for the cut. These probes used synthetic rows and produced no movie edits. They establish what a future database writer could persist.

| Priority | Findings | Consequence |
|---|---|---|
| Critical | C1, C2 | Silent loss of canonical review history or acceptance of an editorial result contrary to protected KEEP decisions |
| High | H1–H8 | Incorrect provenance, completion, source identity or concurrency behavior that can become durable |
| Medium | M1–M7 | Incorrect diagnostics, preventable ambiguity, platform or scaling risks, and unresolved integration contracts |
| Low | L1–L2 | Avoidable maintenance and documentation risk |

Severity reflects impact **if the layer becomes authoritative**. Critical findings are reachable using supported SQLite operations on disposable fixtures. The existing CLI does not expose an editor for these records. Direct SQL acceptance, public Python API behavior, legacy behavior and untested platform risks are distinguished below.

### Objectives

| Objective | Assessment | Evidence or gate |
|---|---|---|
| One durable movie project | Partial | One packaged SQLite schema, sibling assets and external source locators. Creation can leave a valid but empty database. A single project and coherent ownership are not universal invariants. |
| Reconstructable derived artifacts | Narrow success | Deterministic Pass 2 interval JSON can complete the whole lifecycle. No general frame, preview, EDL or other workflow reconstruction path. Exact original model responses cannot be regenerated. |
| Human decisions independent of model runs | Structurally sound, integrity blocked | Frame and scope own a correction chain without a model-run parent. Replacement writes can erase it. Review identity, withdrawal and downstream selection provenance need a lossless mapping. |
| Canonical work survives cache loss | Largely sound for database rows | Missing bytes do not cascade into deletion. Completed reconstruction reconciliation uses the registry. A missing asset root still produces a global error, and legacy readers still depend on files. |
| Less duplicated state | Partial | No new per-operation manifest. Derived counts, redundant validation rules, repeated output generations and retained attempt directories need explicit accounting. Existing JSON remains necessary. |
| Reliable, local Windows 11 operation | Conditional | Strong local NTFS primitives and hosted Windows coverage. Source, reader and ACL assumptions, target-machine behavior and power-loss durability remain unqualified. |

### Method and confidence

Reviewed `AGENTS.md`, `DECISIONS.md` (D-001 through D-014), the [handoff](https://github.com/Travillion/AEyes-Smart-Filters/blob/b3aa06c577b79921e70501ce5345f186ad9a81ad/docs/design/project-database-v1-current-handoff.md), branch design documents, project package, SQL, CLI, probe, tests and the workflow boundaries listed below. The [schema overview](https://github.com/Travillion/AEyes-Smart-Filters/blob/b3aa06c577b79921e70501ce5345f186ad9a81ad/docs/design/project-database-schema-v1.md) and its companion reviews include historical prototype claims. The [lifecycle](https://github.com/Travillion/AEyes-Smart-Filters/blob/b3aa06c577b79921e70501ce5345f186ad9a81ad/docs/design/project-database-lifecycle-and-completion-policy.md), [source](https://github.com/Travillion/AEyes-Smart-Filters/blob/b3aa06c577b79921e70501ce5345f186ad9a81ad/docs/design/project-database-source-fingerprint-policy.md), [hash](https://github.com/Travillion/AEyes-Smart-Filters/blob/b3aa06c577b79921e70501ce5345f186ad9a81ad/docs/design/project-database-verification-and-hash-contract.md), [verification](https://github.com/Travillion/AEyes-Smart-Filters/blob/b3aa06c577b79921e70501ce5345f186ad9a81ad/docs/design/project-database-verifier-implementation-contract.md), [inventory](https://github.com/Travillion/AEyes-Smart-Filters/blob/b3aa06c577b79921e70501ce5345f186ad9a81ad/docs/design/project-database-v1-artifact-inventory-and-reconstruction-policy.md), [execution](https://github.com/Travillion/AEyes-Smart-Filters/blob/b3aa06c577b79921e70501ce5345f186ad9a81ad/docs/design/project-database-v1-reconstruction-execution-contract.md) and [recovery](https://github.com/Travillion/AEyes-Smart-Filters/blob/b3aa06c577b79921e70501ce5345f186ad9a81ad/docs/design/project-database-v1-reconstruction-recovery.md) documents were compared with executable behavior. Draft proposals were not treated as accepted policy.

- The workspace was a partial export. The audit used GitHub files fetched at the exact commit into an isolated Linux test tree. Python 3.12.14, SQLite 3.53.1. The focused CI selection passed locally with **284 passed and 10 Windows-only skips**. The same Ruff selection passed.
- The [audited revision's matrix and Ubuntu suite](https://github.com/Travillion/AEyes-Smart-Filters/actions/runs/50646710540) and [Windows suite](https://github.com/Travillion/AEyes-Smart-Filters/actions/runs/50646710489) passed. Hosted totals were 995 passed plus 10 skips on Ubuntu and 1,005 passed on Windows. Both runners built and installed the wheel and initialized the packaged schema.
- Additional probes used in-memory or temporary SQLite databases, synthetic files, a one-second generated FFV1 movie, independent connections and real lock waits. No user project, media or saved review data was opened. The new probes ran on Linux. Windows-specific conclusions below come from code and existing hosted tests. No Windows 11 hardware, power-loss or field migration test was performed.
- **Reproduced** means a probe was executed. **Inspection** means the behavior follows from the code or a missing representation. **Risk** identifies a case requiring experiment. A verifier result of `ok=True` can include warnings and information. Synthetic fixtures without a current source or original export produced those expected warnings.
- Below, unprefixed Python files and `schema.sql` are under `src/aeyes/project/`. Fixture helpers are in `tests/test_project_database.py`. Reproductions are for throwaway databases only. Do not run mutation probes against a real project.

## Critical findings

### C1 · Replacement inserts can discard human history

**Reproduced.** `database.py:13–24,40–78` enables foreign keys. On the tested connection `PRAGMA recursive_triggers` was 0. `schema.sql:286–296,804–805,1014–1037` uses update/delete guards, a partial unique root index and a successor index. SQLite's REPLACE conflict algorithm can delete a conflicting row without running delete triggers when recursive triggers are disabled.

**Reproduce** with `_insert_dsa_model_run_fixture` in a freshly initialized in-memory database. Add a DSA scope for `target-r1`, insert a root FLAG for frame `f` and commit. Insert OR REPLACE a CLEAR with a new ID and the same frame and scope, leaving the predecessor null. Commit. Only CLEAR remains. Foreign-key check returns zero violations. No trigger was dropped or disabled. This case requires no successor pointing at the old root. A later verifier has no record of the missing decision to compare against. Repeating the probe on disk through `connect_database` and reopening produced the same result.

Run this minimal probe only after creating the synthetic DSA fixture in a **new disposable database**.

```sql
INSERT INTO review_scope(review_scope_id, scope_type, target_revision_id, definition_hash)
VALUES ('scope', 'dsa_target', 'target-r1', 'd');
INSERT INTO human_assessment(human_assessment_id, frame_id, review_scope_id, decision)
VALUES ('old', 'f', 'scope', 'FLAG');
INSERT OR REPLACE INTO human_assessment(human_assessment_id, frame_id, review_scope_id, decision)
VALUES ('new', 'f', 'scope', 'CLEAR');
SELECT human_assessment_id, decision, supersedes_assessment_id FROM human_assessment;
-- Observed one row ('new', 'CLEAR', NULL).
```

**Gate** — Prohibit replacement semantics on historical writes. Verify connection settings on every supported writer and cover primary-key and secondary-unique conflicts, including fresh connections. Test guards with recursive triggers enabled before relying on them. Cover human roots and successors, artifacts, definitions, completed records and recipes. A legitimate correction must retain both IDs and its predecessor. Document what protection is possible for independent SQLite clients.

### C2 · A registered Pass 2 cut can contradict every editorial decision

**Reproduced end to end.** `schema.sql:1316–1340,1355–1374,1495–1524,1595–1617` checks the parent hashes, membership, stream, bounds between the supplied references, task counts and ordinals. It never derives the required CUT runs from the pinned decisions. `reconstruction_handlers.py:_validated_pass2_result`, `reconstruction_evidence.py:validated_inputs` and `verification.py:566–734` do not independently enforce that relationship. The existing `src/aeyes/analysis/pass2_planner.py:16–110` checks contiguous CUT membership and finds adjacent KEEP barriers.

**Reproduce** using `_insert_pass2_fixture` and `_completed_export_run` at lines 402 and 833. The existing fixture labels both frames KEEP. Its nominal successful export test therefore exercises an editorial contradiction. The start task gives `f` as **both** KEEP and CUT, and the end task calls `f-end` CUT. For an independent verification control, replace the fixture's illustrative range, Handoff and builder hashes with values from the real hash helpers using those same rows. Recompute configuration and result hashes. Prepare with `recoverable=True`, stage, publish and register. The JSON contains interval **[0, 1)** with time base 1/1000. Registration succeeded and deep verification returned `ok=True`. This was a JSON export only.

**Gate** — Validate exact ordered CUT blocks, task side, distinct references where present, nearest protected KEEP, legal range edges, actual fallback selection, selected PTS, block pairing and non-crossing intervals. Validate at task creation, completion, verification and before export. Include all-KEEP, all-CUT, adjacent blocks, a KEEP between two CUTs, missing outer KEEP, mismatched fallback and swapped pair cases. Preserve D-010. Do not invent a KEEP frame to encode a range limit.

## High findings

### H1 · Sealed collections admit new members through other write paths

**Reproduced.** `schema.sql:920–943,1038–1088,1234–1315`. Move a member at ordinal 1 from a draft frame set into the fixture's sealed `fs` with UPDATE. Stored count remains 1 while membership becomes 2. Similarly, move a padding frame from a preparing Handoff into ready `h`, or move a draft builder decision to finalized `bb` while setting its frame to a third frame outside the Handoff. Both accepted a third child. Guards inspect the old parent while several membership checks apply only to INSERT. Direct INSERT of a ready Handoff and finalized builder without hashes also succeeded. Verification detected tested hash or coverage discrepancies after the writes.

**Gate** — Validate both old and new parents, prohibit reparenting of frozen children, enforce initial states and validate the complete **new** collection on sealing. Include child UPDATE, parent retargeting during finalization, direct terminal INSERT and attempted mutation with a caller-owned transaction. Preserve draft editing.

### H2 · A stored semantic pin can survive a change to its underlying inputs

**Reproduced.** `schema.sql:298–322,806–809` freezes existing range entries but has no closed membership boundary. After C2's successful registration, append a second entry to revision `rr` with ordinal 1. Deep verification reports `RANGE_HASH_MISMATCH`. `reconstruction.py:106–221` still returns the original stored range hash. Repeating the full v2 reconstruction registered another artifact. Cleanup assessment reached the Linux platform block without identifying this provenance change. No deletion was attempted.

`reconstruction_evidence.py:validated_inputs` compares stored parent hashes. The handler recomputes boundary/interval results using those parent hashes. It does not recompute the range → Handoff → builder chain. `schema.sql:417–428,1641–1658` also permits adding dependency edges to an existing recipe. A late edge changed a previously usable recipe to blocked. An immutable row does not freeze a set of children.

**Gate** — Establish a transactionally closed collection for revisions and complete recipes. Use one read-only validator to recompute the relevant parent chain for execution, registration, recovery, cleanup and verification. Require a new revision for a change. Keep hash versions stable unless an approved versioned migration is designed.

### H3 · Cross-project and exact-frame ownership are incomplete

**Reproduced with foreign keys enabled.** `schema.sql:94–107,763–776,1107–1124,1386–1395`. Create a pending acquisition for project P's frame at PTS 0. Set it acquired with `actual_pts=999` and an artifact owned by Q via UPDATE. SQLite accepted it. Deep verification returned `ok=True`. `verification.py:1221–1235` checks the acquisition's source against its frame but omits this artifact relationship. A requested timestamp may differ from actual PTS. Once an acquisition claims a canonical frame, its actual decoded identity must agree.

Other probes showed different detection levels.

- `project_active_source_verified_insert` at `schema.sql:900` actually guards UPDATE. Inserting project Q with P's active source succeeded. Verification caught it.
- Reassigning `dsa_target.project_id` or `pass1_scan_profile.project_id` after use succeeded. The DSA review mismatch was detected. A completed Pass 1 run with its profile moved to Q passed verification. See `schema.sql:155–182,1396–1456`.
- A dependency edge from P's recipe to Q's artifact passed SQL and foreign-key checks. The verifier reported `RECONSTRUCTION_DEPENDENCY_PROJECT_MISMATCH`. This detection does not prevent the append-only edge from persisting.

**Gate** — Check project, revision, canonical frame, stream, actual PTS and artifact provenance on creation and terminal update. Make referenced owner identities stable. Exercise foreign project and same-project/wrong-source cases plus the verifier on retained invalid fixtures.

### H4 · Terminal analysis can change meaning after completion

**Reproduced.** `schema.sql:616–647,667–727,944–987,1184–1202`. In the DSA fixture, mark an invocation frame pending with no acquisition, promote it to assessed, mark coverage completed and finish the run with the invocation still submitted and no Boolean assessment. SQL completed the run and synchronized its parent. Verification caught missing assessment, completion and acquisition errors. The update path lacks the insert-time acquisition check.

For Pass 1, seal a one-frame input with a real hash. Record an acquired frame, a completed invocation containing the literal response `not JSON`, assessed frame and completed coverage. Finish the run. Deep verification returned `ok=True`. Append a valid taxonomy positive to that same completed frame and verify again. It still returned `ok=True`. A later insert can turn an apparent clear into a positive. The schema does not establish that parsing ever succeeded.

**Gate** — Close invocation evidence and assessments as a set before accepting terminal coverage. Require a successful invocation and matching acquired input, workflow, taxonomy revision and exact response-to-target mapping. Preserve valid Pass 1 empty category lists. Reject missing or malformed responses, extra frame IDs, late positives, wrong workflow, failed invocation coverage and missing DSA Booleans. Keep every failed attempt as evidence.

### H5 · Generic operation completion bypasses reconstruction registration

**Reproduced through public APIs.** Prepare a valid v2 export. Call `finish_operation(db, lease.operation_id, lease.worker_id, "completed")` immediately. The operation is terminal with checkpoint `prepared`, no new artifact or recipe, and no lease. Deep verification returned `ok=True`. Explicit recovery refused the inconsistent record. The same generic path accepted an operation with malformed JSON.

`operations.py:346–376` checks owner and time but has no operation-type completion condition. `schema.sql:517–570,729–734` allows the transition and freezes the resulting row. `verification.py:1098–1135` checks timestamps and leases without validating `state_json`. The normal `reconstruction_registration.py:_register_locked` path performs the four intended writes atomically. The problem is an alternative public route around it.

**Gate** — Reserve successful reconstruction completion for the transaction containing registration. Validate both checkpoint versions, duplicate keys, type, attempt, status/phase combinations and exact registry links in the verifier. `operations.py:206` uses plain JSON parsing where recovery uses duplicate-key rejection. Test every legal and illegal combination without granting the verifier any recovery authority.

### H6 · Lease ownership does not fence an old attempt or a delayed write

**Two reproductions.** `operations.py:254–376`. The attempt is returned but heartbeat and finish accept only an operation ID and worker name for ownership.

1. Prepare v2 as worker A, interrupt, then explicitly recover as A. Recovery returns attempt 2. Call heartbeat with attempt 1's operation ID and worker ID. It returned an attempt 2 lease. The stale caller could finish attempt 2 as failed. This differs from publication's stronger attempt checks.
2. Claim a one-second lease in a disk database. Hold `BEGIN IMMEDIATE` on connection one. Start a normal 60-second heartbeat on connection two before expiry. Release the lock after 1.45 seconds. Heartbeat succeeded about 0.55 seconds **after** the old expiry. No injected clock was used. The timestamp is captured before waiting for the writer. A related probe found that `connect_database(":memory:", timeout=0.05)` reports a 30,000 ms busy timeout. `database.py:13–20` overrides the caller’s timeout, so callers cannot bound that wait through this argument.

**Gate** — Require the expected attempt or a per-claim fencing token on all worker mutations. Acquire the relevant lock before sampling time and check at mutation. Preserve caller transactions and compare-and-swap semantics. Include same-name reclaims, old heartbeats, delayed finish, heartbeat and claim, and concurrent interruption. Do not infer that normal recovery currently admits two simultaneous writers.

### H7 · Source relocation can trust evidence for a different file

**Reproduced.** `source.py:68–132` exposes `_fingerprint` and `_snapshot_before` on the exported relocation function. Create a project with a full digest, then pass a different same-length file and only the original result's `_fingerprint`. The function took fresh snapshots of the candidate but compared the supplied old digest to the registry. It marked the different path current. Deep verification subsequently reported `SOURCE_FINGERPRINT_MISMATCH`. The CLI does not pass these internal arguments. `creation.py:298–321` normally supplies both after its own checks.

**Gate** — Make the public path recompute evidence or consume a private, handle-bound observation. Bind the active source selection and candidate to the write transaction, then recheck both. Test stale source selection, unrelated cached observations, candidate replacement, and identity stability across FFprobe and hashing. The current write scope rereads a source row, which alone does not establish it is still the active selection.

### H8 · Project creation can publish an empty project that verifies cleanly

**Reproduced.** `creation.py:78–219` calls `initialize_database` at the final path. `database.py:40–76` commits the schema first. Source, project, videos and locator are inserted in a second transaction. Supply two synthetic video streams with the same index via `tests/test_project_creation.py:_media_info`. The unique index rejected stream two. A 589,824-byte SQLite file remained with zero project rows. Deep verification returned `ok=True` with no findings. Retry at the same path raised `FileExistsError`. A crash between commits has the same logical exposure. A separate real FFprobe smoke test on a 32×32 FFV1 clip correctly registered the stream and 1/1000 time base.

**Gate** — Separate an intentionally initialized schema from a usable movie project. Validate stream uniqueness up front. Design single-commit initialization or validated private creation plus exclusive publication. Preserve existing files on error. Test faults before and after each commit, colliding creators, invalid stream metadata, empty files and explicit retry diagnostics. Do not delete a pre-existing file as failure handling.

## Medium findings

### M1 · Schema verification can miss invalid identities or abort its own report

**Reproduced.** Ordinary SQLite rowid tables permit NULL in many non-integer primary keys. `schema.sql:11–20` accepted a NULL project ID and format version 5. The v1 verifier returned no findings. A same-name inert replacement for the human update guard in a separate synthetic schema passed name checks. Renaming `frame_set.status` caused `verify_database` to raise `OperationalError` instead of returning structured diagnostics. See `verification.py:219–265,332–411` and `src/aeyes/main.py:63–90`. The CLI maps database exceptions to an open/verification failure, losing the structured findings.

**Gate** — Distinguish schema initialization from movie readiness and check supported format, ID shape, cardinality and critical object definitions. Run dependent checks only if prerequisites passed. Test missing columns and inert/misbound triggers. A schema version or trigger name alone is insufficient evidence of enforcement. Decide schema compatibility before adding new constraints to existing files.

### M2 · Planner, verifier and dispatcher disagree on readiness

**Reproduced.** For a missing output with the correct Pass 2 role and JSON media type, store a recipe of type `pass2.cut_intervals.json.v1` with configuration `{"schema_version":1}`. Verification said `RECONSTRUCTION_RECIPE_INPUTS_AVAILABLE`, deep planning returned `ready`, and default preparation acquired a lease. Staging refused with “expected exactly one Pass 2 run”. No handler ran with invalid inputs. See `verification.py:1388–1487`, `reconstruction.py:375–483`, `reconstruction_dispatch.py:116–169` and `reconstruction_staging.py:70–120`.

**Gate** — Share a pure handler-specific eligibility check for input cardinality, type, role, media, parameters, dependencies and strict JSON. Keep fresh execution checks. Distinguish an available artifact dependency from verified database-native inputs. Verify that invalid plans leave no operation or directory.

### M3 · Artifact requiredness and replacement lineage are unresolved

**Reproduced and inspected.** After successful registration, planning returned the historical output as `ready` and the new one as `already_available`. Rebuilding the original again creates a further immutable identity. This is consistent with append-only registration. There is no resolution policy for consumers choosing a compatible replacement. `schema.sql:79–92,417–428` allows duplicate relative paths for different IDs. `verification.py:1311–1388` treats an absent asset root as an error for any registered artifact while a missing individual payload normally yields a warning. `report.py:139–147` groups stored availability, which can be stale.

**Gate** — Evaluate a versioned role table or code policy before writer integration. Separate canonical records, irreplaceable attempt evidence, reacquirable frame bytes, optional exports and operational files. Specify missing/corrupt severity, completion dependency, reconstruction capability and how callers select replacement outputs. Test an absent optional-only asset root, conflicting locators and repeated explicit rebuilds. Never mark an original artifact restored solely because a new version exists.

### M4 · Reader and writer path policies differ across platforms

**Reproduced on Linux.** Point the asset root itself at a symlink to a sibling directory containing a test file. `verification.py:_verify_artifact_path` resolved that directory as the root and accepted the file. `staging_files.py:pinned_root` refused it. Components *below* the root do receive checks. The distinction matters when the CLI derives the sibling directory. `verification.py:290–330,1327–1376` and `reconstruction.py:225–270` perform path validation and subsequent stat/open separately. They do not use the executor's pinned ancestry, single-link checks or identical Windows component policy.

**Risk on Windows.** `windows_staging.py:48–100` creates protected directories and denies write/delete sharing on pinned ancestors. Existing shared directories take the already-exists path without independent owner/DACL validation. `reconstruction_cleanup.py:74–94` compares normalized locator strings. That is not exhaustive identity resolution of short names, historical aliases or reparse-backed locators. No mistaken deletion was observed. Test these cases on NTFS before relying on ACL or alias exclusivity. Do not follow arbitrary external locators to resolve ambiguity.

**Gate** — Reuse side-effect-free pinned file observation across readers. Fail closed for substituted roots, reparse points and untrusted pre-existing parents. Test directory swaps during hashing, sharing violations, malformed paths, streams and long/short names. Convert observation failures into structured results. Keep Linux deletion blocked.

### M5 · Multi-query reads and whole-project planning do not scale consistently

**Reproduced.** With two WAL connections, commit one artifact between `report.py:report_database`'s total and grouped reads. One report returned total 0 and one frame by role. `verification.py:verify_database` and standalone `reconstruction.py:plan_reconstruction` also lack an encompassing read snapshot. Locked dispatch provides a stronger boundary. With a valid ordered chain of 1,050 artifacts, each depending on the next, `visit_artifact` at `reconstruction.py:327–358` raised `RecursionError`.

**Inspection.** Deep preparation and publication replan the project and hash unrelated registered artifacts while holding a writer lock. Helpers issue queries per recipe and per editorial record. The 16 MiB staging bound is enforced after generation, so a large interval set can consume memory before rejection. The verifier's recursive path enumeration should be measured on branching graphs.

**Gate** — Take a consistent read snapshot without committing caller work. Use iterative graph validation, bounded generation and batched reads. Measure query count, memory, writer wait and lease headroom on long movies. Limit execution validation to the pertinent dependency closure while preserving identity and collision checks.

### M6 · Identity levels and metadata strength need explicit labels

**Reproduced.** `fingerprint.py:29–107` takes ten deterministic 64 KiB samples. Two 1 MiB synthetic files differing only at offset 70,000 had equal sampled identities and different full digests. With no stored full digest, `register_source_media(..., include_full_sha256=True)` treated the second as the same revision and returned no full digest. Deep verification reported `SOURCE_SAMPLED_ONLY`. This matches the documented sampling limitation and the option's new-revision scope. It cannot establish byte identity. Preserve that distinction when presenting a relocation or reusing frame evidence.

`src/aeyes/video/probe.py:97–166` and `creation.py:47–75,104–127,170–198` preserve rational stream timing, dimensions, codec and selected color metadata. The parser defaults an absent stream index to 0. Stream disposition and full decode/normalization provenance are not supplied by that metadata alone. Test multiple video streams, attached artwork, variable frame rate, negative/nonzero start PTS, missing index and differing decode profiles before enabling reacquisition.

**Gate** — Show sampled versus full verification explicitly. Keep historical fingerprints immutable. Require explicit stream selection and an acquisition specification for any future source-based handler.

### M7 · A semantic result pin cannot substitute for an export digest

**Reproduced.** Two independently initialized, otherwise equivalent Pass 2 fixtures differed only in `cut_interval_id`. `database_input_hash(..., "pass2_run", "p2")` matched but the JSON bytes differed. `semantics.py:163–215` hashes ordered boundary values and interval times. `reconstruction_handlers.py:119–201` also emits database IDs. Task/result identity and association coverage deserve review against the canonical hash contract.

**Gate** — Keep semantic identity and serialized byte identity separate. Retain the current file digest checks. Test identifier-only changes and alternate result pairing. If an output must be reproducible from a pin across independently populated databases, settle the required semantic fields and version any changed hash domain. This observation does not show nondeterminism for unchanged rows.

## Low findings

### L1 · Repeated validation rules and private imports obscure responsibility

**Inspection.** The project package contains 7,467 lines including 1,658 lines of SQL. It has 42 tables, 143 triggers and six explicit indexes. The 1,492-line verifier maintains name lists and its own projections of model, scope, Pass 2 and recipe state. Compare the two review-scope validations in `verification.py:735–762,934–959`. `creation.py:104–206,287–440` repeats media validation and stream registration. `reconstruction_cleanup.py:12–16` imports private functions from recovery, publication and staging. `reconstruction_registration.py` and recovery also depend on staging internals.

**Simplify** — Map each invariant to its writer, database constraint, independent verifier and regression test. Consolidate pure input parsing, stream projection, path observation and phase-independent evidence checks. Keep independent semantic recomputation and final handle checks at mutation boundaries. Avoid a universal executor or a second persistent recovery log. The verifier should still be able to detect a writer's error.

### L2 · Status and operating instructions disagree

**Inspection.** These documents need reconciliation after findings are evaluated.

| Location | Contradiction or stale guidance |
|---|---|
| `README.md`, project database example | The read-only inspection block includes `relocate`, which changes current location and history. “To move” also suggests it moves the movie. It registers an already moved file. |
| `AGENTS.md`, current milestone, and `DECISIONS.md`, D-012 and pending work | Dispatch, staging, publication, registration and recovery still appear as pending. The branch has a narrow implementation for Pass 2 interval JSON. Retain the accepted constraints when updating status. |
| [Schema overview](https://github.com/Travillion/AEyes-Smart-Filters/blob/b3aa06c577b79921e70501ce5345f186ad9a81ad/docs/design/project-database-schema-v1.md), validation and next step, and [fingerprint policy](https://github.com/Travillion/AEyes-Smart-Filters/blob/b3aa06c577b79921e70501ce5345f186ad9a81ad/docs/design/project-database-source-fingerprint-policy.md), status | The overview references an older test baseline and repeats CLI commands. New-source registration is described as pending although `register_source_media` and `add-source` exist. |
| [Lifecycle policy](https://github.com/Travillion/AEyes-Smart-Filters/blob/b3aa06c577b79921e70501ce5345f186ad9a81ad/docs/design/project-database-lifecycle-and-completion-policy.md), lines 187 and 205 | Parent states are called unmodeled, then described as implemented. The actual parent status synchronization exists. It inherits H4's evidence gaps. |
| [Inventory](https://github.com/Travillion/AEyes-Smart-Filters/blob/b3aa06c577b79921e70501ce5345f186ad9a81ad/docs/design/project-database-v1-artifact-inventory-and-reconstruction-policy.md), current gaps, and [verifier implementation contract](https://github.com/Travillion/AEyes-Smart-Filters/blob/b3aa06c577b79921e70501ce5345f186ad9a81ad/docs/design/project-database-verifier-implementation-contract.md), lines 180–182 | Handler publication is described as absent. The first Pass 2 JSON handler ships. The inventory also describes decision history while the DSA decisions file persists the latest map. |
| [Execution contract](https://github.com/Travillion/AEyes-Smart-Filters/blob/b3aa06c577b79921e70501ce5345f186ad9a81ad/docs/design/project-database-v1-reconstruction-execution-contract.md), test requirements, and [handoff](https://github.com/Travillion/AEyes-Smart-Filters/blob/b3aa06c577b79921e70501ce5345f186ad9a81ad/docs/design/project-database-v1-current-handoff.md), remaining work | Orphan reporting appears in the test requirements. The verifier does not inventory staging or validate checkpoint envelopes. Explicit single-operation assessment is a different capability. Do not enable automatic orphan traversal. |

Use the handoff as the dated implementation index. Mark prototype reviews as historical and keep contracts focused on invariants, versions and explicit exclusions. Do not promote a proposal to accepted policy in a documentation cleanup.

## Reconstruction and filesystem review

These controls are worth retaining. None removes the need to correct the database and semantic findings above.

| Boundary | What is protected | Remaining limit or test |
|---|---|---|
| Plan → generate | `reconstruction_dispatch.py:_dispatch_in_transaction` uses a code-owned registry, exact project/recipe/output and a fresh plan. `reconstruction_handlers.py` emits deterministic UTF-8 JSON with integer PTS and rational seconds. | A plan grants no authority. H2, M2 and M7 distinguish semantic validity, readiness and byte identity. |
| Prepare → staged → verified | `reconstruction_staging.py:234–326` checks leases, creates a private attempt exclusively, writes and flushes, reopens and verifies content and schema. | A crash before a checkpoint can leave earlier state plus an occupied path. Preserve it. The default v1 deliberately lacks restart evidence. |
| Verified → published | `reconstruction_publication.py:_candidate,_install,publish_reconstruction` makes an independent file on the same filesystem. Linux uses an anonymous temporary inode and exclusive link via procfs. Windows uses a private candidate and a no-replace handle rename. Both reopen the destination. | Publication and SQLite cannot commit atomically. Installed bytes with only a verified checkpoint stay blocked even when identical. Test unsupported filesystems, disk full and name collisions. |
| Published → registered | `reconstruction_registration.py:42–129` holds handles across a writer transaction, appends a new artifact and a distinct output recipe, advances the checkpoint and completes the operation. No Pass 2 artifact input edges are expected. | Preserve the original identity and recipe. H5 closes the weaker generic route. Process-exit tests are not power-loss tests. |
| Explicit recovery | `reconstruction_recovery.py:96–261` serializes claims. Opt-in v2 binds the origin, native identities, parent chains and original staging attempt. Completed registry reconciliation is independent of cache availability. | A copied root, changed volume, identity reporting change or v1 restart can require investigation. A normal movie relocation differs from moving an asset tree with unfinished operations. Never backfill ownership from a digest. |
| Explicit cleanup | `reconstruction_cleanup.py:115–260` assesses first, then independently inspects under the lock. Windows disposition is by verified open handle. Unexpected entries and additional streams block removal. | A missing payload cannot prove the remaining directories belong to the operation. Keep them. Linux lacks the required handle-only unlink semantics. A directory-relative name can still change. No recursive deletion or age policy. |

### Windows 11 qualification still needed

- **Volume and access.** `windows_staging.py:48–100,119–194` relies on persistent ACLs, reparse-aware opens, sharing restrictions, fixed local NTFS for publication and deletion, and support for disposition by handle. Test an ordinary, non-admin Windows 11 account with inherited permissions, pre-existing shared directories, junctions, locked files, antivirus/indexer interference and unsupported volumes. Preserve failure diagnostics. Do not introduce a rename or unlink fallback.
- **Identity.** `reconstruction_evidence.py:68–99` hashes normalized directory identities and native file metadata. Windows Python 3.12 creation time and Linux metadata-change time do not mean the same thing. Validate the target Python 3.12.2/SQLite combination and supported later Python versions with cold restarts, identical copies, long Unicode paths, case aliases, different drives and database URI escaping. Pins assume a trusted project database and stable local identifiers.
- **Durability.** Linux directory fsync and anonymous link publication have different prerequisites from Windows file flush and handle rename. Hosted restart tests exercise abrupt process termination. Qualify storage failures separately on disposable volumes. Preserve manual investigation when the checkpoint and directory disagree. No unattended recovery, cleanup, network media access or cloud inference belongs in this qualification.

## Workflow integration decision

All paths in this table are under `src/aeyes/analysis/`. These observations describe the current file contracts. No workflow was modified or run against a user movie.

| Workflow | Required mapping before a writer can switch | Readiness |
|---|---|---|
| DSA archive and assessment | `directed_scene.py:109–143,407+` uses size plus first/last MiB for movie identity, archive image digests and individual response attempts. `directed_review.py:96–105` includes requested timestamp in a frame key. Project identity uses stream and signed PTS within a source revision. Preserve the legacy key and acquisition mapping when two requests decode the same frame. Verify fingerprints by their actual algorithms. | Read-only comparison only. Do not merge decisions by matching a timestamp or image hash. |
| Pass 1 legacy and v3 | `movie_run_manifest.py:27–129`, `review.py`, `pass1_v3_window_processor.py:53–125,271–378`, `pass1_artifacts_v3.py:44–59,284–357` and `review_v3.py:132–212,329–426` preserve windows, configuration revisions, input order, attempts, raw responses and evidence paths. Map each submitted ID and window attempt to a stable invocation. Distinguish no targets, failed parsing, exceptions, empty valid results and positive categories. Preserve window-level attempt numbering separately from run-wide uniqueness. | No authoritative import. H4 and the required-evidence policy must be resolved. Reacquiring a PNG is not rerunning inference. |
| Human review | `directed_review.py:595–666` overwrites the current classification in a map. Removing an override restores model behavior. That action differs from an explicit human clear. Keep human and model origin distinct. Never fabricate a correction history that was not recorded. Test a frame shared by multiple categories and review scopes. | Blocked by C1. Define how withdrawal, duplicate semantic scopes and unresolved conflicts are represented before import. |
| Handoff and Block Builder | `directed_blocks.py:68–122,265–315` stores effective decision provenance, overrides, sequences, gaps and a decision fingerprint. `pass2_handoff.py:113–159` compares the revision with the input archive, run and decisions. The database models ordered decisions, ranges and unique Handoff frames, but does not capture that full mapping or a direct selection-to-human-event chain. | Blocked by H1–H4. Demonstrate reproducible selection of the exact effective review snapshot and round-trip gap/override behavior. Keep padding unassessed until explicitly reviewed. |
| Pass 2 and exports | `pass2_planner.py:16–110` permits absent outer KEEP references. `pass2_boundary_resolution.py:79–100,137–171` distinguishes range limits, fallback and operational errors. `pass2_orchestrator.py:240–361` preserves envelopes, evidence, movie and revision identity. SQL requires a KEEP and CUT reference, with a much smaller method vocabulary. An interval-only export cannot recreate all per-block evidence. | Blocked by C2. Test lossless mapping for edge blocks and failure provenance. Resolve the lifecycle policy's unresolved-error distinction without changing the existing resolver. Preview and EDL remain separate outputs. |

### Bounded remediation sequence

Each milestone should end with a reviewable diff and a test or comparison that would have failed on this audit baseline. Do not bundle migration with any of them.

| Order | Scope | Exit evidence |
|---|---|---|
| 1 | Preserve immutable history and ownership — C1, H1, H3, M1 | A write matrix covering insert, update, delete, replacement and reparenting for every protected family passes on both OSes. Existing invalid fixtures report stable findings. Present any schema compatibility proposal before changing persistence. |
| 2 | Enforce editorial intent and semantic closure — C2, H2, M7 | A valid CUT lifecycle still registers. An all-KEEP cut, stale parent, changed membership, wrong pair and illegal fallback cannot reach trusted output. Verification identifies the offending record. |
| 3 | Close analysis evidence — H4 | DSA Boolean, Pass 1 positive and valid empty cases pass. Invalid, late and cross-scope outcomes cannot complete or alter completed coverage. Compare parser outputs to the database using synthetic fixtures. |
| 4 | Fence operations — H5, H6 | Only registration can complete reconstruction. Same-name stale callers and blocked-until-expired requests fail. Repeat crash, rollback and competing-process tests at all five checkpoints. |
| 5 | Make project creation and source binding reliable — H7, H8, M6 | Existing destinations survive failure. A failed creation is distinguishable from a usable movie. Unrelated fingerprints, stale relocation observations and ambiguous streams cannot silently bind. |
| 6 | Align verification, planning and file observations — M2, M4, M5 | Consistent read snapshots, bounded graph traversal and matching readiness reasons. No path mutation during inspection. Run Windows qualification and document unsupported cases. |
| 7 | Decide artifact roles and reduce duplication — M3, L1, L2 | A versioned policy and test matrix distinguish analytical completion, historical evidence, optional outputs and current availability. Removing optional bytes leaves canonical rows, reviews and decisions unchanged. Reconcile the status documents. |
| 8 | Read-only workflow comparison and integration review | Compare synthetic archives, manifests and exports with database projections. Account for every target, attempt, human action, gap and boundary. Prove conflict reporting, idempotent comparison and unchanged inputs. Seek separate approval before any migration or workflow switch. |

**Recommended next action** — Evaluate the two critical reproductions and agree on the integrity criteria for milestones 1 and 2. Retain existing production workflows, historical JSON and all ambiguous staging files. No implementation change is part of this audit.
