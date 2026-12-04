# D3D11VA Metadata-Only Sampling Experiment

## Purpose

Determine whether FFmpeg can select the exact candidate source frames on the
configured D3D11VA decoder path and report their metadata without transferring
pixel data to system memory.

This is a feasibility experiment only. It is not wired into the movie-analysis
pipeline and does not change the existing software metadata prepass.

## Method

The experiment runs the existing schedule-selection expression on D3D11VA
hardware frames, followed by FFmpeg's showinfo filter (with pixel checksums disabled) and a null output:

```text
D3D11VA decode -> select -> showinfo=checksum=0 -> null
```

There is deliberately no hwdownload, pixel-format conversion, RGB allocation,
or normalization. The showinfo records provide frame PTS, filter time base,
width, and height. Requested timestamps are associated with those records in
schedule order, matching the existing sequential selection contract.

The experiment currently targets the configured Intel D3D11VA adapter
(vendor_id=0x8086). It does not test NVIDIA NVDEC.

## Automated tests

Run:

```powershell
pytest tests/video/test_d3d11va_metadata.py -q
```

The tests cover checksum-disabled command construction, showinfo parsing, exact PTS/time-base preservation, nonzero
timeline origins, invalid/missing metadata, excess selected frames, and the
critical command invariant that the metadata path uses showinfo without
hwdownload and writes to the null muxer.

These unit tests do not prove that the installed FFmpeg build supports
showinfo on D3D11 hardware frames. That is what the local diagnostic checks.

## Local hardware validation

Run the diagnostic against both an SDR and HDR source clip, using the same
15-second range used by the earlier schedule-validation experiment:

```powershell
python tools/validate_d3d11va_metadata.py "E:\Movies\Ant-Man\Marvel's Ant-Man - Lossless.mkv" --start 166.007 --duration 15 --sample-rate 6 --output artifacts/d3d11va-metadata-validation/ant-man.json
python tools/validate_d3d11va_metadata.py "E:\Movies\Jaws\Jaws.mkv" --start 166.007 --duration 15 --sample-rate 6 --output artifacts/d3d11va-metadata-validation/jaws.json
```

The diagnostic compares each metadata record with the software sampler using
requested timestamp, source PTS, time base, width, and height. All must match.
It also records elapsed time for the software sampling path and metadata-only
D3D11VA path.

A successful run demonstrates that showinfo can expose the required metadata
without pixel download on this machine. It does not, by itself, demonstrate
that a two-pass selective-transfer pipeline is faster: the metadata pass still
decodes the clip, and the eventual selective image pass would decode it again.

## Go/no-go criteria

Proceed to a complete selective-transfer benchmark only if:

1. Both SDR and HDR diagnostics complete successfully on the user's machine.
2. The D3D11VA metadata records exactly match software source-frame selection.
3. showinfo operates on hardware frames without requiring hwdownload.
4. The measured metadata-pass cost leaves a plausible path to net end-to-end
   savings after accounting for the second decode required by the image pass.

If showinfo cannot operate directly on D3D11VA frames, or parity fails, stop
this optimization investigation rather than adding a more elaborate metadata
extraction mechanism without new evidence.

Even if this experiment passes, production integration remains a separate
decision. It must be benchmarked end-to-end before the planner, selective
image pass, or per-window routing is connected to normal analysis.
