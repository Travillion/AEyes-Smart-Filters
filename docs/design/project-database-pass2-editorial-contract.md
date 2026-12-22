# Exact database Pass 2 editorial boundaries

The opt-in database module consumes a finalized Block Builder revision and a
verified sequential decode on one source video stream. Each maximal supplied
CUT run produces one exact half-open interval `[start_pts, end_pts)` in the
stream's rational time base. A revision containing only KEEP produces zero
intervals. Requested scene start and end are retained as exact rational seconds.

| Situation | Selected fallback reference | Executable boundary |
|---|---|---|
| Start with preceding KEEP | Preceding KEEP frame ID and PTS | Immediately following decoded occurrence |
| End with following KEEP | Following KEEP frame ID and PTS | Exact following KEEP PTS, exclusive |
| Start without preceding KEEP | First supplied CUT frame ID and PTS | Exact first CUT PTS, inclusive |
| End without following KEEP | Last supplied CUT frame ID and PTS | Immediately following decoded occurrence or verified stream end, exclusive |

For an entirely CUT range, the two missing-reference rules enclose the
supplied CUT span. A successor beyond the last supplied CUT supplies its
exclusive endpoint without removing the successor. Source media may have
unsampled decoded frames between the supplied frames. Sequential decode order
establishes the successor. The editorial module preserves a requested scene
edge as provenance even when it falls between actual frames.

An independently resolved shot or vision candidate must name an actual
decoded frame within its KEEP/CUT limits. The start lies in
`(preceding KEEP, first CUT]` and the end lies in
`(last CUT, following KEEP]`. The caller supplies the original resolution
evidence. The module validates the frame and bracket and preserves the evidence
text with the selected method. Candidate discovery remains with Pass 2.

## Decode evidence and ambiguity

The implemented observer uses PyAV software decode over the verified source
stream, in presentation order, through EOF. It checks source fingerprints,
file stability, stream selection, time base, and decode errors. Stream end
requires agreement between the source stream's start plus duration and the
final decoded frame's PTS plus positive reported duration. A missing or
conflicting end proof blocks a cut that requires EOS. The observer keeps the
sequence of exact PTS, decoder version, and timing evidence in the database.

Multiple decoded occurrences at one PTS are ambiguous even if their pixels
happen to match. The ambiguity index fences new canonical frame/acquisition,
membership, submission, and coverage links at known ambiguous coordinates.
The optional evidence API retains original acquisition, submission and model
bytes with distinct evidence IDs. A caller may supply the ordinal in that
specific decode or retain unknown attribution. The ordinal belongs to that
observation and makes no cross-decoder identity claim. Associated source
archives and media stay in their original locations. The API retains evidence
supplied by the caller and does not import historical manifests automatically.

A new executable interval requires unambiguous supplied frame identities and
unambiguous PTS across its span and endpoint. A later duplicate observation
may block export of an earlier result while its original database row stays
readable as evidence. The verifier reports such a result as ineligible.

## Persistence and export

Use `install_pass2_editorial_schema` explicitly on a supported initialized
project connection. Opening or creating a normal v1 project does not install
the opt-in tables. Observation, ambiguity retention and result recording use
append-only records. `record_pass2_editorial_result` pins the finalized
Handoff and Block Builder hashes, selected references, decode evidence,
original requested range, any supplied resolution evidence and executable
boundaries. The sealed result records the selected PTS and frame reference
separately from the executable PTS and decode-local ordinal or EOS kind.

`export_pass2_editorial_result` revalidates these pins and returns exact JSON
with integer endpoints and a rational time base. Interpret frame membership
as `start_pts <= frame_pts < end_pts` on the given stream. Historical Pass 2
results, manifests, reconstruction recipes, and v1 JSON remain in their
original format. The new exact JSON is a separate explicit API.

The legacy preview renders complementary KEEP segments through FFmpeg
`trim`/`atrim`, resets their timestamps, concatenates, and re-encodes. It
provides an approximate visual check for editorial review. Kodi EDL translates
the intended intervals to the consumer format with millisecond half-up rounding
before merging. Rounding can move a boundary across a frame, collapse a cut, or
erase the gap between cuts. Kodi playback has additional player timing limits.
Preserve the exact PTS and rational time base in the database and exact JSON.
D-017 sets the consumer contract. Frame-perfect comparison and player-specific
timing compensation are outside it. The legacy consumer paths continue to publish their own outputs during qualification.

## Qualified workflow

Start a new software Pass 2 run with `--project-database` and
`--editorial-revision-id`. Supply `--source-manifest` when the DSA run
directory differs from its run ID. The qualification route opens SQLite
read-only and verifies the saved Block Builder, archive and reference images
against their pinned records. It builds the tasks from the review decisions
sealed with the selected revision, including when the live review has
advanced. It verifies the full source fingerprint before
using the existing bounded scdet and iterative vision paths. The legacy
workflow still publishes its normal files and owns its completed-block
checkpoints.

Opted-in manifests and block files carry the exact source revision, stream,
decode observation, Handoff, Block Builder, DSA run and scoped review event
pins. Their boundary records include the original task and detection evidence,
vision candidate PTS and classifications, prompt and model settings, response
payloads or request errors, and ordered hashes of the JPEGs submitted to
Ollama. Image bytes stay with their original assets. A resumed run checks the
same input, configuration and completed evidence. An all-KEEP revision records
zero tasks and zero cuts.

Run `aeyes-project-pass2 --project-database PROJECT compare RUN_DIRECTORY`
to compare the completed run under a read-only SQLite snapshot. The
comparison uses the existing, qualified sequential decode. It projects each
scdet or vision choice by exact source tick, checks the original task
references and the resolved vision adjacency, and applies the approved
fallback contract. The report shows each legacy boundary against the exact
movie-relative rational boundary:

- `matched` records equal times.
- `decimal_representation` records equal source intent expressed using the
  legacy decimal precision.
- `exact_contract_adjustment` records a legacy fallback or a legacy candidate
  whose role lacks a KEEP reference or would exclude the last CUT at the end
  boundary. The report identifies the old and new methods and times.

Unexplained differences, a changed artifact, ambiguous candidate attribution,
or missing EOS evidence block the comparison. The command returns a
content-addressed comparison ID. After review, run `persist RUN_DIRECTORY
--comparison-id ID` on the same command to opt into database persistence. The
writer repeats the comparison in one SQLite write transaction and commits
only the reviewed content. It appends an immutable version 2 result in the
existing opt-in table. The version 1 direct exact API and historical
reconstruction format retain their existing behavior.

The `export ID` and `edl ID` subcommands write deterministic exact JSON and
Kodi EDL text to stdout using the database alone. The EDL adapter subtracts
the pinned movie timeline origin in rational arithmetic and rounds to the
nearest millisecond, half up. Cuts that collapse to a zero-length Kodi span
are omitted from that derived output. The existing Kodi formatter merges
rounded adjacent or overlapping cuts. The database retains the original
intervals.

The `preview ID --source MOVIE --output NEW.mp4` subcommand verifies the
pinned source fingerprint and uses the existing approximate preview renderer.
It reads relative cut geometry from the database and translates trim
coordinates to the source timeline. It publishes to a new path. The
renderer requires a usable KEEP span around the requested cuts. This
qualification adapter supports the primary video stream used by legacy
Pass 2. Rendering a preview needs the verified movie, while reopening the
editorial result and rebuilding EDL text work without media, model, archive,
or Block Builder files.

See the [physical Windows procedure](project-database-pass2-windows-run.md)
for the new qualification checks.
