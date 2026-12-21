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
timing compensation are outside it. Both legacy consumer paths still use their
existing inputs.
