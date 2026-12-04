# Pass 1 Selective Initial-Image Transfer

## Purpose

Reduce image download, normalization, and RGB memory work while preserving the
exact initial evidence frames selected by the existing per-window pipeline.

This path is now integrated into the Pass 1 movie orchestrator. It does not
change candidate sample rate, analysis window duration, overlap, the
endpoint-preserving selector, the 12-image initial budget, iterative follow-up
sampling, model prompts, or artifact formats.

## Production flow

```text
Uniform FPS candidate schedule
    -> metadata-only decode of candidate frames
    -> actual overlapping-window membership
    -> existing per-window endpoint-preserving selection
    -> deduplicated source-frame plan
    -> bounded chronological image batch
    -> scheduled decode / hwdownload / normalization
    -> route images to their original windows
    -> existing iterative analysis and per-window artifact persistence
```

The metadata prepass uses the configured decoder. Software decoding uses PyAV
without image normalization; D3D11VA uses
`select,showinfo=checksum=0,null`, with no `hwdownload` or pixel allocation.

The planner applies the same `select_evenly_spaced_indices()` helper used by
the live iterative pipeline. It derives window membership from actual decoded
timestamps and keys source images by PTS plus time base. The router restores
each candidate's original requested timestamp after the image pass, which
targets the resolved source timestamp; this preserves both requested and
actual timestamps in model-interaction artifacts. Frames selected by multiple
windows within the same batch are transferred once and shared by those windows.

## Bounded execution

A full movie can require thousands of initial images, while an irregular
D3D11VA filter expression is limited to 128 targets. Pass 1 therefore groups
chronological windows into batches with at most 32 unique initial images by
default. Each batch is planned, decoded, routed, analyzed, and released before
the next batch is loaded. The lower limit also bounds the temporary normalized
NUT output and resident RGB working set.

A source frame selected by windows on opposite sides of a batch boundary may
be decoded again in the next batch. This is a deliberate bounded-memory tradeoff;
the planner still deduplicates all overlap within each batch. The iterative
pipeline's one-window lookahead remains intact across batch boundaries.

The metadata windows are retained for the selected analysis range, but contain
only timestamps, source PTS/time base, and dimensions—not RGB image arrays.
Captured model interactions are released after their window artifact, cutsheet,
and completion callback succeed, preventing the artifact recorder from
retaining every window's image buffers for the duration of a movie run.

## Validation

### D3D11VA metadata-only parity

Local validation on the configured Intel D3D11VA adapter showed exact source
frame metadata parity with software sampling:

- Ant-Man SDR: 90 frames; metadata prepass 1.125s vs software metadata 1.165s
- Jaws 4K HDR: 90 frames; metadata prepass 1.865s vs software metadata 18.126s

### Selective-transfer benchmark

The historical results below compare the existing all-candidate image pass
with metadata discovery plus one unbatched selective image pass. They are from
the Intel D3D11VA adapter and do not establish NVIDIA NVDEC behavior.

| Source | Range | Baseline | Metadata + selective images | Time saved | RGB payload saved |
|---|---:|---:|---:|---:|---:|
| Ant-Man SDR | 30s | 6.51s | 4.04s | 37.84% | 81.67% |
| Jaws 4K HDR | 30s | 20.42s | 8.68s | 57.52% | 81.67% |
| Deja Vu VC-1 SDR | 120s | 20.86s | 8.60s | 58.78% | 85.69% |

The production bounded-batch implementation was then benchmarked on the same
120-second Deja Vu VC-1 range:

| Path | Elapsed time | Normalized RGB payload |
|---|---:|---:|
| Existing all-candidate path | 20.983s | 4.48 GB |
| Production selective batches (32-image limit) | 10.367s | 672 MB |
| Improvement | **50.59% faster** | **85.00% less** |

The production run processed 720 metadata candidates, planned 103 unique
initial images across ten windows, and actually transferred 108 images. The
five additional transfers are batch-boundary duplicates. All ten windows
selected the exact same source PTS/time-base identities as the baseline, with
12 initial images per window. Metadata discovery took 3.372s and the batched
image pass took 6.995s.

All diagnostics reported exact per-window source PTS/time-base parity. The
RGB payload figures describe normalized RGB image memory, not exact raw YUV
bytes transferred by `hwdownload`.

## Limitations and remaining validation

- Hardware validation currently covers Intel D3D11VA, not NVIDIA NVDEC.
- The production 32-image batching strategy has now been benchmarked over a
  120-second VC-1 range with exact per-window source-frame parity and a 50.59%
  end-to-end time reduction. A complete feature-length movie run remains
  necessary to measure cumulative metadata-pass and batch-startup costs.
- Cross-batch overlap can cause a small number of selected frames to be
  transferred again at batch boundaries.
- Production runs configured with the software decoder retain the established
  one-pass all-candidate sampling path. The metadata/selective software path
  remains available for validation but is not enabled until its separate
  end-to-end performance tradeoff is measured.
- The current software and D3D11VA normalization paths can produce different
  RGB values. This optimization preserves selected source-frame identity; it
  does not claim cross-decoder pixel-hash parity.
- No sampling-rate reduction or content-aware frame-selection policy is part
  of this change.

## Reproduction commands

The 30-second SDR/HDR diagnostics:

```powershell
python tools/benchmark_selective_transfer.py "E:\Movies\\Ant-Man\\Marvel's Ant-Man - Lossless.mkv" --start 166.007 --duration 30 --sample-rate 6 --output artifacts/selective-transfer-benchmark/ant-man.json
python tools/benchmark_selective_transfer.py "E:\Movies\\Jaws\\Jaws.mkv" --start 166.007 --duration 30 --sample-rate 6 --output artifacts/selective-transfer-benchmark/jaws.json
```

The 120-second VC-1 diagnostic (the current tool uses the production
32-image batch limit by default; override it with
`--max-initial-images-per-batch` when testing a different bound):

```powershell
python tools/benchmark_selective_transfer.py "E:\Movies\\Deja Vu\\Deja Vu.mkv" --start 2386.5505 --duration 120 --sample-rate 6 --window-seconds 15 --overlap-seconds 3 --image-budget 12 --output artifacts/selective-transfer-benchmark/deja-vu-vc1-120s.json
```

Focused tests:

```powershell
pytest tests/analysis/test_selective_transfer.py tests/analysis/test_sampling_plan.py tests/analysis/test_movie_orchestrator.py tests/analysis/test_artifact_pipeline.py tests/video/test_d3d11va_metadata.py tests/video/test_sampler.py -q
```
