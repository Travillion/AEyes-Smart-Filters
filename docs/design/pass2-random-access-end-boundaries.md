# Pass 2 seek-friendly end boundaries

**Proposed — approval needed** before introducing any preference that changes
a selected editorial boundary. The current production boundary policy applies.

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
   Bring the evidence and the exact proposed rule to the user before changing
   production selection.
