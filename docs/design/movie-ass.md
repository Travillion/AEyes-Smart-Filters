# Movie ASS v1

## Compose and export

Open **Movie ASS** from the project dashboard and choose the registered movie
revision. A new draft starts with all Pass 2 results excluded. Choose one
completed result per scene or editorial group, then uncheck any intervals you
want to exclude. Older results remain selectable. Results from another encode,
stream, or movie origin cannot contribute to the same composition.

Optionally choose **Import SRT…**, select its encoding, and confirm that it is
for this movie and original timeline. After import, the project holds the SRT
bytes, filename and path, SHA-256, encoding, and exact cues. Use the track
selector or **Include SRT dialogue** to replace or exclude it in a new revision.
One track supplies all its cues. You can save dialogue alone or blackouts alone.
UTF-8 is the default, with or without a BOM. BOM-marked UTF-16 and explicitly
selected Windows-1252 are supported. Multiline and overlapping cues, Unicode,
and balanced `<i>` and `<b>` tags are supported. Convert other encodings
explicitly before import. Invalid cues and unsupported markup stop the import
with a cue-level diagnostic. Out-of-range cue times indicate a timeline
mismatch. Check the track against the movie before associating it.

Review the **exact** and **exported** interval counts and durations and expand
the origins. The latest saved Movie EDL on this source, when available, is
compared at its exported millisecond boundaries. The comparison reports
cut and mute intersections and identical cut spans. An EDL cut skips playback,
including original audio, even if the ASS also blacked out that interval.
Overlap with a mute may be intentional. Both compositions retain their
independent revisions, selections, and original movie timeline.

Save a revision, then export from its saved preview. The default is
`Alien.en.forced.ass` beside `Alien.mkv`. You can type or browse to a different
absolute `.ass` path. Export requires an unused destination, so keep or move an
existing sidecar before reusing its filename. Each published file is listed in Artifacts
with its saved revision. Reopen an older revision to regenerate it or
change selections and save a new revision. Only the ASS sidecar is written.

In Kodi, keep the matching-stem ASS beside the movie in a location Kodi can
read, or use **Browse for subtitle** during playback. Restart playback to
refresh automatic discovery. Turn subtitles on, select the generated track,
and leave ASS style and position overrides disabled. Kodi may choose a
different available track automatically. Blackouts apply only while the
generated track is active. Set subtitle delay to zero for qualification.

## Geometry and timing

Kodi Omega passes the video storage size, render frame size, display pixel
ratio, and video margins to libass. With native ASS position overrides off,
the subtitle content area follows the displayed video rectangle. The script
uses the registered raster dimensions for PlayRes and LayoutRes. A centered
opaque black vector overscans the canvas and a rectangular clip limits it to
the content area. The overscan covers raster rounding and aspect correction.
The drawing has explicit positioning, zero border and shadow, and opaque
black fill. It has no dependency on text glyphs. Dialogue uses layer 1 above
blackouts on layer 0. The initial style is bottom-centered white Arial with a
black outline, font fallback through libass, and margins and font size scaled
to the registered dimensions.

The serializer unions overlapping or exactly adjacent half-open rational
intervals. It floors blackout starts and ceils ends on a centisecond grid,
then merges new overlaps and joins. Movie start maps to zero. Exact inputs
must end within the registered duration. A terminal blackout may serialize
through the next centisecond when duration falls between ticks. This retains
coverage through the last playable instant. Dialogue endpoints use nearest
centisecond, with ties rounded up. A collapsed cue occupies one centisecond
touching its exact span. Literal ASS-sensitive text uses libass brace escaping
and a zero-width word joiner to keep backslash sequences literal.

FFmpeg/libass pixel tests cover 16:9, ultrawide, 4:3, portrait, anamorphic,
and 4K rasters. They check every pixel of the active mask, dialogue above it,
and unmasked video immediately before and after. D-017 applies. Physical
Kodi playback, timing, HDR output, and audio passthrough require separate
qualification.

[Kodi Omega ASS setup](https://github.com/xbmc/xbmc/blob/f8815ee40f49a700c047982d752be4b2a61420e2/xbmc/cores/VideoPlayer/DVDSubtitles/DVDSubtitlesLibass.cpp) ·
[Kodi overlay geometry](https://github.com/xbmc/xbmc/blob/f8815ee40f49a700c047982d752be4b2a61420e2/xbmc/cores/VideoPlayer/VideoRenderers/OverlayRenderer.cpp) ·
[Kodi discovery](https://github.com/xbmc/xbmc/blob/f8815ee40f49a700c047982d752be4b2a61420e2/xbmc/Util.cpp#L2055) ·
[libass coordinate and layer handling](https://github.com/libass/libass/blob/09cf8a213e6e758f65948e6376bde7a1019a0451/libass/ass_render.c) ·
[libass text escapes](https://github.com/libass/libass/blob/09cf8a213e6e758f65948e6376bde7a1019a0451/libass/ass_parse.c#L1106)

## Saved evidence and replay

Optional append-only SQLite tables are created only on a successful import or
save. Revisions pin the source, stream, exact movie origin and duration,
registered raster, selected result and interval ordinals, exact intervals,
SRT import and cue indices, dialogue settings, and serializer/timing
versions. The saved digest covers the recipe and the generated bytes. Trash
protects pinned results and their ancestors. The trusted v1 builder revalidates
the sealed Pass 2 evidence and reparses stored SRT bytes. Later observations
are checked when selecting work for a new revision. A saved revision replays
against its own observation and evidence. Reconstruction works from the
database alone. It requires no video, original SRT, JPEG, preview, model,
or earlier export.

Publication uses a verified staged file and atomic creation at an unused
path. The SQLite receipt follows publication. If interrupted between them,
check the destination before choosing a fresh path.

## Physical Kodi acceptance

**Pending user confirmation.** Run the following on the Windows workstation and
NVIDIA Shield using disposable exports and the normal playback path. Record
Kodi version, renderer, audio output mode, and display mode for each.

1. Play a 16:9 title with one short blackout, one long blackout, and a dialogue
   cue that crosses a blackout. Verify automatic subtitle discovery, manual
   selection, and the effect of toggling subtitle visibility. Confirm that
   playback shows the full picture outside the intervals and that the active
   picture goes black through all edges and corners during each interval.
   Check that the dialogue is readable. Test a file with an alternate path
   through Kodi's subtitle browser.
2. Repeat with an ultrawide title and a 4K HDR title. Check for exposed strips
   near letterbox boundaries and monitor whether the receiver remains in its
   original passthrough codec and HDR mode. Listen for uninterrupted audio
   and check for dropouts at the blackout boundaries.
3. Seek forward and backward into, out of, and across both interval lengths.
   Stop during the long blackout and resume later. Check that the mask and
   dialogue are correct after playback settles. Record any transient visible
   video, missing mask, drift, or layer-order problem.
4. Play with a companion EDL containing a cut and a mute that overlap the
   blackout track. Check that the cut skips its audio and video, the mute
   silences only its programmed span, and the ASS works on the remaining
   original timeline. Record results with EDL enabled and with ASS selected.
