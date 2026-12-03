# Video Decode and Frame-Transfer Diagnostic

Status: diagnostic only. This document defines a bounded experiment; it does not change
Pass 1 sampling, decoding, normalization, or model behavior.

## Question

Where is time spent in the current video input path, and is the D3D11VA
`hwdownload`-before-`select` ordering causing avoidable GPU-to-system-memory
transfers?

The experiment must distinguish:

1. Compressed-picture decoding and reference-frame work.
2. Moving decoded hardware frames from GPU surfaces into system memory.
3. Selecting the requested presentation frames.
4. SDR/HDR color conversion and RGB normalization.
5. The existing software-decoder path, which decodes through PyAV and only
   normalizes the selected frames in bounded batches.

Do not infer decode savings from a lower selected-frame count. Inter-frame
reference decoding may still be required for frames that are not emitted.

## Scope and guardrails

- Run manually against a short, representative range (30–60 seconds), not a
  whole movie.
- Use the same source, stream, range, sample cadence, and FFmpeg build for every
  comparison.
- Start with one SDR clip and one HDR clip. Prefer a high-motion section with
  normal Blu-ray/UHD encoding characteristics.
- Run each case three times, alternating order where practical. Record cold
  and warm runs separately; do not compare a cold first run with warm repeats.
- Do not change production code or the default 6 fps / 12-frame model budget.
- Do not change the decoder selected by normal Pass 1 runs.
- Do not treat a faster filter graph as valid until frame counts, timestamps,
  and normalized image output have been checked for equivalence.
- The current D3D11VA sampler explicitly creates an Intel D3D11VA device
  (`vendor_id=0x8086`). Record which GPU actually performs decode. The RTX
  4070 Ti SUPER is not necessarily the device used by this path.

## What the current implementation does

### Software path

`_iter_pyav_sampled_frames()` decodes sequentially through PyAV until it finds
the first decoded presentation frame at or after each requested sample time.
It does not normalize every decoded frame. Only selected frames are accumulated
in bounded batches and sent through `normalize_selected_frames()`.

Therefore, software decoding still performs inter-frame decode work across the
range, but color normalization and RGB materialization are limited to selected
frames. This is an important distinction when measuring the software path.

### D3D11VA path

The current filter chain is:

```
hwdownload,format=p010le-or-nv12,select,color-conversion,format=rgb24,...
```

The `select` filter currently runs after `hwdownload`. Consequently, every
decoded frame reaching this filter chain is downloaded before the unselected
frames are discarded.

The proposed optimization to test is:

```
select,hwdownload,format=p010le-or-nv12,color-conversion,format=rgb24,...
```

This may reduce transfers if the installed FFmpeg build permits `select` to
pass D3D11 hardware frames through correctly. It cannot remove the decoder's
inter-frame reference dependencies. If the graph rejects hardware frames or
silently inserts a download, record that result; do not force it into production.

## Test matrix

Use a single 30–60 second interval and the same video stream for each case.

| Case | Decode | GPU download | Selection | Color normalization | Purpose |
|---|---|---|---|---|---|
| A | D3D11VA | No explicit download | None | None | Decoder-only lower-bound attempt |
| B | D3D11VA | Every decoded frame | None | None | Decode + full transfer baseline |
| C | D3D11VA | Selected frames only | Before download | None | Candidate transfer optimization |
| D | D3D11VA | Every decoded frame | After download (current order) | None | Isolate current ordering |
| E | D3D11VA | Selected frames only | Before download | Current SDR/HDR chain | Candidate end-to-end input path |
| F | D3D11VA | Every decoded frame | After download | Current SDR/HDR chain | Current end-to-end input path |
| G | PyAV software path | N/A | Current timestamp selection | Selected frames only | Actual software path reference |

Case A is optional: a null output may require a software frame and cause an implicit transfer.
If it fails, or the output graph adds an implicit transfer, mark it unavailable rather
than treating its time as decode-only. Case B and D provide the more reliable
full-download baseline.

For B–F, compare the exact selected frame count and presentation timestamps.
The candidate ordering is only useful if it emits the same requested samples as
the current ordering.

## FFmpeg command shape

Use the same options and input range used by the current sampler:

- `-init_hw_device d3d11va=igpu:,vendor_id=0x8086`
- `-filter_hw_device igpu`
- `-hwaccel d3d11va -hwaccel_output_format d3d11`
- `-ss START -t DURATION -copyts -i INPUT`
- `-map 0:VIDEO_STREAM_INDEX -an -sn -dn`
- `-benchmark -stats -fps_mode passthrough`
- `-f null NUL` (Windows)

Use the same codec-specific decoder options as the production sampler when
needed (currently the VC-1 workaround adds `-extra_hw_frames 32`).

For a 6 fps sample cadence, the selection expression should use the same
absolute timestamp grid as the production filter:

```
select='gte(t\\,START+selected_n*(1/6))*lt(t\\,END)'
```

Replace START and END with the absolute movie timestamps used by the production
filter. Use the actual SDR or HDR normalization chain from
`_normalization_filter()` for E/F. Do not substitute a generic RGB conversion:
the HDR tone-map and SDR range handling are part of the work being measured.

Build the following filter graphs:

- B: `hwdownload,format=SOURCE_DOWNLOAD_FORMAT`
- C: `SELECT,hwdownload,format=SOURCE_DOWNLOAD_FORMAT`
- D: `hwdownload,format=SOURCE_DOWNLOAD_FORMAT,SELECT`
- E: `SELECT,hwdownload,format=SOURCE_DOWNLOAD_FORMAT,CURRENT_COLOR_CHAIN`
- F: `hwdownload,format=SOURCE_DOWNLOAD_FORMAT,SELECT,CURRENT_COLOR_CHAIN`

Use `p010le` for the current 10/12-bit download path and `nv12` for the
current 8-bit path, matching the source pixel format decision in
`_normalization_filter()`.

For A, try the same hardware decode input with no explicit `hwdownload` and a
null output. If FFmpeg refuses the hardware frames, record “not supported by
this output graph”; do not add an unreported conversion to make it run.

## Software-path measurement

Measure G with the existing Pass 1 software sampler, not only a generic
FFmpeg command. Use the same short range and sample rate. Record:

- wall-clock elapsed time for the complete sampling iterator;
- number of decoded/selected frames emitted;
- time spent in the iterator versus time spent materializing/normalizing each
  selected batch, if instrumentation is added for the diagnostic run;
- peak process memory if readily available.

Do not add permanent logging or profiling hooks to the production sampler for
this experiment. If stage-level timing requires instrumentation, keep it behind
an explicit diagnostic entry point and remove or isolate it after the test.

## Measurements to record

For every run, capture:

- movie/file identifier (not a copy of the file);
- video stream index, codec, resolution, pixel format, bit depth, frame rate;
- SDR/HDR and source color metadata;
- GPU used for decode and driver version;
- FFmpeg and FFprobe versions/build configuration;
- range start/end and duration;
- filter graph / case letter;
- elapsed wall time and FFmpeg `speed=` / frame count;
- output frame count and first/last PTS;
- errors, implicit hardware-transfer warnings, or filter negotiation messages.

Use the median of the three comparable runs for the first comparison. Keep
per-run values visible; do not report only a single averaged number.

## Correctness checks

Before comparing performance, verify:

1. B and D process the same decoded range.
2. C and D produce the same selected-frame count and selected PTS values.
3. E and F produce the same selected-frame count and PTS values.
4. E and F produce visually equivalent normalized RGB frames. Compare exact
   hashes first; if they differ, inspect a small set of paired frames and
   quantify the difference rather than assuming the change is harmless.
5. SDR and HDR both pass independently. A result for one does not establish
   correctness for the other.
6. The production sampler's requested-to-actual timestamp behavior remains
   unchanged if a candidate implementation is eventually considered.

## Interpretation

- **B much slower than C:** likely evidence that full-frame downloads are
  expensive and that pre-download selection is worth further validation.
- **C and D similar:** transfer cost may not dominate, or the hardware/filter
  graph may already be avoiding some transfer work. Inspect verbose logs and
  verify actual hardware-frame behavior before concluding.
- **E/F much slower than B/D:** color conversion / tone mapping is a material
  cost after transfer.
- **Software G much slower than D3D11VA:** hardware decode may be beneficial,
  but compare equivalent output counts and normalization work.
- **Software G close to D3D11VA:** decode may not be the dominant bottleneck;
  avoid adding complexity without a measured benefit.
- **A unavailable:** no conclusion about pure decode time can be drawn from
  this matrix. The B/C and D comparisons still test transfer ordering.

This experiment does not test a lower sample rate. Keep the 6 fps candidate
grid and 12-frame initial model budget unchanged. It also does not test
model-inference time; that remains a separate downstream cost.

## Decision gate

Only consider changing the production D3D11VA filter order if:

- the candidate graph is supported by the installed FFmpeg build;
- SDR and HDR correctness checks pass;
- selected frame count and timestamps match the current implementation;
- the measured improvement is repeatable and material on representative media;
- no meaningful regression appears in memory use, stability, or startup time.

Otherwise, record the result and return to the Pass 1 roadmap without further
sampling redesign work.

## Executable filter-order comparison

The companion script `tools/diagnose_d3d11va_filter_order.py` implements the
focused comparison for the existing Ant-Man SDR and Jaws HDR test ranges. It
uses the production sampler's `_normalization_filter()` and
`_d3d11va_decoder_options()` helpers so the color pipeline, timestamp grid,
device selection, and codec-specific options are not independently
reimplemented.

From the repository root in the active virtual environment:

```powershell
python tools/diagnose_d3d11va_filter_order.py --case ant-man --case jaws --runs 3 --warmups 1 --output-dir artifacts/d3d11va-filter-order/first-run
```

The five cases are:

| Case | Filter order | Output | What it measures |
|---|---|---|---|
| B | download → observe | null | All decoded frames reaching the download stage |
| C | select → download → observe | null | Candidate selected frames reaching the download stage |
| D | download → select → observe | null | Current-order selected frames after full-frame download |
| F | download → select → normalize | temporary NUT | Current production ordering and normalized output |
| E | select → download → normalize | temporary NUT | Candidate ordering and normalized output |

The raw C/D comparison is the direct transfer-order timing comparison. B is a
full-download baseline; it is useful for showing how many frames reach the
download stage, but B alone is not the current selected-frame path.

B/C deliberately stop before RGB normalization and send the downloaded
software frames to FFmpeg's null output. E/F use the complete production
normalization chain. E/F normalized NUT files are temporary; the script reads
them back to calculate per-frame PTS and SHA-256 hashes of RGB pixels, then
deletes them. Logs and JSON reports remain in the output directory.

Each run records FFmpeg wall time, NUT readback time where applicable,
`showinfo` stage counts/PTS, FFmpeg benchmark lines, and the exact filter graph.
The default is one warmup followed by three measured runs. Graph order is
alternated between runs to reduce systematic ordering bias. The report includes
the per-run results and median elapsed times.

The script's overall status is a correctness gate, not a performance verdict.
It requires all measured runs to complete and E/F to agree on selected frame
count, PTS, and exact normalized RGB hashes. If `select` cannot operate on
D3D11 hardware frames in the installed FFmpeg build, C and/or E will report an
error; record that as an unsupported candidate graph rather than modifying
the graph to force it to work.

The script reports the configured Intel D3D11VA device (`vendor_id=0x8086`)
and captures `nvidia-smi` output as supplementary environment information.
Because the production path explicitly selects the Intel adapter, NVIDIA
utilization output does not establish which device performed this decode.

This is a bounded diagnostic implementation, not a production optimization.
It has not been run or validated against the local Ant-Man/Jaws files merely by
being added to the repository. Review its first-run output before drawing
conclusions. It does not measure model inference, and its wall-clock timings
include FFmpeg startup and seeking; compare only runs from the same machine,
source, FFmpeg build, and test range.
