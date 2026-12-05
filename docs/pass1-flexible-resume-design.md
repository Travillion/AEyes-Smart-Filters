# Flexible Pass 1 Resume Design

## Goal

Allow an interrupted Pass 1 movie run to continue with a new sampling/window configuration while preserving every completed window artifact as immutable evidence. A resumed run may use different sampling rates, window durations, overlap, decoder, model, prompts, and inference settings. Every window must retain an explicit record of the configuration that produced it.

## Resume boundary and overlap obligations

A completed window certifies only that the analysis assigned to that window finished. It does **not** certify that every timestamp inside its time range is fully covered by the run, because the overlap is intentionally assigned to both neighboring windows. The preceding window may investigate suspicious frames into the overlap, but it must not defer analysis of the overlap to its successor.

After reconciling and validating persisted artifacts, find the first unfinished window in the prior active layout. The resume boundary is the **start of that first unfinished window**. This deliberately reanalyzes the overlap with the preceding completed window.

Example with 15-second windows and 3 seconds of overlap:

| Window | Time range | Status |
|---|---:|---|
| 0 | 0–15s | Complete |
| 1 | 12–27s | Failed |

Resume begins at 12 seconds, not 15 seconds. The 12–15-second interval is analyzed again because completion of window 0 does not discharge window 1's analysis obligation for that overlap.

The new window sequence begins at this conservative boundary and runs to the immutable original analysis-range end. The new window duration and overlap determine the new sequence. Context/lookback frames may also be supplied from before the boundary when required by decoding or model context, but context-only frames must be distinguished from frames assigned to new analysis windows.

If no windows completed, the resume boundary is the original analysis-range start. If all windows completed, the run is already complete and cannot be resumed. Never calculate the boundary as the greatest completed `end_seconds` or infer that an overlap is covered by only one completed window.

Reanalysis of an overlap is intentional. Previously completed artifacts remain immutable; any duplicate or revised observations must be reconciled at the reporting/deduplication layer rather than by modifying old artifacts.

## Immutable and revisable data

The following remain immutable across a resume:
- Movie identity (resolved source path, size, modification time/fingerprint, duration).
- Original analysis-range start and end.
- Existing completed window artifacts and their original timestamps/configuration.

The following may be revised for newly generated windows:
- Sampling rate.
- Decoder.
- Window duration and overlap.
- Model and model version.
- Prompt/instruction and response-schema versions.
- Detection thresholds and other inference/preprocessing settings, where the relevant pipeline supports them.
- Cutsheet generation policy only if its effects are explicit and safe for the existing run directory.

The CLI restores the latest effective settings by default. Explicit command-line options override those defaults for the newly generated windows. Options that are not explicitly supplied must not silently reset to global defaults.

## Manifest model

The run manifest should retain:
- A monotonically increasing configuration revision number and a complete JSON-compatible snapshot for each revision.
- Revision creation time, resume boundary, reason/overrides, and the revision from which it was derived.
- Immutable movie and analysis-range identity.
- An append-only window history. Completed and superseded old window records remain present. New windows receive globally unique monotonically increasing indexes (and preferably a stable ID derived from revision plus exact time bounds).
- Each window's configuration revision and effective processing metadata.
- Per-window attempts and artifact path.

The manifest's active expected/completed counts must be defined clearly so superseded windows are not counted as pending work. Reconciliation must validate each completed artifact against that window's own processing/configuration revision rather than comparing all artifacts against one mutable run-level processing record.

## Window IDs and artifacts

Never reuse a window index or overwrite a completed artifact. New windows receive indexes after the highest index ever allocated in the run, including superseded windows. Artifact filenames remain unique. Add a stable window identifier that includes the configuration revision and exact start/end timestamps; retain the numeric index for compatibility and sorting.

Each artifact must include the configuration revision and effective window settings used to produce it. The artifact remains independently interpretable even if the manifest later gains more revisions.

## Safety and failure behavior

- Reconcile and validate completed artifacts before calculating the resume boundary.
- Reject a movie-identity or original-range mismatch before mutating the manifest.
- Do not mutate completed artifacts.
- Supersede only unfinished windows from the prior active layout; retain their attempts and history.
- Require new windows to cover the remaining range continuously from the first unfinished window's start. Intentional overlap with previously completed windows is required at the resume boundary; do not treat that overlap as already discharged.
- Preserve the prior window layout and completion history so the resume boundary can be derived from the first unfinished window, not from the end of a completed window.
- Treat duplicate observations in the reanalyzed overlap as separate immutable provenance until report aggregation can safely deduplicate them; never rewrite prior artifacts.
- Preserve the original run range; a different requested range requires a separate run.
- A crash during revision creation must leave either the old active layout or a fully persisted new revision, never a half-applied layout.
- Concurrent resume processes remain unsupported until a run-level lock is implemented.

## Decoder fast seek

Fast seeking is a separate optimization after flexible windowing is correct. It should seek to a safe earlier decode point, reconstruct any required decoder/timestamp state, and emit frames only for the new analysis range. Timestamp validation must prove that seeked output matches the movie timeline. Software and D3D11VA paths should be tested independently.

## Implementation sequence

1. Manifest/configuration revisions, append-only window history, unique window identity, per-window provenance, and flexible CLI overrides.
2. Resume window regeneration from the first unfinished prior window's start (thereby reanalyzing its overlap with the preceding completed window); tests for failed successors, changed sample rate, duration, and overlap.
3. Fast decoder seeking with timestamp/context regression tests.
4. Movie-level summary/report aggregation across configuration revisions.

## Initial compatibility policy

Existing schema-1.0 manifests must remain resumable with their original settings. On the first flexible resume, migrate their single original configuration into revision 1 and attach revision 1 to existing windows/artifacts without rewriting completed artifacts. If that provenance cannot be established safely, fail closed with a clear migration error rather than guessing.
