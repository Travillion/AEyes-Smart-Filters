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
