# AEyes Project Database v1 — Current Handoff

- **Updated** December 26, 2026
- **Branch** `feature/project-database-foundation`
- **Merge status** Unmerged, with no pull request

## Project-wide snapshot storage

**Movie → Project storage** shows the on-disk size of SQLite and its
sidecars, tracked project JPEGs and registered preview videos under assets.
Opening the disclosure or refreshing measures current file sizes. The
confirmed delete action covers all source revisions, including registered
caches retained after Trash cleanup and older scoped display copies. It
fences explicit snapshot updates, blocks active movie work, verifies cache
bytes against their digests and reports skipped files. It retains analytical
and editorial records and supports existing frame regeneration under D-029.
Unknown files and external archives remain outside the operation.

The generated regression checks shared filenames, older scoped copies,
orphaned registrations, unverified bytes, repeat cleanup and regeneration.
The dashboard regression checks preview totals, cleanup and subsequent
backup, restore and byte-for-byte Movie EDL export with the durable records
preserved. Physical acceptance can use a finished disposable project to check
Explorer launch, cleanup totals and subsequent regeneration.
[Workflow](../project-workflow.md#manage-project-storage) ·
[Branch checks](https://github.com/Travillion/AEyes-Smart-Filters/actions?query=branch%3Afeature%2Fproject-database-foundation)

## Database foundation closeout

Movie now offers **Backup project** through the local file picker. The copy
uses SQLite's online backup API and is verified and published to an unused
destination. Use `aeyes project restore` with an expected project ID to
create a verified project at a separate path. Backup covers the native
database and excludes generated assets. Per D-031, permanent Trash deletion
uses explicit confirmation and dependency checks. Users may back up
separately. D-030 establishes the gate for future migrations.
This change keeps schema v1 and introduces no conversion step.

The bounded audit hardened scene export and preview destinations and checked
source acceptance, worker ownership and resume, shared snapshots, durability
of review and editorial records, Trash and Movie EDL replay. A generated
project is backed up via the running dashboard, restored through the CLI
without assets, reopened, and used to regenerate the saved Movie EDL after
the source and original import file move offline. Focused regressions also
cover concurrent commits, interruption, integrity, collision, deletion with
an unusable former automatic backup path and a destination changed during
preview rendering.

The Windows workstation check for this change is limited to backup, restore
and affected destinations. The accepted production qualifications below carry
forward. Pass 1 improvements, legacy retirement and the playback investigation
remain separate. [Closeout audit and Windows procedure](project-database-production-closeout.md) ·
[User workflow and recovery instructions](../project-workflow.md) ·
[Closeout branch checks](https://github.com/Travillion/AEyes-Smart-Filters/actions?query=branch%3Afeature%2Fproject-database-foundation)

## Baseline production qualification

On December 26, 2026, the user marked the following dashboard changes qualified:

- Accepting intentional source changes in place and when relocating a movie.
- Renaming DSA drafts, prepared scenes, and linked legacy scenes.
- Following Trash dependencies and confirming removal of scoped review records
  and export listings.
- Excluding retained DSA frame caches from the Artifacts view.

Earlier workstation qualifications cover Movie EDL and shared frame snapshots.
Database-native DSA remains the primary production workflow. The baseline
qualification was complete before the backup and restore changes.

The baseline implementation `d1c322c` passed 1,161 local tests with 12
skips. The following qualification record `51f601f` passed both hosted
workflows.
[Ubuntu and database checks](https://github.com/Travillion/AEyes-Smart-Filters/actions/runs/51990028247) ·
[Windows and NTFS qualification](https://github.com/Travillion/AEyes-Smart-Filters/actions/runs/51990028246)

## Accepting intentional changes to the source

D-025 now supports changes such as switching an MKV's default audio track.
In **Movie**, open the source revision marked **source changes detected** and
choose **Accept source changes**. Review the filesystem and fingerprint
differences and the available video checks, then confirm the video content
and timeline. Incompatible stream or timeline changes follow source
registration as a new revision. Existing projects with a registered
snapshot can use the action without migration or reprocessing. Older
registrations can use timing pins from saved native acquisitions and scans.
When **Relocate this source revision** finds a file that differs from the
original, choose **Accept source changes** in the relocation message. The
confirmation applies to the selected file and updates the current location
while preserving the original location in history.

The SQLite acceptance event binds the confirmation to the reviewed file
version. It retains the original source record, decoder indexes, frame
acquisitions, cache, reviews, editorial revisions, Pass 2 results and saved
Movie EDLs. Verification reports the user assertion independently of
original source digests. Under the optional full SHA-256 policy, use
**Verify source in full** once to establish the accepted file version's own
digest. The routine metadata policy needs no full hash.

The generated MKV regression switches the audio default flags with video
stream copy and checks the compressed video packet hashes and timing. It
covers confirmation, stale inspection rejection, reopen, occurrence reuse,
analysis, frame regeneration, Pass 2, and export. Incompatible replacements
are exercised separately. Hosted Ubuntu and Windows checks are tracked in
the [foundation branch workflows](https://github.com/Travillion/AEyes-Smart-Filters/actions?query=branch%3Afeature%2Fproject-database-foundation).

## Renaming a directed scene

**Directed scenes → Rename scene** updates the display name of a draft or
prepared DSA scene. A draft keeps its name when preparation completes.
Older saved scenes, including legacy DSA archives linked to the project,
can also be renamed by their registered scene ID.
**Revise scene** edits the analytical definition and creates a separate
scene revision. The analytical title participates in model prompts and the
archived evidence digest that identifies the review scope.

The name appears in the dashboard, native review and Block Builder, Pass 2
labels, and Movie EDL selection and origin labels. Future scene exports
default to the display name. Existing export paths, sealed evidence, and
saved Movie EDL recipes and pins retain their original values. Opening a
project without a display name uses the analytical title and requires no
migration.

The dashboard's Artifacts section excludes frame caches by role, including
retained DSA images whose acquisition was removed during Trash cleanup.
The files and database artifact records remain available to cache reuse and
diagnostics.

The generated-media regression exercises renaming a draft and a completed
scene, reopening review, preserving saved work, and exporting a saved Movie
EDL with identical bytes. See the [foundation branch workflows](https://github.com/Travillion/AEyes-Smart-Filters/actions?query=branch%3Afeature%2Fproject-database-foundation).

## Production workflow refinements

Full scene revision editing, chronological-group snapshot controls and the
Movie EDL disclosure are implemented. The [production workflow backlog](production-workflow-backlog.md)
records the acceptance criteria. Focused regressions cover revision validation,
preserved history, acquisition reuse and selective replay. A local DOM check
covers group selection, scene form values, and Movie EDL expansion and draft
retention across refreshes.

Earlier workstation qualifications carry forward. The original focused
procedure covered revising a prepared scene and a draft, deleting and
regenerating a chronological group, and refreshing the dashboard with
Movie EDL open and closed.
Changes to editorial boundary selection require approval. The bounded seek
investigation is tracked separately. [Pass 2 seek investigation](pass2-random-access-end-boundaries.md)

## Shared project snapshots

D-029 supersedes the view-local ownership used by the earlier Block Builder
fallback in `1fd4f25` ([Ubuntu and database](https://github.com/Travillion/AEyes-Smart-Filters/actions/runs/51889423952),
[Windows](https://github.com/Travillion/AEyes-Smart-Filters/actions/runs/51889423925)).
Snapshot reads and actions now use canonical frame IDs. The initiating scope
still controls selection, progress and cancellation. The optional
`frame_snapshot` table records a shared digest and decoder or an explicit
deletion. Old view-local deletion markers no longer suppress available
images. Old display copies remain readable and a confirmed delete also
removes those managed copies. No existing projects are rewritten on open.

Ruff, JavaScript syntax checks and four focused tests passed. Coverage
includes two scenes sharing a canonical frame, distinct
frames with identical JPEGs, older display copies, multiple findings, dashboard
and review access, saved revisions, cancellation and analysis-run purge.
See [branch checks](https://github.com/Travillion/AEyes-Smart-Filters/actions?query=branch%3Afeature%2Fproject-database-foundation).
The user confirmed the [shared snapshot workstation checks](project-database-native-production-requalification.md#assets-review-and-outputs)
passed. Earlier qualifications carry forward.

## Movie EDL milestone

Baseline `393c3c7` passed [foundation](https://github.com/Travillion/AEyes-Smart-Filters/actions/runs/51843082778)
and [Windows](https://github.com/Travillion/AEyes-Smart-Filters/actions/runs/51843082748).
[Movie EDL](movie-edl.md) adds explicit result choices, durable imported
evidence, rational normalization, immutable revisions, dependency protection
and regenerable dashboard products. The sidecar default now belongs to Movie
EDL. Individual scene EDLs use assets. MP4 is unchanged. Generated two-scene
replacement, offline regeneration and parser tests passed locally.
The first implementation `6397bbf` passed [foundation and full Ubuntu](https://github.com/Travillion/AEyes-Smart-Filters/actions/runs/51844845833)
and [full Windows and NTFS smoke checks](https://github.com/Travillion/AEyes-Smart-Filters/actions/runs/51844845849).
The initial local suite passed 1,146 tests with 12 skips. The follow-up groups
revised scene ranges, identifies unfinished work and protects duplicate import
locations. Ruff and 25 focused tests passed, including stale Trash rejection,
different encodes, asset relocation and Pass 1 compatibility. A local DOM check
against the loopback server exercised preview, ambiguity, sidecar inclusion,
save, replacement confirmation and Artifacts. See [current branch CI](https://github.com/Travillion/AEyes-Smart-Filters/actions?query=branch%3Afeature%2Fproject-database-foundation)
for subsequent checks. Movie EDL commit `18a75e8` passed
[foundation](https://github.com/Travillion/AEyes-Smart-Filters/actions/runs/51845571139)
and [Windows](https://github.com/Travillion/AEyes-Smart-Filters/actions/runs/51845571081).
The user confirmed [Movie EDL Windows acceptance](movie-edl.md#focused-windows-acceptance) passed.
Kodi 21 shared endpoints require particular attention. No other new production
blocker has been identified for the qualified native DSA path.

## Earlier foundation and qualification

The authority roadmap was endorsed at `83a0429`. The first opt-in
[database-native DSA checkpoint](project-database-authority-transition.md#stage-1-dsa-qualification)
now creates scenes and runs and resumes by project/run ID using only SQLite
and verified media. The generated-media tests cover legacy request parity,
response evidence, crash recovery, retries and source/model pins. The project
dashboard defines native scenes, creates and resumes runs, and opens the
[existing review editor backed by SQLite](project-database-authority-transition.md#stage-2-dsa-review-qualification).
The [native Handoff and Block Builder](project-database-authority-transition.md#stage-3-dsa-editorial-qualification)
save immutable revisions with review pins and per-block settings. Historical
revisions can be reopened from SQLite after a new run or review change.
The [native Pass 2 path](project-database-authority-transition.md#stage-4-dsa-pass-2-qualification)
starts from a saved primary-stream software or qualified D3D11VA revision, checkpoints each CUT
block, and exposes exact intervals, Kodi EDL and an optional approximate MP4
preview through the project dashboard.
The user's accepted physical Windows qualifications carry forward.
The [native Windows procedure and report](project-database-native-dsa-windows-run.md)
cover the native dashboard workflow in one run. See the production qualification
reported below.
D3D11VA Pass 2 reuses the hardware census for exact successors and checks
bounded software candidates against it. Model references use regenerated
hardware JPEGs and must match the original acquisition digests. The
[branch workflows](https://github.com/Travillion/AEyes-Smart-Filters/actions?query=branch%3Afeature%2Fproject-database-foundation)
track hosted Ubuntu and Windows validation. D3D11VA compatibility commit
`53302ce` passed [database and full Ubuntu](https://github.com/Travillion/AEyes-Smart-Filters/actions/runs/51261366226)
and [full Windows](https://github.com/Travillion/AEyes-Smart-Filters/actions/runs/51261366370).

[Native Pass 1 v3](project-database-authority-transition.md#native-pass-1-v3-scan-and-review)
now creates and resumes SQLite scans through the dashboard. It preserves
exact attempt evidence and independent review observations. The existing
review server can display regenerated JPEGs and write corrected decisions
and withdrawals directly to the project. The shared single-window adapter
checks a boundary plan using explicit frame decisions and saves immutable
Handoffs and Block Builder revisions. The dashboard runs and resumes shared
Pass 2 from saved Pass 1 windows. A run pins one explicit vision target.
Eligible shots take precedence, with vision and exact fallback used when
needed. It uses the same checkpoints and exports as native DSA.

## Production qualification and readiness plan

The user reports that the database-native pipeline passed physical qualification
on Windows with a production movie, including project relocation and interrupted
Pass 1 resume. Production-readiness findings include an apparent interruption
when opening a separate review, stale or missing progress, repeated preparation
and source reads, inaccessible frame caches after relocation, and workflow
navigation and export friction. The detailed December 24 handoff attributes
the suspected review idle timeout to stopping the dashboard. It records
46.5–52.6 seconds per routine hash of the approximately 55.9 GB source,
578.5 seconds for the cold hardware occurrence census, and 504.1 seconds
for warm software image extraction after restart. Warm extraction was about
91% of its run. The scenes differed in duration, so those measurements do
not establish a controlled comparison between image decoders. The reported
index reuse and Pass 1 resume succeeded. Exact decode IDs and the number of
skipped committed windows were not independently measured on that workstation.

Implementation order and acceptance criteria:

1. Native worker ownership and progress. A second caller cannot displace a
   live worker. Refresh shows committed coverage, active phases, interruptions
   and results. Review stays available while another scene runs. Cancellation
   preserves committed checkpoints.
2. Durable preparation and cache. Scene definitions survive a failed extraction;
   resume reuses compatible occurrence evidence. Confirm decoder selection and
   measure extraction phases. DSA retains all selected images; Pass 1 retains
   flagged images. Missing images can be regenerated, and moving the assets
   folder together with the project preserves cache resolution.
3. Source verification. Routine processing follows D-025. Trace each native
   workflow to prevent unintended full reads while retaining explicit
   verification and relocation provenance.
4. Workflow dashboard and exports. Keep DSA actions and saved editorial work
   together, surface real exports, prefill Windows-compatible destinations
   and confirm overwrites. Retain exact editorial intent per D-017.
5. Pass 1 configuration, regression suites, hosted Ubuntu/Windows CI and a
   focused physical requalification procedure for changed Windows workflows.

### Production readiness implementation

- Native DSA, Pass 1 and shared Pass 2 now hold per-operation worker locks
  across local processes. Locks release on process exit. The dashboard combines
  live ownership with SQLite coverage and blocks a duplicate Resume. File
  locks live in a hidden sibling worker directory; they carry no project
  evidence. Interrupted workers leave their committed batches, windows and
  blocks available for resume. Cancellation is cooperative; an in-flight local
  model request can finish before the worker stops.
- DSA saves scene definitions before media access. The preparation operation
  can be retried by ID. Index eligibility is established before extraction.
  The automatic route prefers a compatible hardware index for primary-stream
  software images. Explicitly selecting an index decoder pins the route.
  The preparation log records reuse or generation, decode ID, image count,
  and phase timings. Software extraction separately times the lossless NUT
  input and system FFmpeg normalization. Exact frame and digest requirements
  are unchanged. On a generated 1080p SDR H.264 Cloud fixture, software
  extraction of eight images took 5.17 s cold and 4.77 s after reopen.
  Lossless input writing and FFmpeg normalization together accounted for
  3.66 s and 2.89 s respectively. The warm preparation reused the exact
  stored decode ID and did no full hash. These measurements isolate phases on
  the fixture. The production HDR timings still require a comparable Windows
  repeat. Reusing JPEGs eliminates these phases for cache hits.
- The previous native archive computed JPEG digests without saving the image
  bytes. Its artifact rows described absent managed copies. DSA now saves all
  selected JPEGs, and Pass 1 saves at most the images with committed positive
  findings on the ordinary execution path. The cache uses relative, source-
  revision and digest-keyed paths. Valid original JPEGs bypass regeneration.
  Missing or mismatched bytes can be regenerated from the pinned acquisition.
  The project and sibling assets move together by default. Movie settings
  support an explicit relink to an existing assets folder.
- D-025 records the registered file snapshot at creation, registration and
  verified relocation. Existing projects with no snapshot are qualified once
  when their next writable native workflow establishes it. A read-only legacy
  qualification stays read-only. On-demand full verification reports whether
  it matched an earlier full digest or established one. Media changes retain
  revision semantics. Native preparation, analysis, review, Block Builder and
  Pass 2 use metadata checks by default. Full verification remains available
  in the Movie settings and as a stricter routine policy.
- Dashboard sections follow the Movie, Directed scenes, Full-movie analysis
  and Artifacts workflows. Scene runs, revisions and boundary results stay
  associated with their owners. Export destinations are editable and
  replacement requires confirmation. The EDL label identifies its editorial
  result scope. Cached JPEGs are excluded from the primary Artifacts view.
- The shared Pass 2 exact-shot filter rejects end-side shots without a
  following KEEP, and vision needs a KEEP reference. Under D-010 the terminal
  CUT fallback ends at the decoded successor or verified EOF. This can yield
  a single removed frame. The existing search and fallback semantics remain
  in effect.
- [Focused Windows requalification](project-database-native-production-requalification.md)
  covers the affected paths. The real production project was not opened in
  Cloud. The [branch workflows](https://github.com/Travillion/AEyes-Smart-Filters/actions?query=branch%3Afeature%2Fproject-database-foundation)
  report hosted verification independently of workstation requalification.

### Windows follow-up while reopening historical review

The supplied workstation log recorded a 46.125 s full verification of the
previously registered 55.9 GB source. The first JPEG responses then met closed
client connections during the response write. The subsequent 409s were attempts
to send a second response on those sockets. Saved decisions remained visible by
user report. Directed review treats an interrupted send as a disconnected
client and omits local access tokens from access logs. Native regeneration
tries a bounded interval around the pinned frame before falling back to the
original interval. It still checks the exact PTS and can cache matching bytes.

For an older project, **Movie → Verify source in full** records the checked
snapshot for subsequent metadata checks. Reopen review once the explicit
verification finishes. Use the explicit snapshot controls below for missing historical images.

### Explicit snapshot controls

Use **Conceal** or **Reveal** to change visibility without touching files.
**Delete frames** removes the selected frames’ managed JPEGs from every
project interface. A different canonical frame with identical bytes keeps
the file until its last use. **Regenerate frames** fills missing frames
once each using hardware by default or software by selection. Open views
refresh on return. Review and Block Builder revisions, Pass 1 findings and
dashboard previews all use the restored snapshot. Legacy archives are never
deleted. Analysis and Pass 2 retain their original digest requirements.

### Review navigation and stopping work

Review launch actions open their editor directly. Saving a scene or analysis run
collapses the completed form and focuses the next action. Snapshot regeneration
has a request-scoped **Stop** control that keeps saved images. Native directed
analysis records a stopped session and allows **Resume analysis** under D-027.
A previously cancelled run can also resume when its original cancellation
checkpoint and model pin are available.

The user reported Windows passes for directed scenes, ownership, and preparation.
They confirmed the explicit full source hash matches, routine full SHA-256 reads
were absent, and DSA preparation populated the assets folder. They also confirmed
valid image reuse in Human Review and Block Builder, regeneration of deleted
images, moving the database with its sibling assets, relinking separately moved
assets, and the default Kodi EDL and preview MP4 destinations.

The dashboard now shows a missing assets path and its relink action in **Movie**.
Pass 2 cancellation passed the workstation retest. It keeps prior committed
blocks and can wait for an in-flight Ollama request to return. **Resume Pass 2**
in Block Builder and the dashboard reopens the same pinned run and skips
committed blocks. Earlier cancellations can also resume from their recorded
session. The user confirmed that resume works on their workstation, completing
the requested workstation checks for this requalification.

### Scene revisions and dashboard Trash

**Revise scene** prepopulates the title, description, bounds, category,
instructions, exclusions, sampling rate, image decoder and occurrence decoder.
Saving creates a new preparation on the original source revision. A compatible
ancestor with the same qualified index, sampling schedule and encoding supplies
its acquisition evidence. Missing originals are replayed at their exact pinned
timestamps and verified by digest. The new revision has its own review scope
and preserves the original scene and history.

**Move to Trash** removes a scene, directed analysis run, Pass 1 scan or native
Pass 2 run from the dashboard. Dependent editorial revisions and results are
hidden with their parent. Restore items from **Trash**. The action changes
dashboard visibility and preserves the underlying evidence, assets and exported
files. Stop active work before moving it or its parent to Trash.

**Delete permanently** in **Trash** removes database-native scene and run
records after confirmation. Trash lists the analysis runs owned by a scene
and links to dependent work already in Trash. Follow that chain through
Block Builder revisions and Pass 2 runs before deleting the scene. Once
those dependencies are removed, the scene confirmation includes its saved
human review records, including earlier changes and withdrawals. The
confirmation applies only to the selected scene's review scope.

For Pass 2 runs, the confirmation lists the associated export paths.
Deleting the run can remove those listings from Artifacts while leaving the
files on disk. Trash identifies saved Movie EDL revisions that pin a result.
Those revisions still protect their inputs. Run purge removes only older
view-local copies owned by that run. Source-level caches and registered
assets can continue to serve other workflows. Legacy file-backed work
retains the reversible Trash action.

Pass 1 Human Review keeps the individual decision controls next to the frame
and advances to the next pending finding in review order. It keeps the current
frame selected when there is no later pending finding. **Build all** fills in
missing qualifying snapshots, and native reviews opened from the dashboard can
open the selected window’s Block Builder plan directly.

Project path selection uses the local file browser for legacy run folders,
movie relocation, asset relinking, and export destinations. Pass 1 **Delete
all** removes display copies whose associated findings were all rejected.
The Trash lists saved Block Builder revisions that block deletion of a scan or
analysis run. Remove dependent Pass 2 runs before permanently deleting a
revision. Shared handoffs, source images and human review decisions are retained
when other work still uses them.

## Production indexing and resume

A project now reuses compatible source-level occurrence evidence across
native scenes, Pass 1 scans and shared Pass 2, including after restart.
Native DSA and Pass 1 can explicitly select the Intel D3D11VA occurrence
route independently of software image extraction. Existing defaults are
preserved. Resume identifies unfinished windows before source preparation.
The dashboard shows persisted index eligibility and reports active verification,
packet reading, indexing, extraction and inference phases. Native DSA scene
creation and Pass 1 execution each use one full hash per independent operation.
See the [indexing contract and measured Cloud costs](project-database-occurrence-indexing.md).
Indexing milestone `94c1c68` passed both hosted workflows
([database and full Ubuntu](https://github.com/Travillion/AEyes-Smart-Filters/actions/runs/51364836228),
[full Windows](https://github.com/Travillion/AEyes-Smart-Filters/actions/runs/51364836067)).
The follow-up adds a bounded successor check to cross-decoder acquisition.
Its current hosted results are linked from the
[branch workflows](https://github.com/Travillion/AEyes-Smart-Filters/actions?query=branch%3Afeature%2Fproject-database-foundation).

The earlier indexing delay was about two hours. The later physical qualification
reports the timings above. Cold index interruption restarts from the beginning. Bounded acquisition
is supported with a qualified whole-stream index. The current global ambiguity
and EOF guarantees still require whole-stream evidence for initial qualification.

## Physical follow-up after `a00c882`

- The user confirmed that the generated nonzero-origin H.264 fixture passed
  on physical Windows. The accepted 4K HDR HEVC production result, which
  used zero origin and irregular PTS, remains a separate result.
- The user resumed an interrupted Pass 1 v3 scan to completion and reported
  positive findings in a second short scan with local Gemma 4 12B. Category
  correction, keeping and rejecting worked in review. Clearing a decision
  exposed a missing mirror call in the browser clear action. The save and
  clear actions now use the same opt-in checkpoint. The loopback regression
  verifies that parity matches after clearing and that the independent reject
  and the original category correction remain in history. On `8e7f0e6`,
  the user confirmed that clearing a saved decision on physical Windows
  returned `matched` and reduced the reviewed count. This completed the
  Pass 1 v3 physical procedure.

## Development since `101897e`

- `aeyes project list` and `aeyes project open` expose stable source, scene,
  scan, review, Handoff, Block Builder and Pass 2 IDs. The dashboard opens
  matching legacy editors only after explicit directory selection and parity.
  Verification and refresh use read-only connections. Relocation explicitly
  selects and verifies one source revision. Qualified exact JSON and Kodi EDL
  download from their pinned results. Preview rendering uses a new destination
  and retains D-017.
- Frame regeneration uses the pinned source, qualified decoder and exact frame
  identity. The recovered JPEG is transient and carries a digest comparison when
  the submitted digest is available. Existing archive files and SQLite records
  retain their original identities. New databases create the default asset root;
  `project init-assets` provisions it explicitly for older projects.
- Pass 1 can prepare a single completed window through the existing Block
  Builder and Pass 2 boundary planner using explicit CUT/KEEP for frames with
  findings. Opposing observation decisions block the plan. See the
  [Pass 1 parity and physical procedure](project-database-pass1-v3-parity.md).
  Pass 2 execution and saved revisions for this adapter remain outside this
  read-only slice.
- Creation checks the DSA acquisition SHA-256 with its registration read, saving
  one full scan on auto-creation. The offset fixture preflight verified
  4250 and 4750 PTS at time base 1/1000 with a 3-second origin in software.
  The [hardware procedure](project-database-hardware-windows-run.md) contains the
  remaining Windows D3D11VA case and the hash measurements. The production
  qualification below remains accepted.
- The [staged authority proposal](project-database-authority-transition.md)
  identifies legacy dependencies and acceptance gates. Cutover approval is pending.
- The [branch workflows](https://github.com/Travillion/AEyes-Smart-Filters/actions?query=branch%3Afeature%2Fproject-database-foundation)
  track hosted Ubuntu and Windows validation. The composite generated project
  test covers two source revisions, independent scenes, partial Pass 1, missing
  media and image artifacts, multiple editorial revisions and a regenerated
  JPEG with byte-for-byte unchanged SQLite history.

## Development since `f554c0c`

The baseline passed hosted [database CI and full Ubuntu](https://github.com/Travillion/AEyes-Smart-Filters/actions/runs/50983006723)
and [full Windows](https://github.com/Travillion/AEyes-Smart-Filters/actions/runs/50983006780)
before implementation began. Implementation commit `cc31cb1` passed
[database CI and full Ubuntu](https://github.com/Travillion/AEyes-Smart-Filters/actions/runs/50985544922)
and [full Windows](https://github.com/Travillion/AEyes-Smart-Filters/actions/runs/50985545012).
The [branch workflows](https://github.com/Travillion/AEyes-Smart-Filters/actions?query=branch%3Afeature%2Fproject-database-foundation)
show CI for the current tip.

- DSA can project newly opted-in D3D11VA primary-stream archives. It reuses
  a source-level hardware census when the source stream and FFmpeg build
  match. Bounded hardware metadata and JPEG replay qualify a new archive.
  Unknown, repeat or inconsistent PTS block projection. The production
  Windows result below covers 4K HDR 10-bit HEVC MKV, irregular PTS, and
  reuse across two scenes. The later generated nonzero-origin fixture also passed.
- Pass 1 v3 has a [read-only parity command and opt-in persistence contract](project-database-pass1-v3-parity.md).
  Durable legacy checkpoints remain the resume authority. Completed windows
  use shared model and coverage tables. Positive observations use independent
  human decision chains, including category corrections and withdrawals.
- The [project-centric workflow proposal](project-centric-workflow-proposal.md)
  identifies the first read-only entry point and the files still needed for edits,
  resume and artifact reconstruction. The endorsed authority roadmap now governs native DSA.

## Physical Windows qualification

The user confirmed that all latest physical Windows qualification checks in the
handoff at `021b69d` passed. Carry forward the regular-file NTFS, DSA writer,
editorial, and bounded D3D11VA diagnostic results below. The workstation
also completed the [Pass 2 and occurrence procedure](project-database-pass2-windows-run.md)
for the generated fixtures. Preserve that fixture coverage when extending
decoder qualification.

The standard-user Windows 11 run used full mode at `dfb7e7a` on fixed NTFS
with Python 3.12.2 and SQLite 3.43.1. The JSON recorded 352 passing checks and
test cases, zero failures, and two unsupported cases. All selected suites ran.
The two `test_cleanup_rejects_file_symlinks` variants could not create
a file symlink under that account. The separate junction cases passed.
The harness correctly reported overall status `unsupported`.

The user accepted leaving the two file-symlink cases unverified on this
workstation. Continue development for the supported configuration of regular
files and directories. Managed reconstruction paths must work without symlinks,
junctions, Developer Mode, or elevation. Keep the existing link and reparse-point
rejection checks and their tests. No policy change or rerun is required for
this workstation to continue read-only integration work.

The synthetic fixtures cover distinct stream origins and irregular PTS,
native Windows exclusive sharing, and process restarts. The accepted physical
run predates the generated repeat-PTS characterization below. Hardware decoder
equivalence remains unverified. See the
[qualification procedure](project-database-v1-windows-qualification.md) for
future runs and the [validation record](#validation) for hosted coverage.

The user accepted physical DSA writer qualification with local Ollama and
the review interface. Repeated legacy-to-database parity checks exited 0 and
human review persisted. All physical runs completed successfully. The existing
automated unsuccessful and interrupted-flow coverage remains in place, and
no additional deliberate physical failure runs are required. See D-019 and
the [DSA procedure](project-database-dsa-windows-run.md).

## Workflow evidence and editorial compatibility

`compare_legacy_response` checks exact DSA or Pass 1 v3 response content
against a completed v1 invocation using explicit ordered target and
acquisition evidence. It checks stream, PTS, time base and rational requested
time, as well as original verdicts, taxonomy labels and reasons. The
comparison uses a read snapshot and leaves the existing completion contract
intact. Source identity, taxonomy definition equivalence and submitted image
bytes require independent evidence.

Scratch tests cover separate acquisitions and conflicting model runs, invalid
response retention, Pass 1 empty targets and suspicious findings, legacy
observation corrections and withdrawals, archive-local review conflicts,
identical CUT geometry with different override histories, and Pass 2
requested versus decoded timing. The generated FFV1 fixture demonstrates
that distinct decoded images can share a PTS and that v1's canonical key
cannot distinguish them. This fixture qualifies software decoding and metadata
selection for that case. It excludes duplicate-PTS normalization and hardware
decoder equivalence.

The clarified fallback rules are implemented in the [opt-in editorial
contract](project-database-pass2-editorial-contract.md). Use the explicit
project API to install the isolated tables, observe a verified source stream,
record a result for a finalized Block Builder revision and export exact JSON.
The start fallback uses the decoded successor of KEEP. The end excludes the
following KEEP. Missing references use the supplied CUT edges plus a decoded
successor or verified stream end. The selected reference, executable boundary
and requested range are individually preserved. Legacy paths and their
historical results remain available.

The ambiguity index fences new canonical projection at detected repeated PTS.
The evidence API retains original input and response bytes and supports
unknown occurrence attribution. PyAV and FFprobe agreed on the generated
software fixture. The deployed hardware sampler has no qualified occurrence
key. See the [compatibility report](project-database-v1-workflow-compatibility.md)
for the remaining review, per-block settings and consumer playback limits.

## Opt-in DSA writer and read-only comparison

The [DSA parity contract](project-database-dsa-parity.md) covers the first
opt-in writer and comparison. The analysis runner mirrors newly opted-in
software archives and durable checkpoints into the project database. It
registers or checks the full source revision, reuses a sequential observation
for the same verified video stream, and qualifies acquisitions by JPEG replay, and links exact attempt
evidence to canonical submissions, retries, assessments and coverage.
The review server can append scene-local decisions, corrections and
withdrawals. Revised and overlapping archives have separate scopes.

The generated FFV1 and reordered H.264 tests use a local model stub. They
cover invalid text, transport failure, interrupted response publication,
idempotent resume, SQLite rollback, review divergence and ambiguous selected
PTS. A CLI run through a loopback HTTP model stub matched two frames after one
invalid response and a successful retry, with SQLite integrity OK and zero
foreign key violations. The legacy run still owns decisions about completed batches and the
legacy archive holds the JPEGs. Compare each completed run with the read-only
JSON CLI. Use the [Windows DSA runbook](project-database-dsa-windows-run.md)
for physical qualification. The [branch workflows](https://github.com/Travillion/AEyes-Smart-Filters/actions?query=branch%3Afeature%2Fproject-database-foundation)
run the full Ubuntu and Windows suites.

D-017 specifies exact database intervals, an approximate transcoded preview
and faithful Kodi EDL translation at the supported format precision.

## Opt-in DSA Handoff and Block Builder

Read-only editorial parity projects the selected run, exact source frames and
effective scoped review, then compares frame status, overrides, gaps and block
membership with a legacy Block Builder revision. The review server can mirror
new saves with `--project-database` and `--persist-editorial`. Ready Handoffs
and finalized Block Builder rows retain their source, run and human revision
pins. Tests reopen revisions after changing the run and review, and after
removing the test source and archive. Legacy saves and the existing UI still
drive Pass 2.

Physical Windows editorial qualification passed on the generated
software-decoded scene. The current read-only comparison matched, and the
user reported `matched` for the opt-in comparisons after saving before and
after a review edit. The database-only copy reopened revision 002 with the
original explicit KEEP at PTS 0 and the original inherited CUT at PTS 6144
in a 1/12288 time base.

Software DSA regression coverage now includes MKV with offset timestamps and
explicit selection of a second video stream. The writer reuses the registered
stream observation across scenes. The physical Windows 11 diagnostic reported
exit code 0 and JSON status `PASS` on the Intel D3D11VA adapter. On the
generated H.264 MKV, both decoders selected the same four frames at 2 fps
over movie time `[0, 2)`. The production D3D11VA image route matched its
metadata route, and both hardware extraction runs produced identical RGB
hashes. The report recorded zero mismatches. Both extraction routes select
frames before reporting PTS. The later occurrence census below measures the
hardware decode before selection.

See the [editorial contract](project-database-dsa-editorial.md) and
[physical Windows procedure](project-database-dsa-editorial-windows-run.md).

## Opt-in Pass 2 qualification

A new software Pass 2 run can pin its finalized database editorial revision
and record resolution evidence alongside the authoritative legacy files.
The qualified loader uses the original review decisions sealed in the
database revision, so a later review edit does not prevent running the
selected revision. A separate read-only comparison replays the decisions
against the stored decode sequence, distinguishes D-010 adjustments from
parity, and returns a content ID. Explicit persistence rechecks that ID
under a writer lock.
Reopen the immutable result by ID after later DSA runs, reviews and
Block Builder revisions. Rebuild exact JSON and Kodi EDL text from SQLite
alone. Rendering an approximate preview uses the verified source and an
explicit new destination. See the
[Pass 2 contract](project-database-pass2-editorial-contract.md#qualified-workflow).

Physical Windows Pass 2 qualification passed on the generated 24 fps
fixture after the pinned-review fix in `b62fb8c`. Run
`pass2-qualification-971fa447f02342818a894a12e06d69c6` completed one block
with zero failures. Ollama evaluated three start candidates. The
`compatible` comparison, block and run manifest hashes, and recovered
exact JSON agreed. The recovered result ID was
`176cad7645098ab885684697d4f7b5e08661c135cad3b22b9870b9f7c2ae221c`.

The vision start matched at PTS 6144. With no following KEEP, the exact
fallback used the decoded successor at PTS 6656 as the exclusive end.
The one-frame cut is `[6144, 6656)` at time base `1/12288`, or
`[1/2, 13/24)` seconds. The legacy end at 1 second was reported as
`exact_contract_adjustment`. The recovered Kodi EDL contains
`00:00:00.500 00:00:00.542 0`. The user confirmed the recovered MP4
played normally and reported no visible jump during playback. The JSON
and EDL establish the intended interval. The visual check establishes
playability under the approximate preview contract in D-017.

The metadata-only D3D11VA census reads hardware surfaces before selection,
leaves repeated PTS as distinct local ordinals, and compares multiplicity
with FFprobe packet metadata without software image decoding. An optional
short-fixture reference compares ordered PyAV decode PTS. On the physical
Windows H.264 fixtures, the unique report was `compatible` with 96 decoded
frames and zero differences against the packet census or ordered software
reference. The repeated report was `unsupported` with 24 decoded frames
and 12 ambiguous PTS, each retaining two distinct ordinals. Hardware and
software agreed on those ordinals, and the packet counts agreed. These
results qualify the tested fixtures.

### Production D3D11VA on a local movie

Physical Windows qualification of the writer introduced in `cc31cb1` used
a local 3840 × 2160 HEVC 10-bit MKV (`yuv420p10le`, BT.2020, SMPTE ST 2084/PQ). The source had irregular
PTS spacing, a `1/1000` stream time base, and a first PTS of zero. The Intel
D3D11VA census reported `compatible` with 167,760 decoded frames and 167,760
source packets, zero packet census differences, and zero ambiguous PTS.

Scene A completed and matched with two assessed frames at 2 fps, SQLite
integrity `ok`, and zero foreign-key violations. Scene B initially matched in
a separate database. The user then confirmed that scene B matched again
against scene A's database and reused the same decode ID
`8f997638543bdb35d760fc09f93355774c3c7b82e83dda10d4b3a0ae29d176ae`.
Archived scenes and their review scopes remain independent.

The initial project verification reported `ASSET_ROOT_UNAVAILABLE` because
the sibling `qualification.assets` folder was absent. New projects now
provision that root and older projects can do so with `project init-assets`. The original JPEGs are in the scene
archives. Missing managed JPEG copies may be reported as warnings.
The source fingerprint check still reads the full movie during acquisition
and parity, even when the occurrence census is reused.

The [Windows hardware procedure](project-database-hardware-windows-run.md)
also describes the separate nonzero-origin fixture. Carry forward the
two-scene reuse result and the prior accepted Pass 2 and hardware fixtures.

## Audit remediation and second review

Read the [remediation ledger and second audit](project-database-v1-remediation-ledger.md)
alongside the [original findings](project-database-v1-foundation-audit.md).
All 19 findings have a disposition, regression evidence or a documented limit.
The project layer supports the initial opt-in DSA writer alongside synthetic
comparison fixtures. Historical migrations remain on hold.

- Supported writers enable foreign keys and recursive triggers. Original v1
  files receive connection-local guards without a persistent upgrade. Use
  `connect_database`. Independent SQLite clients can bypass application safeguards.
- Recompute editorial ancestry and exact KEEP/CUT transitions before trusting
  any export. The historical v1 handler validates its original task format.
  The opt-in writer and exporter validate actual decoded successors, an exact
  exclusive end, and protection of all supplied KEEP frames.
- Operation ownership includes the attempt. Pass `attempt_number=lease.attempt_number`
  to heartbeat and finish. Generic completion cannot register a reconstruction.
- Verification, inventory and planning use a consistent read snapshot. The
  verifier distinguishes schema-only validity from a structurally ready movie
  via `movie_ready`. Current payload availability is a separate observation.
- Rebuilds are append-only. Use the completed operation's registered output ID,
  never an implicit latest version. The only executable output is optional
  Pass 2 JSON. Its absence cannot erase analysis or editorial work.

## Scratch prototype recovery

The original isolated SQL/Python scratch prototype could not be recovered from the active container, temporary workspace, conversation files, or inspected repository branches. The scratch kernel and `/tmp/aeyes-schema-check` are gone. The exact 82,921-character SQL source and 1,453-line test file were not recovered.

Historical scratch results remain useful design notes only: 42 tables, 121 triggers, 16 indexes, 38 tests passing, and a wheel/resource smoke test under Python 3.13.5 / SQLite 3.46.1. They are not the current implementation and must not be represented as current validation.

The current `src/aeyes/project/` package is a fresh reconstruction from the committed schema and integrity contracts.

## Current implementation

The core v1 schema contains **42 tables, 188 persistent triggers, and 6 explicit indexes**. The opt-in editorial extension adds four tables and associated guards.

| Module | Responsibility |
|---|---|
| `schema.sql` | Project, source, frames, DSA, Pass 1, model runs, review, Handoff, Block Builder, Pass 2, artifacts, reconstruction |
| `database.py` | Guarded connections, schema catalog, atomic initialization and read snapshots |
| `editorial.py` | Collection recomputation and historical v1 interval validation |
| `pass2_evidence.py` | Sequential software decode, verified EOS evidence, and duplicate-PTS retention |
| `pass2_editorial.py` | Opt-in exact boundaries, result pins, and JSON export |
| `artifact_policy.py` | Export role, locator and single-handle observation policy |
| `creation.py` | Atomic `.aeyes` creation, initial source registration, and subsequent same-source relocation / changed-encode revision registration using FFprobe and sampled fingerprints |
| `fingerprint.py` | Deterministic `sampled-sha256-v1` (10 × 64 KiB samples), optional full SHA-256, file stability checks |
| `source.py` | Verified source relocation while preserving source revision identity and location history |
| `paths.py` | Default sibling asset-root path: `<project-stem>.assets` |
| `hashing.py` | Canonical compact JSON and versioned domain-separated SHA-256 |
| `semantics.py` | Versioned hash payloads for frame sets, ranges, Handoff, Block Builder, and Pass 2 |
| `operations.py` | Transaction-safe worker claim, heartbeat, finish, interruption, validated resume, and lease/CAS-protected reconstruction checkpoint transitions |
| `reconstruction.py` | Read-only recursive artifact planner and semantic input pin validation |
| `reconstruction_handlers.py` | Pure, hash-verifying Pass 2 cut-interval JSON builder; no filesystem or database writes |
| `reconstruction_dispatch.py` | Read-only handler registry, validated context, and in-memory output |
| `reconstruction_staging.py` | Prepare and claim a fresh operation, stage, and verify Pass 2 JSON |
| `staging_files.py`, `windows_staging.py` | Directory and file identity checks, private staging and Win32 handle operations |
| `reconstruction_publication.py` | Explicit atomic no-replace install and verification before committing `published` |
| `reconstruction_registration.py` | Recheck the publication, append artifact and recipe provenance, and complete the operation atomically |
| `reconstruction_evidence.py` | Database-native provenance validation and versioned filesystem evidence |
| `reconstruction_recovery.py` | Explicit lease reclamation and reconciliation of one reconstruction |
| `reconstruction_cleanup.py` | Read-only assessment of one registered operation and separate handle-only cleanup |
| `verification.py` | Read-only integrity, semantic, provenance, lifecycle, source, artifact, Pass 2, and reconstruction checks |
| `report.py` | Read-only inventory summary of sources, frames, workflows, reviews, editorial work, and artifacts |
| `main.py` | Project create, verify, report, relocate, and add-source CLI commands |

### CLI surface

Create a new project and register its first source:

```powershell
aeyes project create "Alien.aeyes" --source "D:\\Movies\\Alien.mkv"
```

The command requires FFprobe, registers all video streams and their rational time bases/color metadata, computes a sampled source fingerprint, and makes the initial verified source revision active. Full-file SHA-256 is opt-in with `--full-source-hash`.

Verify and report without modifying the database:

```powershell
aeyes project verify "Alien.aeyes"
aeyes project verify "Alien.aeyes" --deep --json
aeyes project report "Alien.aeyes"
```

The default asset directory is a sibling named `Alien.assets`. The verifier checks it when artifact records exist; `--assets-root` overrides the default.

After moving a movie, explicitly register its verified new location. This command writes locator history and leaves the movie in place.

```powershell
aeyes project relocate "Alien.aeyes" --source "E:\\Movies\\Alien.mkv"
```

Relocation checks file size and sampled fingerprint, and also checks full SHA-256 if one was stored. It retains the previous locator as history. A mismatch is rejected without changing the database.

Register a source candidate, relocating it when identical or creating a new immutable revision when it is a different encode:

```powershell
aeyes project add-source "Alien.aeyes" --source "<path-to-new-encode>"
```

The implementation is in `register_source_media()` and is covered by `tests/test_project_source.py`, including same-source relocation and changed-encode supersession. A new revision preserves the previous revision and its analysis history, registers the new video streams, and updates the active source revision.

## Important integrity behavior

- One `.aeyes` database per movie; large media/image assets stay outside SQLite in a managed sibling directory.
- Source revision identity is separate from path. Relocation preserves identity; `add-source` creates a new superseding revision for a different encode while preserving old history.
- DSA requests and Pass 1 scans pin exact source revisions, target/profile revisions, and sealed input frame sets. Each links one-to-one to its model run; lifecycle status is synchronized.
- DSA remains prompt-directed Boolean analysis. Pass 1 remains positive taxonomy findings only.
- Model runs require exact frame coverage to complete. Partial runs are explicit; skipped/unsupported/failed outcomes do not silently count as assessed.
- Human review is independent ground truth, append-only, and tied to an exact review scope. Corrections form a linear successor chain.
- Handoff frames are unique, with range provenance stored separately. Padding/gap-fill frames remain unassessed and need editorial decisions.
- Ready Handoffs and finalized Block Builder revisions are immutable.
- Pass 2 pins the exact Handoff and Block Builder hashes. Boundary tasks/results and half-open cut intervals preserve provenance and stream time bases.
- Artifact dependency cycles are rejected. The verifier checks path traversal, absolute/UNC paths, symlink/reparse escapes, file presence/size, and deep digests.
- Verification is read-only. It does not repair, delete, recover, or mutate state.
- Initialization rejects non-empty databases and active caller transactions; schema creation is atomic. `schema.sql` is included as a wheel package resource.

## Validation

Native DSA checkpoint CI passed on
[Ubuntu](https://github.com/Travillion/AEyes-Smart-Filters/actions/runs/51246529471)
and [Windows](https://github.com/Travillion/AEyes-Smart-Filters/actions/runs/51246529479) at `fb10554`.
The database-native review checkpoint at `383373d` passed on
[Ubuntu](https://github.com/Travillion/AEyes-Smart-Filters/actions/runs/51247195170)
and [Windows](https://github.com/Travillion/AEyes-Smart-Filters/actions/runs/51247195221).
The native editorial checkpoint at `95e7bef` passed on
[Ubuntu](https://github.com/Travillion/AEyes-Smart-Filters/actions/runs/51247626562)
and [Windows](https://github.com/Travillion/AEyes-Smart-Filters/actions/runs/51247626609).
The [branch workflows](https://github.com/Travillion/AEyes-Smart-Filters/actions?query=branch%3Afeature%2Fproject-database-foundation)
include native Pass 2 and the latest dashboard checks.

The format 2 runner baseline at `dfb7e7a` passed
[focused CI and full Ubuntu](https://github.com/Travillion/AEyes-Smart-Filters/actions/runs/50707396620)
and [full Windows](https://github.com/Travillion/AEyes-Smart-Filters/actions/runs/50707396644).
Earlier qualification baseline was at `074776eb5bed337aa2368955304d25014bdde21d`.
See [focused CI and full Ubuntu](https://github.com/Travillion/AEyes-Smart-Filters/actions/runs/50702325365)
and [full Windows](https://github.com/Travillion/AEyes-Smart-Filters/actions/runs/50702325375).
The accepted physical qualification record at `69103c1` also passed
[focused CI and full Ubuntu](https://github.com/Travillion/AEyes-Smart-Filters/actions/runs/50738781123)
and [full Windows](https://github.com/Travillion/AEyes-Smart-Filters/actions/runs/50738781182).
The pinned-review fix at `b62fb8c` passed [full Ubuntu and focused CI](https://github.com/Travillion/AEyes-Smart-Filters/actions/runs/50980594942)
and [full Windows CI with hosted NTFS smoke](https://github.com/Travillion/AEyes-Smart-Filters/actions/runs/50980594968).
The [branch checks](https://github.com/Travillion/AEyes-Smart-Filters/actions?query=branch%3Afeature%2Fproject-database-foundation)
track subsequent runs.

Earlier hosted baseline counts are retained below.

| Hosted Python 3.12 | Focused | Full repository |
|---|---|---|
| Ubuntu | 314 passed, 11 skipped | 1,034 passed, 11 skipped, 84 warnings |
| Windows | 325 passed | 1,045 passed, 84 warnings |

Both focused jobs passed configured Ruff, wheel build, wheel install and
packaged schema smoke. Ruff also passed locally on the qualification additions.
The isolated qualification runner on Linux passed 323 tests with 11
Windows-only skips using Python 3.12.14, SQLite 3.53.1, FFmpeg 7.1.5 and
PyAV 19.1.0. See the physical Windows result above.
All 84 warnings were reproduced in 56 shared video tests and trace to
deprecated PyAV video stream setters. See the compatibility report for
the forward-compatibility implications.

## Artifact and reconstruction audit

The observed DSA, Pass 1 legacy/v3, Block Builder, and Pass 2 output families have now been inventoried in `docs/design/project-database-v1-artifact-inventory-and-reconstruction-policy.md`. The document separates immutable analytical provenance, human-authored decisions, canonical reusable frames, rebuildable evidence caches, optional downstream outputs, and operational manifests/checkpoints. It also records the current schema/service gaps without changing existing workflow behavior.

Important findings:
- Source revision creation for a changed encode is implemented and tested; the earlier remaining-work item was stale.
- The schema has an artifact registry and immutable recipe/dependency records. The planner, pure Pass 2 export builder, and trusted in-memory dispatch are implemented. Publication is explicit. Registration is transactional. Role policy v1 covers this optional export. Legacy role mappings remain proposals.
- The verifier now checks required schema tables, triggers, indexes, and critical columns; invocation terminal-state and invocation-frame consistency; review-scope taxonomy provenance; human-assessment supersession integrity/cycles; active-source ownership; frame-acquisition and invocation-frame provenance; DSA assessment presence; run-coverage ownership/outcomes; artifact paths/sizes/deep digests; and reconstruction recipe/dependency integrity.
- Recipe dependency edges model artifact inputs; immutable database-native inputs are separately pinned in recipe configuration and validated by the planner. The execution contract covers trusted dispatch through registration and explicit recovery.
- Existing manifests remain necessary for current workflow resume behavior; they cannot be retired until database operations/checkpoints replace that behavior.

## Reconstruction planner implementation

A first pure planner now exists in `src/aeyes/project/reconstruction.py`, exported as `plan_reconstruction()`. It returns deterministic `ready`, `blocked`, `unsupported`, and `already_available` items without mutating the database or filesystem. It evaluates artifact dependencies iteratively, detects cycles, checks safe paths/recorded sizes (and optional deep digests), validates allowlisted database-native input references and semantic pins, and checks handler/tool capabilities supplied by trusted code.

Recipe configuration v1 is constrained to `schema_version`, `database_inputs`, and `parameters`. Recipe JSON cannot select code, shell commands, or executables. Supported database input types are source revision, frame set, range-selection revision, Handoff, finalized Block Builder revision, and completed Pass 2 run. `database_input_hash()` provides deterministic pins.

### Trusted in-memory dispatch

Use `TRUSTED_HANDLER_SPECS` for advisory planning. Call
`build_reconstruction_output(connection, project_id, recipe_id, output_artifact_id, asset_root=...)`
explicitly on an idle connection. The service opens a fresh SQLite read transaction,
replans with deep checks against the supplied asset root, and requires that exact
recipe/output pair to be ready. Only the code-owned Pass 2 JSON handler can run.
It requires exactly one completed, pinned Pass 2 run, no parameters or artifact
dependencies, and the declared export role and JSON media type. Duplicate JSON
keys are rejected. Source ownership and Handoff provenance are checked against
the run. A nullable artifact source is resolved from the run, never the active source.

The frozen context records the existing recipe/output and validated input identities.
The builder recomputes the result hash from persisted rows. The return value contains
the context, role, media type, and bytes. It grants no permission to publish or reuse
the old destination. Staging revalidates after lease acquisition. Registration checks the
publication and input pins again. The SQLite snapshot cannot freeze filesystem state.

## Reconstruction execution contract

A separate execution contract now defines the safe boundary between the read-only planner and explicit reconstruction. It specifies a strict versioned operation checkpoint, trusted handler interface, input revalidation, private staging, output schema/size/digest verification, atomic no-overwrite publication, immutable artifact registration, and explicit crash recovery. The first vertical slice is a deterministic Pass 2 cut-interval JSON export derived from completed database-native results; it is not required for analytical completion and does not rerun analysis.

The checkpoint transition API is implemented in `operations.py` as `advance_reconstruction_checkpoint()`. It validates a strict versioned envelope, enforces the phase sequence, checks the active worker lease, uses compare-and-swap, and preserves caller-owned transactions through a savepoint. The first pure export builder is implemented in `reconstruction_handlers.py`; it recomputes the persisted Pass 2 semantic result hash before returning canonical JSON with exact rational seconds. It does not write files or mutate the database. The staging service below calls the dispatcher and the checkpoint API. Publication and registration are separate explicit calls.

### Lease-protected staging and verification

Use an idle SQLite connection and the same existing, trusted asset root for all four calls.
The application supplies the root. Neither recipe JSON nor the checkpoint can select it.

1. Call `prepare_reconstruction(connection, project_id, recipe_id, worker_id, asset_root=root)`.
   It checks readiness, allocates fresh operation and output IDs, records a prepared
   checkpoint, and calls `claim_operation` in one transaction. The default lease is
   60 seconds. Pass `recoverable=True` to opt into the v2 evidence format. The recipe still refers to the original artifact. The checkpoint
   records the new output ID and intended path `exports/pass2/<id>.json`.
2. Pass the returned lease to `stage_reconstruction(connection, lease, asset_root=root)`.
   Only a running initial or validated recovered attempt with a current matching owner and prepared checkpoint
   qualifies. The service replans and checks the live lease immediately before
   generation and again before filesystem writes. It rejects empty output and
   payloads over 16 MiB before creating directories. The cap applies to generated
   bytes and bounded reads. The pure builder still constructs the export in memory.
3. The service creates `.staging/<operation-id>/<attempt>/payload.tmp` exclusively.
   POSIX uses private permissions and directory-relative opens without following
   links. Windows requires persistent ACLs, pins directories against replacement,
   and rejects reparse points. Existing operation directories are collisions.
4. After flush and fsync, the service commits `staged`. It reopens the file,
   checks identity, length, SHA-256, exact bytes, canonical JSON, provenance and
   interval values against SQLite, then checks the bytes again. Only the separate
   `verified` transition pins length and digest. Both transitions use the leased
   compare-and-swap service. SQLite immediate transactions serialize these phases
   with other writers, so allow time for deep planning and disk I/O.

Staging returns a dictionary-compatible `VerifiedCheckpoint` and leaves the
operation running. Retain this object for publication. It captures the original
input context, file metadata and ancestor identities in memory without changing
the v1 checkpoint schema. A serialized checkpoint lacks those identities.

### Atomic publication through the published checkpoint

Call `publish_reconstruction(connection, lease, verified, asset_root=root)`
explicitly with the original staging result. The service checks the database
lease, verified state and trusted destination policy, opens the same staging
tree, and validates the single-link payload against its identity, size and SHA-256.
It reruns planning and the trusted deterministic builder inside a SQLite immediate
transaction to compare the current input context and canonical bytes. This holds
a writer lock through filesystem publication. Allow sufficient lease time.

The only destination is `exports/pass2/<new-output-id>.json`. The service writes
a separate private copy from the verified bytes, flushes and verifies it, then
rechecks the staging file and lease. This isolates the published file from
later edits to the retained `payload.tmp`.

- Ubuntu uses an unnamed `O_TMPFILE` and a single exclusive `linkat` via
  `/proc/self/fd` into a pinned directory. The destination directory is synced.
  Filesystem support for the unnamed file, descriptor link and directory sync
  is required. Managed directories must be user-owned and protected from other writers.
- Windows requires local fixed NTFS with persistent ACLs. It creates a private
  `publish.tmp` inside the attempt, holds the file against writes and deletion,
  and renames it by handle with `FileRenameInfo` and replacement disabled.
  Failed installs may retain this candidate for inspection.
- Neither path permits replacement or a cross-filesystem copy fallback. Both
  reopen the destination, verify its identity, size and SHA-256, advance via
  the leased checkpoint API, then recheck the installed file before commit.

**Crash window.** A destination may exist while the checkpoint still says
`verified` if installation succeeded but reopening, lease validation, checkpoint
advancement or commit failed. A competing writer may also own that path.
Preserve the checkpoint and all files for explicit investigation. Even matching
bytes do not authorize adoption, overwriting or removal. This case requires
manual investigation even with v2 evidence. No automatic recovery or cleanup runs.

Success leaves a running operation at `published`, an unregistered export and
the original staged payload. SQLite and the filesystem cannot commit together.
Keep the returned `PublishedCheckpoint` for the registration call. It carries
the file and destination directory identities, validated input context and exact
recipe configuration in memory. The persisted v1 checkpoint remains unchanged.

### Transactional registration

Call `register_reconstruction(connection, lease, published, asset_root=root)`
with the original publication result and the latest lease returned by claim or
heartbeat. Registration requires an idle connection and the current validated
attempt. A JSON checkpoint alone cannot authorize registration after restart.

Within one `BEGIN IMMEDIATE` transaction the service checks the worker, lease,
checkpoint, output ID and destination policy. It pins the existing directories,
opens the published file without creating paths, and verifies identity, length,
SHA-256 and canonical JSON. It checks source and project ownership, the ready
Handoff, finalized Block Builder revision, completed Pass 2 result and exact
intervals. It recomputes the semantic result from database rows without invoking
the handler or rewriting any files.

Registration appends an available artifact using the prepared output ID and the
run's source revision. A fresh recipe ID points to this new artifact and preserves
the original recipe type and configuration. The operation still references the
original recipe. Pass 2 v1 has no artifact dependency edges. An unexpected edge
blocks registration. The service advances to `registered`, completes the operation,
clears the lease and checks the file again before commit.

A failure before commit leaves the previous committed state and files intact.
After commit the artifact, new recipe and completed operation are authoritative.
Tests terminate child processes immediately before and after commit and reopen
the on-disk database. They also inject SQL failures at all four writes and race
two independent connections. Staging remains in place in both crash cases.

### Explicit recovery

Read the [checkpoint matrix](project-database-v1-reconstruction-recovery.md)
before attempting reconciliation. The original v1 tables and checkpoint formats remain compatible. The default
v1 operation format remains live-process only. Use `recoverable=True` during
preparation to record native identities for a new v2 operation. The evidence
pins bind the operation and source, trusted root, staging file and destination
as each becomes known. They cannot be backfilled safely after a restart.

Call `recover_reconstruction(connection, project_id, operation_id, worker_id,
asset_root=root)` explicitly. An expired or interrupted v2 operation can return
a lease for staging or a verified result for explicit publication. A proven
published artifact can be registered within the recovery transaction. A
completed operation is reconciled against the registry without requiring
the files. No recovery is invoked by planning, verification or analysis.
Ambiguous evidence leaves the original state and files for investigation.

### Explicit staging cleanup

Use an idle connection, a project and operation ID, and the same trusted asset
root used for reconstruction. Assess one operation without creating any paths
or changing SQLite.

```python
from aeyes.project import assess_reconstruction_cleanup

report = assess_reconstruction_cleanup(connection, project_id, operation_id, asset_root=root)
```

Inspect `report.eligible_files`, `report.evidence` and `report.blocked`.
A block identifies the path when known and explains why it was retained.
The separate `cleanup_reconstruction(connection, project_id, operation_id, asset_root=root)`
call accepts no cached report or caller-selected filename. It assesses again,
then repeats validation under a SQLite writer lock with fresh pinned handles.
Check `removed_files` for the result. No automatic invocation or schema change.

Only `payload.tmp` in the original recorded staging attempt can qualify. A
recovered worker may have a later attempt number. Both v2 file pins, provenance,
the registered export and the exact operation directory contents must still
match. The Windows implementation uses handle-based disposition on local NTFS.
Ubuntu returns a platform block with evidence because a directory-relative
unlink can remove a substituted name. Keep all directories, incomplete and v1
attempts, unexpected entries and ambiguous remnants. An empty attempt reports
`absent` and leaves the directory for investigation.

See the [cleanup checks](project-database-v1-reconstruction-execution-contract.md#explicit-staging-cleanup)
and the [interruption matrix](project-database-v1-reconstruction-recovery.md#cleanup-interruptions).
Tests cover read-only assessment, sibling operations, conflicting history,
replaced files and ancestors, links, junctions, alternate streams, competing
connections, and process termination immediately before and after disposition.

## Remaining work

Carry forward all completed qualifications. The functional native Pass 1 Block Builder is impractical
for everyday work. Defer integrating Pass 1 frame selection and editorial
ranges into the practical DSA Block Builder interface. DSA remains primary.
Separate cutover approval and equivalent Linux handle-based cleanup remain
outside this milestone.

## Explicitly not done

- No existing DSA, Pass 1, Block Builder, or Pass 2 workflow was migrated.
- No existing JSON manifests or user movie files were modified.
- No automatic reconstruction, cleanup, publication, registration, or recovery is enabled.
- No PR has been created for this foundation branch and nothing from it has been merged to `main`.
