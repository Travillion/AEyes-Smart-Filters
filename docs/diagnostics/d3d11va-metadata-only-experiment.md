# D3D11VA Metadata-Only Scheduled Sampling

## Purpose

Select the exact candidate source frames on the configured D3D11VA decoder path
and report their metadata without transferring pixel data to system memory.
This is the D3D11VA metadata implementation used by the Pass 1 selective
initial-image prepass.

## Method

The metadata pass runs the schedule-selection expression on D3D11VA hardware
frames, followed by FFmpeg's showinfo filter (with pixel checksums disabled)
and a null output:

```text
D3D11VA decode -> select -> showinfo=checksum=0 -> null
```

There is deliberately no `hwdownload`, pixel-format conversion, RGB
allocation, or normalization. The showinfo records provide frame PTS, filter
time base, width, and height. Requested timestamps are associated with those
records in schedule order, matching the existing sequential selection
contract.

The implementation currently targets the configured Intel D3D11VA adapter
(`vendor_id=0x8086`). It does not test NVIDIA NVDEC.

## Automated tests

Run:

```powershell
pytest tests/video/test_d3d11va_metadata.py tests/video/test_sampler.py -q
```

The tests cover checksum-disabled command construction, showinfo parsing, exact
PTS/time-base preservation, nonzero timeline origins, invalid/missing
metadata, excess selected frames, and the invariant that the metadata path
uses showinfo without hwdownload and writes to the null muxer. The common
`iter_scheduled_frame_metadata()` API dispatches to this implementation when
the configured decoder is D3D11VA.

## Local hardware validation

The metadata-only pass was compared with software source-frame selection:

- Ant-Man SDR: 90 frames, exact source-frame metadata parity
- Jaws 4K HDR: 90 frames, exact source-frame metadata parity
- Deja Vu VC-1 SDR: 720 frames over 120 seconds, exact source-frame metadata
  parity within the end-to-end selective-transfer benchmark

The 90-frame timings were 1.125s for D3D11VA vs 1.165s for software metadata
on Ant-Man, and 1.865s vs 18.126s on Jaws. The Deja Vu benchmark's metadata
pass took 3.379s.

These results demonstrate that showinfo exposes the required metadata without
pixel download on this machine. They do not establish NVIDIA behavior or
feature-length production performance.

## Production role and remaining validation

Pass 1 performs this metadata prepass before planning bounded image batches.
The selected image pass decodes the movie again, but only downloads and
normalizes the exact initial images required by each batch. This two-pass
approach is required to preserve the existing per-window index-based selector
without retaining every candidate RGB image in memory.

The 120-second Deja Vu benchmark established parity and a useful end-to-end
benefit for a 103-image selective schedule. The production implementation uses
smaller 32-image batches to bound temporary NUT output and resident RGB memory.
A feature-length hardware run is still needed to validate the production
batching strategy and its cumulative timing.
