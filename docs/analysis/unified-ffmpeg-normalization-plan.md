# Unified FFmpeg Frame Normalization Plan

## Objective

Use one normalization stage for SDR and HDR frames regardless of whether source
frames are selected by the PyAV software decoder or the existing D3D11VA path.
PyAV owns software frame selection and source timing. The system FFmpeg
executable owns color conversion and HDR tone mapping.

This work does not attempt to add filters to PyAV or solve GPU decoding.

## Implementation status

- The targeted HDR diagnostic passed on *A Knight's Tale* at three timestamps;
  the user reviewed and approved the normalized images.
- The targeted SDR diagnostic passed on *Deja Vu* at three timestamps; the user
  reviewed and approved the normalized images.
- Both diagnostics used independent keyframe seeks per requested timestamp.
- `src/aeyes/video/ffmpeg_normalization.py` now provides the shared SDR/HDR
  filter definitions and a bounded source-NUT -> FFmpeg -> RGB-NUT normalization
  helper. It validates frame count, RGB24 output, dimensions, and exact PTS time.
- The software range sampler and exact-timestamp sampler now use that helper in
  batches of at most 120 selected frames. The original source PTS/time base and
  requested/actual timestamps are restored into the existing `SampledFrame`
  contract.
- The validation diagnostic imports the shared filter builder.
- The D3D11VA path remains unchanged.
- Production integration is not yet locally tested. Run focused sampler tests
  and the full test suite on the Windows development machine before treating
  this phase as complete.

## Starting point

- `src/aeyes/video/normalization.py` currently builds a PyAV filter graph.
  This is not viable for the current Windows PyAV installation: its bundled
  FFmpeg does not expose `zscale`, and the current frame signature also reads
  `VideoFrame.sample_aspect_ratio`, which is unavailable in the installed API.
- `src/aeyes/video/sampler.py` already contains a D3D11VA path that writes
  normalized FFV1 frames to a temporary NUT file and reads them back with PyAV.
- The software path currently normalizes each selected frame in-process using
  the PyAV graph. It must be moved to a NUT handoff followed by the standalone
  FFmpeg executable.

## Target architecture

1. **Select/decode**
   - Software mode: PyAV software-decodes the source and selects the first
     presentation frame at or after each requested movie timestamp.
   - Hardware mode: retain the existing D3D11VA decode/selection behavior.
2. **Write selected frames to NUT**
   - Transport decoded source frames without RGB conversion or tone mapping.
   - Preserve each selected frame's source PTS and source time base.
   - Preserve source pixel format and relevant color properties where the
     selected-frame encoder/container combination supports them.
   - Keep a sidecar/in-memory mapping from each output frame to its requested
     movie timestamp, original source PTS, and original source time base. Do not
     infer the source identity solely from output frame numbering.
3. **Normalize with the system FFmpeg executable**
   - SDR: retain the established BT.709 matrix/range conversion to full-range
     RGB, using the existing validated `scale` chain.
   - HDR: retain the established linearization, Hable tone mapping, BT.709
     conversion, and RGB output chain using `zscale` where supported by the
     system FFmpeg.
   - Remove HDR mastering-display and content-light metadata after conversion,
     as in the existing implementation.
   - Use passthrough frame timing and an explicit encoder time base. Avoid
     frame-rate-derived timestamp rewriting.
4. **Read normalized frames**
   - Decode the normalized NUT output with PyAV.
   - Associate every output image with its original source timing using the
     preserved mapping and verify the NUT timestamps against that mapping.
   - Return the existing `SampledFrame` contract; downstream analysis should
     not need to know which decode path produced the image.

## Implementation sequence

### Phase 0 — Baseline and capability checks

- Record the active branch and working-tree state before local edits.
- Confirm the standalone FFmpeg executable selected by the application.
- Check that this executable exposes `zscale`, `tonemap`, `scale`, and the
  FFV1 encoder.
- Record the PyAV version and the software-decoded pixel formats encountered
  for representative SDR and HDR samples.
- Do not start full-movie inference.
- Run `python tools/diagnose_nut_transport.py` to capture the local capability
  baseline. The script reports PyAV's linked libraries and filter availability
  separately from the system FFmpeg executable.

### Phase 1 — NUT transport proof

The initial diagnostic at `tools/diagnose_nut_transport.py` can exercise a
finite set of real source frames using the local PyAV software decoder. It
writes those frames to a temporary FFV1/NUT file, reads them back, and reports
frame count, exact presentation timestamps, pixel format, dimensions, and color
metadata. Run it against both representative SDR and HDR media.

This is a proof script, not yet the production helper. If a source pixel format
is not advertised by the installed FFV1 encoder, it deliberately fails rather
than inserting an unrequested conversion.

After the diagnostic establishes the viable format/timestamp behavior, implement
a small, independently testable production helper for writing a finite sequence
of already-selected PyAV frames to a temporary NUT file and reading it back.

Acceptance criteria:

- Frame count is unchanged.
- Frame order is unchanged.
- PTS and time base round-trip exactly, or an explicit mapping preserves the
  exact original values when the container time base is rescaled.
- Pixel format and dimensions are preserved before normalization.
- Representative 8-bit SDR and 10-bit HDR source frames remain decodable.
- No color conversion occurs during this transport stage.

Do not change the production sampler until these criteria pass.

### Phase 2 — FFmpeg normalization proof

Feed the NUT transport output to the system FFmpeg executable and produce
normalized RGB NUT output.

Acceptance criteria:

- SDR limited-range black/white and color-range test patterns map correctly
  to full-range RGB.
- SDR conversion does not invoke tone mapping.
- HDR test material follows the established Hable chain and produces valid,
  non-corrupt RGB frames.
- Output frame count/order matches input.
- Source timestamps remain exactly recoverable.
- HDR mastering-display and content-light metadata are absent after conversion.
- No PyAV `zscale` filter dependency exists.

### Phase 3 — Software sampler integration

Replace per-frame PyAV graph normalization with a bounded batch pipeline:

- PyAV selects frames in timestamp order.
- Selected frames are written to a temporary source-format NUT file.
- Standalone FFmpeg normalizes the batch.
- Normalized frames are joined back to the original requested/actual timestamp
  records.
- Temporary files are cleaned up on success, failure, or cancellation.

The batch must be bounded by a sampling window or another explicit memory/disk
limit. Do not buffer an entire movie.

### Phase 4 — Shared normalization stage

Refactor the D3D11VA and software paths to call the same FFmpeg normalization
helper. Keep their decode/selection implementations separate until both pass
the same normalization and timestamp tests.

### Phase 5 — Regression and real-media validation

Run focused unit/integration tests first, then the full pytest suite.

Validate with known SDR and HDR samples, including:
- Limited-range SDR BT.709.
- HDR10/PQ 10-bit material.
- A sample with non-zero stream start time or non-zero initial PTS.
- A fractional frame rate such as 24000/1001.
- A range seek away from the beginning of the movie.

For each sample, compare requested timestamp, actual timestamp, source PTS,
source time base, output frame count, image dimensions, pixel format, and
representative pixel values.

Do not run long movie inference as part of these tests.

## Safety and compatibility constraints

- Keep this work on `feature/unified-ffmpeg-normalization`.
- Do not modify `main`.
- Do not remove the existing D3D11VA path until the replacement is validated.
- Do not silently fall back to unnormalized RGB conversion if FFmpeg fails.
- Do not use PyAV's `zscale` filter.
- Do not assume that NUT preserves every source property automatically;
  explicitly verify timestamps, time bases, pixel formats, and color metadata.
- Preserve the public `SampledFrame` fields and downstream sampler behavior.
- Keep all media processing local.
