# Kodi playback optimization backlog

**Proposed — approval needed** before introducing any preference that changes
a selected editorial boundary. The current production boundary policy applies.

## Kodi behavior confirmed by source review

- **Cut and commercial skip.** In Kodi 21.2, action 0 affects the displayed
  timeline and drops packets inside cuts. During forward playback, Kodi can
  also enqueue an accurate seek to the cut end when both streams are
  initialized and synchronized and the clock is within the first second.
  Action 3 has separate commercial-skip settings and permits seeking back
  into a break. The normal-playback commercial path checks that the clock is
  more than a second from the end. This matters when comparing very short
  edits. [Kodi 21.2 VideoPlayer](https://github.com/xbmc/xbmc/blob/21.2-Omega/xbmc/cores/VideoPlayer/VideoPlayer.cpp#L2370) ·
  [Kodi 21.2 EDL clock conversion](https://github.com/xbmc/xbmc/blob/21.2-Omega/xbmc/cores/VideoPlayer/Edl.cpp#L749)
- **Shared endpoints.** Kodi 21.2 includes both endpoints in `InEdit`. In
  `AddEdit` the start or end of a subsequent interval can therefore collide
  with an earlier edit at a shared millisecond. Current upstream tests the
  candidate end at end minus 1 ms and uses half-open membership. Check the
  actual installed build before opting in to touching edits. AEyes joins
  same-action neighbors and guards cross-action joins at export.
  [Kodi 21.2 EDL](https://github.com/xbmc/xbmc/blob/21.2-Omega/xbmc/cores/VideoPlayer/Edl.cpp#L627) ·
  [Upstream EDL](https://github.com/xbmc/xbmc/blob/master/xbmc/cores/VideoPlayer/Edl.cpp#L159) ·
  [Movie EDL compatibility](movie-edl.md#timing-and-compatibility)
- **Short cuts and mutes.** Cut packet dropping and the clock-driven seek
  are separate paths. A one-frame cut can behave differently depending on
  packet timestamps, demux timing and whether the seek check observes the
  edit. A positive interval that collapses to one millisecond endpoint on
  quantization is rejected by Movie EDL composition. Compare single-frame,
  very short multi-frame, zero-origin and nearby edits physically.
  [Kodi 21.2 packet and seek paths](https://github.com/xbmc/xbmc/blob/21.2-Omega/xbmc/cores/VideoPlayer/VideoPlayer.cpp#L2370)
- **Passthrough.** Kodi 21.2 marks audio packets for dropping in cuts and
  mutes. Its audio worker drains and flushes when entering that drop state,
  before it submits subsequent packets to the codec. Separate code governs
  codec passthrough eligibility. Source review establishes these paths.
  Audible gaps, receiver lock recovery, exposed speech and A/V sync require
  playback checks using PCM and passthrough on the actual device and AVR.
  [Kodi 21.2 audio packet handling](https://github.com/xbmc/xbmc/blob/21.2-Omega/xbmc/cores/VideoPlayer/VideoPlayer.cpp#L1680) ·
  [Kodi 21.2 audio worker](https://github.com/xbmc/xbmc/blob/21.2-Omega/xbmc/cores/VideoPlayer/VideoPlayerAudio.cpp#L397)

## Evidence available today

- The [occurrence index](project-database-occurrence-indexing.md) identifies
  unambiguous decoded frames in presentation order, with exact stream PTS and
  time base. The software observer in `pass2_evidence.py` seals timing and EOF
  evidence. It does not retain codec random-access classification.
- The hardware census in `d3d11va_occurrences.py` requests stream index, time
  base and packet PTS. Packet counts help qualify decoded occurrence identity.
  The persisted census has no packet key flags or bitstream entry-point proof.
  The existing full demux may traverse the entire compressed source.
- The bounded software shot detector records shot candidates and their timing.
  It detects scene changes from image content. The [editorial contract](project-database-pass2-editorial-contract.md)
  separately defines which decoded frames may serve as end boundaries.

An I-picture describes intra coding of a picture. An FFmpeg packet key flag,
decoded-frame key flag or container index entry is a seek hint with demuxer and
codec-specific semantics. Actual random access also depends on the bitstream,
decoder state, parameter sets, leading pictures, and the container's seek
behavior. In HEVC, classify IDR, CRA and BLA separately. A CRA in an open GOP
can have leading RASL pictures that must be suppressed when starting at the
CRA. Assess the first valid output in presentation order after decoder reset,
including leading-picture handling. Treat unknown or ambiguous mapping from
packet/access unit to qualified PTS as insufficient evidence.

## Bounded follow-up

Start with generated HEVC closed-GOP and open-GOP fixtures. Compare decoded
picture type and key flags, container or packet hints, HEVC access-unit type,
and actual decode output after a fresh seek. Retain the stream, exact PTS,
tool versions and seek results. Review candidate neighborhoods from an
existing bounded Pass 2 operation, using a seek to a preceding indexed entry
point with a strict work limit. Reuse metadata already available during demux
or candidate extraction where it can be tied to the sealed occurrence index.
An unavailable or unreliable seek should end the attempt. Establishing
candidates for this study requires no new whole-movie pass. Record bytes read,
candidate coverage and time added per boundary before proposing any feature.

A verified entry point at an eligible end could reduce decoder preroll or
visible recovery delay, especially on open-GOP streams. Kodi may seek to an
earlier entry point, decode through the cut, or follow a device-specific audio
and video path, so the improvement is uncertain. Final EDL rounding may also
change where the player lands. Keep D-017 exact editorial timing and ordinary
Kodi translation.

If results justify a proposal, consider an opt-in preference, disabled by
default, among end candidates that already pass the existing editorial
method's checks. Preserve shot detection, vision refinement, and fallback
order. The qualified end must stay within the authorized search and KEEP/CUT
limits, preserve explicit KEEP frames, and exclude all objectionable content.
Reject candidates with uncertain coverage and keep the original selection when
no eligible candidate is proven. Preserve the original method, result and
evidence alongside any proposed exact PTS, time base, access-point evidence
and rationale. Keep saved results immutable. Unrestricted keyframe snapping
and export-time offsets are outside the proposal.

## Focused physical Kodi comparison

1. Use a disposable source and sidecars with the same start and with two
   independently reviewed eligible ends. The baseline uses the current Pass 2
   result. The comparison uses a verified entry point from the same bracket,
   selected manually for this test. Include a closed-GOP control and an
   open-GOP HEVC example. Record both exact ends and exported millisecond values.
2. On the production Kodi build and device, record settings, hardware decode
   mode, seek behavior and container. Play across each cut several times with
   the same settings and comparable cache conditions. Compare the first
   displayed retained frame, visible stall or corruption, audio resumption and
   sync. Use Kodi logs and screen recording where available.
3. Treat any exposed cut content or missing required KEEP frame as a failure.
   Report differences across repeated runs, including inconclusive results.
4. On the same fixture, compare action 0 and action 3 with commercial skipping
   enabled and disabled, separately from the random-access comparison. Include
   short cuts and touching cut/mute pairs. Compare PCM and passthrough using
   known audio markers on either side. Record player build, audio codec,
   receiver, skipped frames, exposed audio, resync time and A/V drift.
   Bring the evidence and the exact proposed rule to the user before changing
   production selection.
