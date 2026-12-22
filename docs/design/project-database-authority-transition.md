# Proposed database authority transition

Status is **proposed for review**. The project dashboard reads existing project
records. Current analysis, review and Pass 2 commands keep their existing
authority through qualification. Approve each ownership change independently.

| Stage | Current operative dependency | Replacement and acceptance criteria |
|---|---|---|
| 1. Analysis checkpoints and resume | DSA archive, scene and run manifests, attempt artifacts and response directories. Pass 1 v3 run manifest, immutable plan revisions, completed window files and attempt records. | Resume by stable project ID and immutable plan, stream and model pins. Keep exact original payloads, image digests and ordered submissions. Prove interrupted writes, retries, fallback model changes and interrupted/failed windows produce the same attempt order and coverage as legacy. An unassessed window must remain incomplete. Exercise process termination across checkpoint boundaries on Ubuntu and Windows. |
| 2. Human review | Archive-local DSA decisions and Pass 1 observation-level decision files. Editors validate selected legacy snapshots. | Use the existing editors through a shared transactional review writer with stable observation/scope IDs, compare-and-swap heads and append-only edits. Prove corrections, withdrawals, concurrent edits, independent overlapping scopes and operation without visual caches. Keep contradictory observations inspectable. Any combined disposition requires separate review. |
| 3. Handoff and Block Builder | DSA legacy numbered Block Builder revisions, source run manifest, and review pins. Pass 1 has a read-only single-window planning adapter. | Reopen immutable Handoffs, original review heads, ordered frame identities, exact ranges, decision fingerprint and per-block options entirely from existing project records. Prove legacy parity for explicit CUT/KEEP overrides, no cross-window inference, stale-review detection, and preparation with no archive images. Decide combined Handoff semantics separately before extending scope. |
| 4. Pass 2 execution and results | Legacy archive image references, revision JSON, run manifest, block artifacts and run directory. An opt-in qualified result seals exact cut intervals and the evidence from that execution. | Run the shared boundary engine from the sealed revision with stable block checkpoint IDs. Record original boundary evidence and candidate selections. Kill and resume between blocks and test KEEP boundaries, candidate/fallback parity and exact decoded successors. Compare exact JSON and Kodi millisecond EDL with the existing qualified route. Validate preview playability independently under D-017. |
| 5. Artifact reconstruction | Legacy review directories still expect original images for some actions. Registered JSON handlers and qualified frame and Pass 2 adapters provide explicit recovery. | Use existing acquisition and result pins as recipes. Resolve sources by registered revision and verify identity on access. Serve regenerated review images with separate provenance, retain original submitted digests, and preserve every analysis, review and editorial identity across loss of visual artifacts. Verify trusted dispatch, blocked inputs, crash recovery, new destinations, atomic publication and no replacement on Windows NTFS and Ubuntu. |

During each stage run both paths against fresh projects and retain source
and file provenance for diagnosis. Use the earlier authority until parity and
failure testing pass and the user approves cutover for that stage. Keep rollback
possible by maintaining the original files and workflows throughout qualification.
Any historical backfill or disposal of archive bytes requires a separate
retention and migration decision. Use the existing project tables and
append-only evidence wherever they can represent the state. Avoid permanent
sidecars for a state already modeled in SQLite.
