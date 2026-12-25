# Movie EDL v1

## Production workflow

Open **Movie EDL** in the local project dashboard. Check the source revision and
open the desired saved revision or start a new draft. A new draft preselects
each sole qualified result. For alternatives, choose one result or exclude
the scene. Time-range revisions from **Revise scene** stay grouped with their
original scene. The selector shows the range and flags review changes. Saved revisions retain their exact choices. A new result remains
excluded until selected. Use **Import EDL** once per file or **Import existing
sidecar**. Confirm the source association yourself. The digest identifies the
file contents, not the movie. Uncheck an old contribution to replace it.

Preview and inspect origins, then save. Select the saved revision to regenerate.
Changes to a draft are local to the page until saved. Import evidence is saved
immediately. Reopening a project does not require the original files. Only
**Export saved revision** publishes an EDL. Confirm replacement after checking
the target and whether its current bytes are included. Keep a separate copy
when retaining a sidecar at its original path matters. An explicitly replaced
sidecar changes on disk. Its imported bytes stay in SQLite. Standalone imported
files are protected from export. Scene-only EDL defaults to the scene name in
assets. MP4 remains scene scoped. No output certifies movie coverage.

## Timing and compatibility

Reviewed Kodi [Omega Edl.cpp](https://github.com/xbmc/xbmc/blob/Omega/xbmc/cores/VideoPlayer/Edl.cpp)
(ReadEdl, AddEdit and InEdit) and [current Edl.cpp](https://github.com/xbmc/xbmc/blob/master/xbmc/cores/VideoPlayer/Edl.cpp).
Accept UTF-8 .edl up to 8 MiB, optional BOM, blank lines, ## comments and three
whitespace-separated fields. Use decimal seconds or HH:MM:SS with optional
one to three fractional digits. Kodi truncates longer clock fractions, so
use decimal seconds for higher precision. Frame numbers require a frame rate
and are rejected. Split scene markers (2, including two-field form) and
commercial breaks (3) into separate files before importing. Their navigation
and player-configured skipping semantics differ from cuts (0) and mutes (1).
No partial imports. A known registered duration is required.

Subtract the qualified origin from source PTS times the stream time base.
Sweep half-open rational intervals. Union each action, giving cuts priority.
Quantize endpoints half-up once. Monotonic rounding cannot reverse endpoint
order. Merge same-action neighbors sharing a millisecond boundary, preserve
every positive representable gap and block collapsed edits. Output uses
HH:MM:SS.mmm, ASCII, LF. Omega includes the end in membership tests. A mute
that meets a cut can therefore cause a skipped edit. Current upstream tests
through end minus one millisecond. Export of such a join requires explicit
selection of half-open player behavior. For Kodi 21 revise the input to
separate the edits or exclude the conflicting contribution. AEyes does not
trim, pad, or promise frame-accurate playback.

## Persistence and recovery

Optional append-only tables are installed on import or save. movie_import
stores source, original path, timestamp, SHA-256, bytes and exact line records.
Identical content on the same source retains the first provenance and records
every additional input path in movie_import_location. movie_revision
stores the source, ordered selection metadata and recipe version. movie_result_pin
restricts deletion of underlying results. Dashboard Trash blocks their ancestors.
Exclusion creates no deletion rights over older pins. No historical cleanup.

The explicit v1 builder revalidates qualified Pass 2 evidence via the existing
SQLite interval adapter and reparses imported bytes before checking the saved
recipe and output hash. No recipe-supplied code runs. Like other editable
dashboard destinations, these products are outside managed reconstruction jobs.
movie_product records the revision, output digest, time and destination with
asset-relative relocation. Missing products can be regenerated explicitly.
Publication and SQLite commit are separate. After an interruption check the
destination before retrying. A file may have been published without a receipt.
No automatic recovery, deletion or overwrite.

## Focused Windows acceptance

1. Back up an existing project and its sidecar. Use two completed DSA scenes,
   a separate language-mute file and a known movie revision. Record two expected
   cut times and a mute outside those cuts.
2. Open Movie EDL. Check the suggested selections and explicitly resolve any
   alternatives. Import the language file twice and verify a single selected
   contribution. Preview times, totals and origins. Check a cut across a mute
   if available. Read the compatibility warning before targeting a player.
3. Save, close, move the test language file aside and reopen. Verify identical
   entries and a blocked Trash action on a selected result. Export to a fresh
   test destination. Record its Get-FileHash SHA256 value.
4. Try the existing movie sidecar and cancel replacement. Verify unchanged
   bytes. Import it if needed, inspect and save a new revision. Only replace a
   backed-up test sidecar deliberately. Check Artifacts and its revision.
5. Finish a newer result for one scene. Reopen the old revision and regenerate
   to a new destination. Compare the hash from step 3. Switch one selection
   and save again. Confirm the language mutes remain and the old revision
   still opens. Check scene-only EDL and individual preview controls.
6. Optionally play the test copy in Kodi with EDL enabled. Check one mute,
   one cut and a neighboring retained section. Record Kodi build, skipped
   entries or log warnings separately from text and timing correctness.
