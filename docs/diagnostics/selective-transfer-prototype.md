# Selective Image Transfer Prototype

## Purpose

Benchmark whether AEyes can reduce image normalization and transfer work while
preserving the exact initial evidence frames selected by the current per-window
pipeline.

This is an isolated prototype. It is not connected to the movie-analysis
orchestrator, does not change model prompts or sampling policy, and does not
change the production decoder default.

## Two-pass method

The benchmark compares:

**Current baseline**

```text
D3D11VA decode -> candidate timestamp selection -> hwdownload
-> SDR/HDR normalization -> RGB images -> per-window 12-frame selection
```

**Selective prototype**

```text
D3D11VA decode -> candidate timestamp selection -> showinfo -> null output
-> actual window membership -> existing per-window selection rule
-> deduplicated source-frame schedule
-> D3D11VA decode -> selected-frame hwdownload
-> SDR/HDR normalization -> RGB images -> per-window routing
```

The metadata pass uses no `hwdownload`, pixel conversion, RGB allocation, or
normalization. The image pass uses the existing D3D11VA scheduled sampler and
its existing SDR/HDR normalization filters. A source frame selected by more
than one overlapping window is transferred once and the resulting image is
shared by those windows.

Routing is keyed by source PTS plus time base. The router rejects missing,
duplicate, unexpected, or dimension/timestamp-mismatched images rather than
silently producing incomplete evidence. Per-window frame indices are reset to
match the existing iterative-pipeline input convention.

## Scope and constraints

- The production analysis pipeline is unchanged.
- The existing candidate sample rate, window duration, overlap, endpoint-
  preserving selector, and per-window image budget are unchanged.
- Window membership is derived from actual metadata timestamps, not nominal
  frame rate or guessed window boundaries.
- The D3D11VA implementation currently uses the Intel adapter
  (`vendor_id=0x8086`). This is not NVIDIA NVDEC validation.
- Irregular D3D11VA schedules are currently limited to 128 targets per filter
  invocation. This prototype intentionally does not add chunking. Keep the
  benchmark range short enough that its deduplicated initial-image schedule
  stays within that limit; a whole-movie implementation needs a separate,
  bounded chunking design.
- The reported RGB payload byte counts measure normalized RGB image memory,
  not the exact raw YUV bytes transferred by `hwdownload`.

## Tests

Run the routing tests and existing sampler/planner tests:

```powershell
pytest tests/analysis/test_selective_transfer.py tests/analysis/test_sampling_plan.py tests/video/test_d3d11va_metadata.py tests/video/test_sampler.py -q
```

The routing tests cover overlap reuse, per-window ordering/index reset, and
rejection of missing, duplicate, unplanned, or incorrectly ordered inputs.

## Local end-to-end benchmark

Use the same SDR and 4K HDR sources used for the metadata-only validation.
A 30-second range exercises multiple overlapping windows (15-second windows,
3-second overlap) while keeping the selective schedule comfortably below the
current 128-target limit:

```powershell
python tools/benchmark_selective_transfer.py "E:\\Movies\\Ant-Man\\Marvel's Ant-Man - Lossless.mkv" --start 166.007 --duration 30 --sample-rate 6 --output artifacts/selective-transfer-benchmark/ant-man.json
python tools/benchmark_selective_transfer.py "E:\\Movies\\Jaws\\Jaws.mkv" --start 166.007 --duration 30 --sample-rate 6 --output artifacts/selective-transfer-benchmark/jaws.json
```

The diagnostic performs the baseline and selective runs sequentially. It
requires exact per-window source-frame identity parity (PTS and time base) and
reports:

- Baseline full candidate image-pass time and number of candidate images
- Metadata-pass time and selective image-pass time separately
- Total two-pass time versus the baseline
- Per-window selected image counts
- Normalized RGB payload bytes for both approaches
- Exact per-window PTS/time-base routing comparison

A parity pass is the correctness gate. A faster end-to-end result is a separate
performance gate: if the metadata pass plus second decode is not faster than
the baseline, the optimization should not be promoted merely because it
transfers fewer RGB images.


### Longer VC-1 validation

The Deja Vu source provides the additional VC-1 codec coverage missing from
the Ant-Man and Jaws benchmarks. Use a two-minute range beginning at the
previously exercised Deja Vu timestamp. At 6 FPS this produces 720 candidate
timestamps and ten overlapping 15-second analysis windows (3-second overlap).
The selected, deduplicated image schedule should remain below the current
128-target D3D11VA limit; the benchmark now records both the planned target
count and the configured limit, and fails with a clear message if the limit
would be exceeded.

Before interpreting the result, confirm the report identifies the primary
video codec as `vc1`. The report also records resolution, pixel format,
frame rate, color metadata, HDR status, and source duration.

```powershell
python tools/benchmark_selective_transfer.py "E:\\Movies\\Deja Vu\\Deja Vu.mkv" --start 2386.5505 --duration 120 --sample-rate 6 --window-seconds 15 --overlap-seconds 3 --image-budget 12 --output artifacts/selective-transfer-benchmark/deja-vu-vc1-120s.json
```

This remains a diagnostic of the Intel D3D11VA path. VC-1-specific decoder
surface configuration is already shared by the metadata and image passes.
The test does not establish NVIDIA behavior or whole-movie schedule
scalability.

## Interpretation

The prior metadata-only experiment showed exact source-frame metadata parity
on the tested Ant-Man SDR and Jaws 4K HDR clips. It did not establish that the
two-pass method is faster. This benchmark supplies that missing end-to-end
measurement.

A successful result on these two clips validates only the tested Intel D3D11VA
path, codecs, ranges, and machine. It does not prove NVIDIA behavior, whole-movie
scalability, or production readiness. Production integration remains a
separate decision after reviewing correctness and timing results.
