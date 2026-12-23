# Database authority transition

The user endorsed this staged roadmap at handoff `83a0429`. Qualification
uses an explicitly selected database-native mode on fresh projects. Legacy
analysis, review and Pass 2 keep their established authority. Historical
migration and production cutover require separate approval.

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

## Stage 1 DSA qualification

Create a fresh project with `aeyes project create <movie.aeyes> --source
<movie> --full-source-hash`. Use the printed project ID in the native commands.

```text
aeyes project dsa-native scene <movie.aeyes> <project-id> <scene-specification.json>
aeyes project dsa-native run <movie.aeyes> <project-id> <scene-id> --model <local-model> --batch-size 4
aeyes project dsa-native resume <movie.aeyes> <project-id> <run-id>
```

Scene creation seals one single-filter scene, source revision, verified stream
and qualified frame selections in SQLite. The scene input JSON can be discarded
after creation. Two independent scene definitions receive distinct review
scopes even when their selected frames overlap. Run creation pins the ordered
prompts, request options, frame acquisitions and JPEG digests. The first
execution session pins the digest reported by local Ollama for the selected
model tag. Further sessions require the same digest.

Before each request the run commits an invocation and ordered acquisition
references. A separate transaction commits the exact HTTP response body when
available, response interpretation, assessments and coverage. If the process
dies before this second commit, the next explicit resume records unknown
delivery for the open attempt and may resubmit that batch. Completed batches
are skipped. An explicit newer session fences commits from a superseded worker.
An interrupted run remains incomplete until its coverage is complete. Images
are regenerated from the verified source and matched against the pinned JPEG
digests before submission. SQLite and the verified source are the durable inputs.
The local model must be installed to execute unfinished work.

Generated software-decoded media and a loopback Ollama stub exercise parity
with the legacy requests and verdicts, invalid responses, retry exhaustion,
source and model pins, rollback and process exit before and after a response
checkpoint. D3D11VA uses the existing qualified acquisition and replay route.
Native execution on physical D3D11VA is a distinct check if that route later
requires qualification.

## Stage 2 DSA review qualification

The project dashboard opens the existing Directed Scene Review editor by
project and completed native run ID. The editor reads the original model
verdicts from completed coverage and the effective human decisions from the
scene's append-only review chains. The browser sends the heads it displayed
with each edit. The writer compares those heads within the transaction and
rejects stale edits. Corrections and withdrawals append events. A new model
run in the same scene retains the review state. A separately defined scene
has an independent scope even when frames overlap.

The dashboard and editor tests use only the generated source and the project
file. They exercise individual and bulk decisions, correction, withdrawal,
stale browser edits, overlapping scene scopes and image regeneration. A
visual response reports its regenerated digest separately from the
acquisition pin. Original model evidence remains immutable.

## Stage 3 DSA editorial qualification

The existing Block Builder reads a completed native run and the displayed
review heads. Saving atomically seals the ordered Handoff, original verdicts,
review-event pins, KEEP/CUT choices, explicit overrides, contiguous CUT blocks
and KEEP gaps, and exact decimal per-block thresholds. A stale editor cannot
save against newer reviews. Saved revisions reopen directly from the project
across later runs and reviews. The existing builder can start a fresh draft
from current decisions or make an editable copy when the saved review and
model run are still current. A historical view shows the original intent and
uses the same qualified image regeneration as human review.

The generated-media dashboard test verifies gaps, inherited human intent,
explicit KEEP and CUT overrides, exact per-block settings, stale saves,
reopening historical work after a rerun and withdrawal, and scope isolation.
