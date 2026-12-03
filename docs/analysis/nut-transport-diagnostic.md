# Local FFmpeg and NUT transport diagnostic

This diagnostic checks the installed tools on the Windows development machine. It is
read-only with respect to the movie: selected frames are decoded with PyAV software
decoding, written to a temporary FFV1/NUT file, read back, and the temporary directory
is removed.

## 1. Check installed capabilities

From the repository root, with the project virtual environment active:

```powershell
python tools/diagnose_nut_transport.py
```

This reports:
- Python and PyAV versions, linked FFmpeg library versions, PyAV filters, and FFV1
  encoder pixel formats.
- The exact system `ffmpeg.exe` found on PATH, its version, and availability of
  `scale`, `zscale`, `tonemap`, `sidedata`, FFV1, and NUT muxing/demuxing.
- A PASS/FAIL result for the system FFmpeg capabilities needed by the planned
  normalization chains.

The expected design is that system FFmpeg has `zscale`, while PyAV may not. The
script reports both environments independently; it does not require PyAV's own
filter list to contain `zscale`.

## 2. Prove source-frame NUT transport

Run the test against a representative SDR movie and a representative HDR movie.
Choose a few timestamps well inside each movie, including a timestamp away from the
beginning so seeking is exercised.

```powershell
python tools/diagnose_nut_transport.py --media "E:\Movies\SDR Example.mkv" --timestamps 120,121.5,300
python tools/diagnose_nut_transport.py --media "E:\Movies\HDR Example.mkv" --timestamps 120,121.5,300
```

Each run checks that:
- PyAV software decoding selects the first frame at or after each requested
  movie-relative timestamp.
- FFV1 advertises support for the decoded source pixel format. The diagnostic
  refuses to silently convert an unsupported format.
- The selected frames can be written to and read from a temporary NUT file.
- Frame count, dimensions, pixel format, exact presentation timestamps, and color
  metadata survive the round trip.
- The temporary file is removed when the test finishes.

The script prints a JSON report. Preserve the complete output for review. A nonzero
exit code means a required FFmpeg capability or a NUT transport check failed.

## Important limitations

- This is a capability and transport diagnostic, not the production sampler change.
- It does not normalize SDR or HDR frames and does not invoke GPU decoding.
- It does not establish that every codec/pixel format in the movie collection is
  supported by FFV1. The chosen SDR/HDR samples provide an initial representative
  proof only.
- If FFV1 rejects a source pixel format, do not change the diagnostic to insert a
  conversion. Report the pixel format and investigate a transport option that
  preserves the source representation.
- A successful run is necessary but not sufficient for implementation. The next
  validation stage must exercise the standalone FFmpeg normalization chains and
  inspect the resulting RGB frames and timestamps.
