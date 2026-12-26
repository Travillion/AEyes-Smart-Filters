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

## Stage 4 DSA Pass 2 qualification

A saved native Block Builder revision can launch the shared Pass 2 engine
from the existing editor. Primary-stream software and qualified D3D11VA
acquisitions are supported. For D3D11VA, sample software candidates by local
seek and verify the selected occurrence against the sealed hardware census.
Software scdet evidence must identify that exact source stream and its
recorded PTS. The plan pins software processing builds and the original
occurrence evidence. Vision reference JPEGs are regenerated via D3D11VA and
must match the original acquisition digests. Candidate image bytes have
independent submission digests.
The run pins the exact revision, settings and ordered block IDs. An operation
lease fences each committed block and complete-result transaction. Explicit
resume takes ownership of the existing run and skips blocks with committed
results. A process exit can leave a block marked started without a result.
Its evidence remains visible and the block can be tried again. Pass 2 uses
the shared detector and vision resolver. Vision reads only regenerated
references whose bytes match their acquisition pins. The first vision
request pins the installed local model digest when the model is available.

The exact result is derived from the completed block checkpoints and
verified stream occurrences. The dashboard exports exact half-open
intervals and a Kodi EDL. A final CUT with neither a following decoded
frame nor a verified end-of-stream tick remains unresolved. The hardware
census establishes ordered occurrences and does not provide a verified
terminal duration. It renders an approximate playback preview
on request under D-017. KEEP-only revisions complete with an empty cut
list. Preview files and EDLs are derived outputs. Completing a native run
does not create sidecars beside the source or require temporary manifests.

The generated-media tests terminate a process between blocks, resume by
stable run ID, compare software results and vision submissions with the
qualified legacy route, check KEEP boundaries and the Kodi translation,
and decode the rendered MP4. A dashboard test launches and retrieves the
result of a KEEP-only revision using only the database and verified source.

## Stage 5 DSA artifact boundary

Native analysis replays missing JPEGs in memory and requires the original
submitted digests for model input. The review and Block Builder serve
regenerated JPEGs with separate digest headers. The review server reuses
source verification while the resolved file and its filesystem snapshot
match, and verifies again when they change. Native Pass 2 uses pinned
references and can build deliverables as explicit exports. The database
and verified source are sufficient to reopen completed work. Incomplete
model work also needs the applicable local Ollama model. The previously
qualified physical Windows D3D11VA and Pass 1 results remain part of the
handoff. The integrated dashboard path with D3D11VA acquisition and native Pass 2
completed workstation qualification. The
[consolidated native Windows procedure](project-database-native-dsa-windows-run.md)
records the workflow.

## Production readiness

| Area | Implemented and automated qualification | Physical workstation qualification and remaining limits |
|---|---|---|
| Native DSA | SQLite owns independent scene definitions, model evidence, coverage, human edits, immutable revisions and completed Pass 2 checkpoints. The generated fixture exercises a qualified hardware timing census with distinct image bytes and software boundary processing. | Carry forward D-019 through D-021 and the integrated native D3D11VA dashboard qualification recorded in the handoff. Current Pass 2 scope is the primary stream. Ambiguous frames, invalid regeneration and unverified terminal cuts block completion. |
| Artifact loss | Native review and vision regenerate from the source, and exact JSON and Kodi EDL can be rederived from stored intent. Preview rendering uses a new destination. | The verified source is required to regenerate images or render previews. Exact interval JSON, EDL, saved decisions and history remain accessible from SQLite. |
| Native Pass 1 v3 | The dashboard creates a scan with immutable source, cadence, windows and taxonomy. It starts or resumes the native runner, which retains requests, image digests, HTTP responses, retry and fallback evidence, and window coverage. The existing review interface reads and edits independent observations using SQLite. Completed windows can run the shared Pass 2 resolver from an immutable single-window editorial revision. | Previous Pass 1 Windows qualification covers legacy execution and mirrored evidence. Physically qualify native scanning, review and Pass 2 before cutover. Legacy Pass 1 depends on the original run manifest, attempt/window artifacts and review files. |
| Production default | Database-native DSA is explicitly selectable on new projects. | The native DSA dashboard is qualified for production use. Obtain explicit approval for a default authority cutover. Existing legacy workflows continue to use their files. |

For completed native DSA and Pass 1, durable records live in `.aeyes`. Retain the
verified source movie for media-backed views and preview regeneration.
Keep the application and applicable FFmpeg/PyAV runtime installed for media
processing. Unfinished model execution needs the configured, pinned local
Ollama model. Native workflows retain their evidence and intent without
separate JPEGs, manifests, review files, or derived exports. Preserve normal
SQLite sidecar files while the database is open. Use the dashboard backup
to copy an active project. [Backup and restoration](../project-workflow.md#back-up-and-restore)

## Native Pass 1 v3 scan and review

The database plan reuses the existing movie-anchored rational cadence, image
budget, non-overlapping windows, prompts and untouched taxonomy. Every target
belongs to a planned window. Before an Ollama request the scan records its
attempt, model tag and installed digest, prompts, image digests and ordered
source mapping. Exact response bytes are recorded when available. Primary
validation retries and the optional fallback use the existing window processor.
A transaction commits the validated window and all its assessed coverage.
Only positive findings become observations. Missing or unsuccessful windows
remain unassessed, including when previous windows have completed.

Opening the existing review interface regenerates images from the verified
movie and the original acquisition settings. Save, category correction and
withdrawal use observation-level compare-and-swap heads and append-only
events. An observation's disposition leaves other observations on the same
frame intact. An explicit resume claims the pending scan by project and scan
identity. An attempt with a recorded request and no HTTP response remains
visible with unknown delivery and the unfinished window can be retried.
Completed windows do not require their JPEGs, manifests or run directories.

The dashboard's single-window boundary plan uses explicit CUT or KEEP for
each frame with findings. It blocks opposing active review dispositions.
Saving the checked plan seals the ordered Handoff, review event pins,
original observations and explicit frame decisions in the shared Handoff and
Block Builder tables. Historical revisions can be reopened from the dashboard.

Pass 2 opens a saved Pass 1 window through the same native boundary engine
used for DSA. Choose **Run Pass 2** under its editorial revision and enter
one directed vision target for the window. The target is pinned to the
Pass 2 run and leaves taxonomy observations and review decisions independent.

Each boundary starts with shot detection. A shot must fit the task envelope
and the exact CUT/KEEP bracket. In particular, a shot on the last CUT frame
cannot be the exclusive end. If no eligible hit remains, the resolver attempts
vision with the verified KEEP and CUT reference images when the bracket
supports refinement. Vision uses the original acquisition JPEG digests.
An unresolved boundary uses D-010 exact fallback. Both native inputs use
the same block checkpoints, resume, exact half-open intervals, Kodi EDL and
approximate preview. Software-acquired and qualified D3D11VA-acquired
references use the recorded stream and occurrence evidence. Any policy that
combines observations or crosses windows requires separate approval under D-005.

### Native indexing and verification

The [occurrence indexing contract](project-database-occurrence-indexing.md)
describes source-level reuse, the explicit Intel hardware indexing option
for native software acquisitions, resume timing and full-source verification
boundaries. Complete the combined physical DSA and Pass 1 performance check
before considering production cutover.
