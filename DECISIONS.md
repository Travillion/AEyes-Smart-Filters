# AEyes Smart Filters — architectural decision register

This file records settled project choices so future Codex sessions do not reopen
them unnecessarily. It complements, but does not replace, the detailed design
contracts under `docs/design/`.

**Status key:** Accepted = implement consistently; Proposed = do not treat as approved;
Superseded = historical only. Entries below summarize prior user-approved direction
and the established repository contracts; they are not new authorizations to migrate
or destructively modify existing data.

## Accepted decisions

### D-001 — Local-first processing and media safety
**Status:** Accepted

Analyze personal movie files locally. Do not upload movies or frames to cloud models,
introduce telemetry, or modify original media as a side effect of analysis.
Generated previews and cuts are separate outputs.

### D-002 — One canonical per-movie project
**Status:** Accepted

Use a single `.aeyes` SQLite database per movie as the canonical structured record.
Store large frames, previews, and other generated payloads outside SQLite in a
managed sibling assets directory. Avoid a sprawling collection of independent JSON
manifests as the long-term source of truth. Do not retire existing manifests until
migration is separately validated.

### D-003 — Source revision identity and relocation
**Status:** Accepted

A source revision is not its filesystem path. A verified relocation preserves
revision identity and path history; a changed encode creates a new revision while
preserving prior results and provenance. Never silently remap frame identities
across changed encodes.

### D-004 — Durable provenance, recoverable artifacts
**Status:** Accepted

Keep enough immutable metadata to reconstruct missing generated outputs.
Missing or deleted caches do not invalidate model findings, human review decisions,
or editorial work. Distinguish canonical data from optional rebuildable artifacts.

### D-005 — Two analysis paths, one downstream editorial workflow
**Status:** Accepted

Directed Scene Analysis (DSA) is the preferred targeted path and records
flagged *and* clear frame outcomes for its requested content. Pass 1 remains the
full-movie path with positive taxonomy findings; absence of positive categories
is not equivalent to an unassessed frame. Both feed a shared human review,
Handoff, Block Builder, and Pass 2 process.

### D-006 — Human review is canonical and category-aware
**Status:** Accepted

One reviewer is sufficient. Review decisions are durable independently of
model runs, and category-specific decisions must not inadvertently erase
evidence shared with another category. A shared frame can be referenced by
multiple groups without duplicating its underlying image.

### D-007 — Frame identity and time precision
**Status:** Accepted

Use the established canonical frame identity and exact video stream PTS/time-base
semantics. Do not replace them with rounded floating-point seconds. Prefer
regenerating image bytes from durable frame records when a cache is missing.

### D-008 — Non-overlapping Pass 1 windows and explicit selection
**Status:** Accepted

Pass 1 v3 uses non-overlapping windows and explicitly selected timestamps,
without context-only frames. Selection rate is configurable. Follow-up frames
are assessed as ordinary images rather than unclassified context.

### D-009 — Assessment taxonomy must not infer hidden anatomy
**Status:** Accepted

Underwear alone is not nudity. Do not infer concealed genitalia because the
lower body is off-frame, covered, or obscured. Exposed skin, clothing state,
or undressing alone is not qualifying anatomy. Avoid broad contextual
carryover between frames. Changes to model prompts or taxonomy that alter
behavior require review.

### D-010 — Block Builder decisions constrain Pass 2
**Status:** Accepted. The clarification on 2026-12-21 supersedes the earlier
instruction to use the Block Builder KEEP frame on both fallback sides.

Block Builder converts reviewed frames into editable keep/cut sequences with
per-block gap handling. Pass 2 can use eligible shot boundaries and bounded
vision refinement. Vision has no automatic retry in this stage.

Finalized Block Builder decisions govern new executable half-open intervals.
For a start fallback, record the preceding KEEP as the reference and begin at
the immediately following actual decoded frame. For an end fallback, record
the following KEEP as the reference and use its exact PTS as the exclusive
end. With no preceding KEEP, begin at the first supplied CUT. With no following
KEEP, end at the decoded successor of the last supplied CUT or a verified
stream-end boundary. With neither KEEP, cover the supplied CUT span. Preserve
the requested scene range and historical results as evidence. Adjacency comes
from sequential decoding and may differ from adjacency among sampled frames.

### D-011 — Read-only verification and reconstruction planning
**Status:** Accepted

Project verification and reconstruction planning must not mutate the database,
repair outputs, or delete files. Planning may return ready, blocked, unsupported,
or already-available states; ready is not permission to execute automatically.

### D-012 — Trusted, explicit reconstruction execution
**Status:** Accepted contract. Implemented for explicit Pass 2 interval JSON, with opt-in v2 recovery and separate staging cleanup.

Recipe JSON is data-only. Only code-registered handlers may run. Revalidate
database semantic pins and artifact dependencies before execution. Use
lease-protected versioned checkpoints, private exclusive staging, verified
content digests, atomic no-overwrite publication, append-only registration,
and explicit recovery. Fail closed on unsafe filesystem behavior. The first
vertical slice is a deterministic Pass 2 cut-interval JSON export, not a
movie modification or model rerun.

**Source:** `docs/design/project-database-v1-reconstruction-execution-contract.md`.

### D-013 — Preserve working workflows during database development
**Status:** Accepted

Build the project database opt-in alongside existing DSA/Pass 1/Block Builder/
Pass 2 workflows. Do not silently switch existing commands, rewrite historical
manifests, or migrate old projects. Propose migration only after the foundation
is validated and reviewed.

### D-014 — Autonomous routine development, protected consequential choices
**Status:** Accepted by user request, 2026-12-19

Codex may inspect, implement, test, debug, commit, and push routine work on
the active feature branch without seeking approval at every step. It must ask
before destructive user-data changes, altering accepted architecture or
classification behavior, enabling automatic migration/reconstruction, merging
to main, releases, paid/cloud media processing, or other irreversible actions.
A passing CI run is required before reporting a completed validated milestone.

### D-015 — Retain ambiguous decoded occurrences as evidence
**Status:** Accepted on 2026-12-21.

The canonical frame key stays the same for unambiguous frames. Distinct
decoded occurrences that share a PTS require separate retained acquisition,
submission, and model evidence. Block their canonical projection while
attribution is ambiguous. A decode-local occurrence ordinal can document an
observation. A cross-decoder occurrence key requires qualification before it
can become canonical.


## Pending work, not yet decisions

- Role mappings and required evidence for legacy workflow adapters beyond
  the implemented optional Pass 2 JSON export.
- Integration/migration strategy for existing DSA and Pass 1 workflows.
- Real-machine validation on the user's Windows environment.

### D-016 — DSA review scope and withdrawal at the comparison boundary
**Status:** Qualified interpretation of D-006 and D-013, 2026-12-21.
**Status:** Accepted for the explicitly enabled qualification writer (D-018).

The opt-in parity slice uses archive-local review scopes over exact source
frames and target revisions. Explicit FLAG and CLEAR are active decisions.
Corrections and withdrawals name the predecessor in the existing append-only
chain. A withdrawal exposes the verdict from the caller-selected run. The
original archive snapshot can establish a current explicit label. Overwritten
edits and the origin of an absent entry remain unknown.

Both sides of an overlapping-scene disagreement remain available in their
original scope. A combined Handoff disposition, carrying reviews across
revised archives, and any movie-wide override require editorial approval.
The comparison reports each scene independently. See the [DSA parity contract](docs/design/project-database-dsa-parity.md).

### D-017 — Exact editorial records and approximate playback
**Status:** Accepted by the user.

The database preserves exact source frame identities, editorial decisions and
intended half-open cut intervals. A transcoded preview provides a visual
approximation for convenient editorial review. Kodi EDL export faithfully
translates intended intervals at Kodi's supported timing resolution. Kodi's
quantization and the player's playback behavior limit the rendered result.
Frame-perfect equivalence across the source, preview and Kodi is outside the
requirement. Avoid player-specific timing compensation and extra rendering
complexity.

### D-018 — First opt-in DSA database writer
**Status:** Accepted by the user for qualification.

Write alongside newly opted-in DSA runs. Existing DSA files remain authoritative.
Keep the exact archive, response and review evidence and commit qualified
projection changes transactionally. Reject ambiguous frame attribution. Preserve
separate review histories for overlapping scenes and start a new scope for
revised or resampled archives. Carrying review forward and resolving combined
editorial disputes still require separate approval. Historical migration and
database-native Block Builder and Pass 2 production remain outside this milestone.

### D-019 — Physical Windows DSA writer qualification

**Status:** Accepted by the user.

The user completed the [physical DSA procedure](docs/design/project-database-dsa-windows-run.md)
with local Ollama and the human review interface. Repeated parity comparisons
exited 0 and human review persisted. The physical runs all completed successfully.
Unsuccessful and interrupted paths retain their automated failure and recovery
coverage. No additional deliberate physical failure testing is required for
this acceptance.

### D-020 — Opt-in editorial persistence for independent DSA scenes

**Status:** Accepted scope for implementation and physical qualification.

A selected qualified DSA run and its effective archive-local review determine
a Handoff. Each finalized Block Builder revision retains its exact source,
run and review event pins, including withdrawals, and stays readable after
later edits or runs. Legacy revisions remain authoritative during qualification.
An overlapping scene retains its own review and editorial choices. This scope
excludes automatic reconciliation, movie-wide override, historical migration,
and changes to the Pass 2 production path. See the
[editorial contract](docs/design/project-database-dsa-editorial.md).

Physical Windows qualification passed for the generated software-decoded
scene. The read-only comparison matched, the user reported `matched` for
the two mirrored saves, and the database-only copy reopened revision 002
after the later review edit and save. D3D11VA source qualification is separate.

### D-021 — Production hardware and Pass 1 v3 qualification

**Status:** Accepted opt-in scope. Physical Windows qualification passed on
4K HDR10 HEVC MKV with irregular PTS and zero origin. Two independent scenes
matched using the same occurrence census. The separate nonzero-origin H.264
fixture passed on physical Windows. The Pass 1 v3 physical Windows procedure
with local Ollama also passed. On `8e7f0e6`, clearing a saved review decision
returned `matched` with one fewer active reviewed observation.

Keep exact acquisition and decoder provenance. Hardware census and packet
multiplicity evidence can be reused for the same fully verified source stream
and FFmpeg build. Reject ambiguous identities and preserve legacy authority.
Pass 1 v3 preserves its explicit plan, positive-only findings, original
attempts and independent observation review. Use the shared project frame,
model and review records. Keep missing coverage visible. The database write
remains explicit. D-015, D-017 and the editorial scope rules still apply.
See the [hardware procedure](docs/design/project-database-hardware-windows-run.md)
and [Pass 1 contract](docs/design/project-database-pass1-v3-parity.md).

### D-022 — Open one project for navigation

**Status:** Read-only navigation approved. Authority transfer requires separate review.

Start with read-only project navigation and existing editing interfaces.
Retain legacy authority until the affected workflows and their checkpoints
have a verified replacement. Review the
[project-centric workflow proposal](docs/design/project-centric-workflow-proposal.md)
before transferring authority, retiring dependencies, or combining review
scopes. Explicit frame recovery may display a regenerated image with a new
digest. Original digest comparison is reported only when an original digest is
available. Keep original submission provenance and protect legacy evidence files.
Provision the sibling asset root during creation. Verification stays read-only.

### D-023 — Explicit database-native DSA qualification

The user endorsed the staged authority roadmap at handoff `83a0429`. New DSA
test projects may explicitly select database-native operation. SQLite owns
definitions, original evidence, checkpoints and completion in that path.
Legacy operation retains its existing authority. Finish the DSA vertical
slice before prioritizing native Pass 1. Historical migration, production
cutover, artifact disposal and combining independent scenes require separate
decisions.

Implementation clarification at the native DSA compatibility milestone.
Qualified D3D11VA acquisitions can use the shared software Pass 2 boundary
engine. Establish software candidate identity against the source-level
hardware occurrence census. Regenerate the original model reference JPEGs
through the pinned acquisition route and verify their digests. Preserve
D-010 successors and KEEP brackets and D-017 output semantics. Automated
qualification covers the compatibility boundary. The integrated workstation
result is tracked in the [native Windows procedure](docs/design/project-database-native-dsa-windows-run.md).

The next opt-in milestone applies the established Pass 1 v3 cadence, retry
order, taxonomy and observation-local review contract to a native scan.
SQLite owns the plan, window coverage and original response evidence.
The shared single-window adapter still requires explicit frame dispositions
and rejects opposed observations. The contract for combining scopes remains
subject to separate review.

### D-024 — Shared Pass 2 boundary order for native Pass 1

**Status:** Accepted by the user.

For each boundary on a saved single-window native Pass 1 revision, use the
same engine as native DSA. Attempt an eligible shot change first, then vision
when the task permits refinement, and finally the exact D-010 fallback.
Pin a directed vision target supplied for the run. Observation-level decisions
retain their original categories, corrections, withdrawals and scopes.
D-005 and D-017 continue to apply.

### D-025 — Routine source verification for the managed movie library

**Status:** Accepted by the user for production readiness. This qualifies the
routine full-read requirement in earlier source verification guidance.

Default native processing to the registered source with inexpensive existence
and metadata checks. Surface unexpected metadata changes and require explicit
resolution before processing. Offer full cryptographic verification at
registration and on demand. Record what was actually checked. Preserve
verified relocation, distinct revisions for changed media, exact frame identity
and source provenance under D-003 and D-007.

**Intentional source changes.** Movie offers **Accept source changes** for a
registered location whose filesystem snapshot differs. Show the observed file
changes and compare the available video stream identity, codec, dimensions,
time base, origin and duration against the registration and retained timing
pins. Missing historical properties are shown as unavailable. A detected
material difference requires a new source revision. Acceptance requires
explicit confirmation that the video and timeline remain the same and is
bound to the reviewed file snapshot. Inspection uses metadata probes and a
sampled fingerprint. It requires neither a full hash nor a whole-movie decode.

Append an acceptance event with the preceding snapshot, observations and
time of confirmation. Native verification trusts the accepted snapshot at
that registered location and keeps the original revision, fingerprints,
occurrence indexes and acquisition provenance as historical pins. Analysis,
review, editorial decisions, Pass 2 and Movie EDL continue to refer to those
pins. Exact replay and decoder checks still apply. The event represents
user-asserted compatibility. A full hash established later verifies the
accepted file version on subsequent checks and does not establish equivalence
to the original file. The optional strict policy uses that separate digest.
A later file change needs its own explicit resolution. If verified relocation rejects a
selected file, the same compatibility review can accept that candidate and
select its new location in one transaction. The old location remains in
history. This path also works when the original file is unavailable.

### D-026 — Explicit, scoped snapshot stewardship

**Status** View ownership superseded by D-029 on 2026-12-26.
Explicit regeneration, decoder choice and evidence safeguards remain in force.

Project browsing and native snapshot reads only display available images.
Each interface can explicitly regenerate or delete its own snapshots.
Regeneration defaults to the Intel D3D11VA route, with software selectable.
A display copy carries its own decoder and digest and is tied to an exact
pinned frame. The original acquisition and inference evidence retain their
own provenance. A view can remove its display copy and suppress the shared
prepared image in that view. Prepared evidence and snapshots shared with
observations outside a Pass 1 selection remain available to their owners.

### D-027 — Resume a stopped directed analysis

**Status:** Accepted by user request.

Stopping a native DSA session records its cancellation and keeps the run
interrupted and resumable. Resumption uses the sealed input plan, model pin,
and committed coverage. Explicitly resuming a historical terminal cancellation
requires its cancelled session checkpoint and reopens only that native run
and its linked request. Other terminal workflows retain their lifecycle rules.

### D-028 — Movie EDL compositions above finalized Pass 2 (2026-12-25)
**Status** Accepted scope by user request.

Keep independent scene histories. Explicitly selected qualified results and
user-associated imported bytes form a source-specific immutable revision.
Never follow latest revisions automatically. Restrict deletion of pinned
work. Preserve exact rational intent and apply D-017 once after cut-priority
normalization. Require explicit resolution for player compatibility issues.
A saved revision is authoritative for regeneration. A sidecar is a replaceable
product. The [v1 contract](docs/design/movie-edl.md) documents supported
formats, dashboard publication and physical acceptance. No authority switch
or movie-level preview is implied.

### D-029 — Shared frame snapshot lifecycle (2026-12-26)

**Status** Accepted by explicit user clarification.

Conceal and Reveal control visibility. Delete and Regenerate manage storage.
The project’s canonical frame ID binds a stream and exact source PTS across
acquisitions, scenes, findings, model runs and saved revisions. A confirmed
deletion removes managed snapshots for the selected frames across all project
interfaces. Another frame using identical JPEG bytes keeps its copy until its
last reference is released. Regeneration restores a verified display image to
all interfaces. Preserve original acquisition hashes, decoder provenance,
human decisions, movie files and external archives. Display pixels never
relax original digest requirements for analysis or Pass 2.

The selection still comes from the initiating interface. Pass 1 rejected-only
bulk cleanup excludes frames with kept or undecided findings in that scan.
Explicitly deleting a single selected frame includes all its findings. Do not
infer a new project-wide delete request from historical view-local suppression.
No automatic migration or storage cleanup.

### D-030 — Verified database backup before irreversible changes (2026-12-26)

D-031 supersedes the permanent deletion and rotation provision. D-032 makes
the external ID comparison for restoration optional. Verification and the
future schema migration provision still apply.

A project backup is a standalone copy of a committed SQLite snapshot. AEyes
verifies the schema, SQLite integrity and foreign keys, and the project ID
before publishing to an unused destination. Restoration verifies the
expected project ID and creates a separate file. Source media, external
legacy files and rebuildable display assets stay outside the copy.

Permanent deletion reserves the project writer and requires a verified
protective copy of the pre-delete state. AEyes retains five automatic copies
per database path in a reserved sibling folder. Manual backups have
independent retention. A backup or rotation failure blocks deletion. Any
future persistent schema migration must take and verify the pre-migration
copy under the same writer reservation, using the source version's schema
validator before the first schema change. The closeout introduces no
persistent schema migration.

### D-031 — Backups are optional for permanent Trash deletion (2026-12-26)

Permanent deletion proceeds after explicit confirmation and the existing
dependency checks. An automatic backup attempt and rotation are unnecessary
for Trash deletion. Users can make a verified copy with **Movie → Backup
project** before deleting work. The separate pre-migration backup requirement
in D-030 still applies.

### D-032 — A backup is sufficient for restoration (2026-12-26)

Restoration reads the project ID from the backup and verifies it against the
restored copy. The caller can supply an expected ID as a mix-up check.
A separate ID record and access to the original project are unnecessary for
recovery. Restore still verifies schema and SQLite integrity before
publishing to an unused destination.

## Recording future decisions

For each material new choice, append an entry with an ID, date, status,
context, decision, rationale, and implications. Do not rewrite a settled entry
to make a later incompatible choice appear previously approved. Mark it
Superseded and link the replacement decision.

### D-033 — Movie ASS compositions above finalized Pass 2 (2026-12-29)

**Status** Implemented within user-requested scope. Physical Kodi qualification pending.

Movie ASS and Movie EDL independently select finalized Pass 2 results on
the original timeline. Movie ASS adds interval-level inclusion, optionally
pins local SRT bytes and cue selections, and preserves exact half-open
boundaries before outward centisecond quantization. A later analysis run
does not replace already selected evidence. Saved revisions revalidate
their sealed evidence and retain their serializer and style settings.
Protect pinned results and ancestors in Trash. Export to unused destinations
with the existing staged no-clobber publication. Use an opaque clipped
vector below readable dialogue. Preserve D-017.
[Movie ASS contract and qualification](docs/design/movie-ass.md)
