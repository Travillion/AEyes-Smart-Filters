# Pass 2 architecture

**Status:** Implemented runtime and edited-preview review integration  
**Scope:** Runtime and behavioral contract for temporal boundary refinement after Directed Scene Review and Block Builder.

## Executable boundary policy

New opt-in database results follow the [exact editorial
contract](../design/project-database-pass2-editorial-contract.md). A preceding
KEEP remains a fallback reference and its immediate decoded successor begins
the cut. A following KEEP supplies the exact exclusive end. A missing outer
KEEP means the first CUT supplies the start or the last CUT's decoded successor
or verified EOS supplies the end. The original requested scene range is
provenance. The manifest workflow below describes the existing historical
format and behavior.


## 1. Purpose

Pass 2 converts an immutable Block Builder revision into precise, reviewable cut intervals. It refines the temporal boundaries of editorial CUT blocks without changing Pass 1 content assessments, human content decisions, or Block Builder CUT/KEEP decisions.

Pass 2 is local-only. The source movie and all derived artifacts remain on the user's machine; only selected image evidence is sent to the configured local Ollama model when model refinement is needed.

The final deliverables are:

- A durable, resumable Pass 2 run with a refined interval for every CUT block.
- Boundary provenance and evidence sufficient to audit every decision.
- One edited scene preview with all finalized CUT intervals removed, retaining KEEP footage only between the padded outermost CUT boundaries.
- A minimal Kodi-compatible EDL written beside the source movie, with a standalone exporter for regeneration.

## 2. Invariants

1. **Block Builder is authoritative for editorial intent.** Pass 2 consumes one exact saved revision. It never edits that revision.
2. **Content and editorial decisions remain separate.** Pass 2 does not rewrite model classifications, human review decisions, or CUT/KEEP statuses.
3. **KEEP is an absolute barrier.** A boundary search must not cross or include an established KEEP frame. Separate CUT blocks separated by KEEP remain separate.
4. **Refine each CUT block independently.** Start and end boundaries are separate tasks and may use different methods.
5. **Prefer deterministic evidence.** FFmpeg's `scdet` hard-cut detection is evaluated first. A suitable confirmed hard cut directly resolves the corresponding CUT boundary without a vision-model call. Vision refinement is used only when no suitable hard cut establishes that boundary.
6. **Fail conservatively, not catastrophically.** If a boundary cannot be established, default that boundary to its neighboring KEEP limit (or the applicable movie/analysis-range limit when no KEEP frame exists). Record the fallback; do not fail the entire run.
7. **Use source presentation timestamps.** Requested timestamps are seek targets only. Persist actual decoded PTS/time-base-derived timestamps for selected frames and final boundaries.
8. **Never infer a boundary across an editorial barrier.** A shot detector or vision model may propose evidence only inside the permitted search envelope.
9. **Persist before advancing.** Completed block/boundary results must survive interruption and be safely resumable.
10. **Do not claim human review where none occurred.** Handoff and run summaries preserve the existing model-only versus human-overridden counts from the saved build.

## 3. Handoff and input validation

The handoff starts from an explicitly selected saved Block Builder revision under the archive's `review/block-configurations/` directory.

Before analysis:

- Load the exact revision file; do not silently rebuild a new draft from the current UI state.
- Validate its schema, archive ID, source run ID, scene ID, and decision fingerprint against the corresponding directed archive and review decisions.
- Validate the source movie identity against the archive metadata (path, size, modification time, and fingerprint where available).
- Compute and persist a hash of the exact saved revision payload. The existing content-decision fingerprint does not include every editorial override, so the revision-payload hash is needed to bind a Pass 2 run to the precise CUT/KEEP build.
- Require explicit user confirmation showing the revision, number of CUT blocks, model-only/human-overridden frame counts, and any unresolved/excluded input conditions.
- Record the selected model and refinement configuration at run creation. Do not silently change them on resume.

The saved revision is immutable input. If review decisions or the source movie identity no longer match, reject the handoff and ask for a new valid build rather than attempting to reconcile it.

## 4. Boundary planning and permitted search envelopes

Create two independent boundary tasks for each CUT block: start refinement and end refinement.

For each block, the planner finds the nearest KEEP run/frame before and after it. Those KEEP boundaries constrain the task:

- Start search is limited by the preceding KEEP boundary and the block's first CUT evidence.
- End search is limited by the block's last CUT evidence and the following KEEP boundary.
- The KEEP frame itself is never part of the cut interval.
- If no neighboring KEEP exists, use the movie boundary or the selected analysis-range boundary, as applicable.
- A search may inspect contextual frames on either side of a candidate transition, but may not cross the KEEP barrier.
- CUT blocks separated by one or more KEEP frames are never combined.

Use half-open intervals internally: `[cut_start, cut_end)`. The start is the first included source frame; the end is the timestamp of the first excluded source frame. Persist the exact source frame/PTS that establishes each side of a transition.

A KEEP run may contain multiple sampled frames. The planner must preserve the actual temporal extent of the KEEP run rather than treating its first sample as an arbitrary point. The implementation should use the saved frame timestamps and interval ends to establish the conservative barrier.

## 5. Boundary frame provider and fast seeking

Introduce a reusable boundary-frame provider for shot analysis and vision refinement.

Responsibilities:

- Open the source movie and select the video stream.
- Seek backward to the nearest usable keyframe at or before the requested local region.
- Decode forward only from that keyframe to the requested region; discard decoded frames before the region.
- Decode the short local region once where practical, rather than independently reopening/seeking for every adjacent frame.
- Preserve each decoded frame's PTS, time base, actual timestamp, dimensions, and relevant color metadata.
- Cache decoded frames by stable source identity and PTS so overlapping start/end searches reuse work.
- Enforce the task's permitted search envelope before returning frames.
- Report seek time, decode time, decoded-frame count, cache hits, and actual timestamps for diagnostics.

Compressed inter-frame video cannot always seek to an arbitrary frame: decoding from the preceding keyframe is expected. The requirement is to avoid decoding from the beginning of the movie, not to promise zero pre-roll decoding.

The current `PyAVAdditionalFrameProvider` and shared PyAV timestamp sampler are useful implementation references, but the existing provider is a software-decoded model-evidence adapter and does not itself provide the persistent local-window cache required here. Reuse shared timestamp/normalization primitives where appropriate rather than duplicating decoder logic.

Initial shot analysis should use CPU image analysis. Hardware decoding may still be used if it is already supported and validated for the source; CPU analysis should not compete with Ollama for GPU resources. Keep the provider and detector interfaces backend-independent so a GPU analysis backend can be benchmarked later.

## 6. Hard-cut detection with FFmpeg scdet

Use FFmpeg's built-in `scdet` video filter as the deterministic hard-cut detector. Do not maintain a parallel custom pixel-difference, histogram, or structural-similarity detector for production Pass 2. `scdet` identifies abrupt visual shot changes; it does not identify semantic scene changes or objectionable content.

Run FFmpeg locally against the source movie and the task's permitted search region. The `aeyes.analysis.ffmpeg_scdet_runner.run_scdet` adapter probes the selected video stream timing, then invokes FFmpeg with input-side `-ss` and `-t` plus `-copyts` so the operation fast-seeks to the bounded interval while retaining source PTS. It maps only the selected video stream and captures per-frame metadata. FFmpeg's printed frame ordinal is local to that invocation; it preserves decoded source-frame order and is used only for duplicate grouping within that run. Exact movie-relative timestamps are reconstructed from integer PTS and the probed stream time base, adjusted by the source timeline origin, never from rounded `pts_time` text. A frame is a detection only when its metadata record contains both `lavfi.scd.time` (the scdet event marker) and `lavfi.scd.score`; `lavfi.scd.score` alone is emitted for ordinary frames and must not be treated as a transition. Preserve the event-time value for diagnostics, while deriving the authoritative movie-relative timestamp from integer PTS and stream time base.

### Duplicate consolidation

FFmpeg can emit detections on adjacent or nearly adjacent source frames for one visual transition. Consolidate those duplicates after detection without modifying FFmpeg's raw output:

1. Sort detections in source presentation order.
2. Group successive detections when the gap between their source-frame ordinals is no more than the configured maximum; initially use **two source frames**.
3. Treat each group as one transition.
4. Retain the **earliest source frame and its exact timestamp/PTS** as the representative. Never choose the highest-scoring later frame.
5. Retain every raw detection, score, PTS, and timestamp in the cluster diagnostics.

The grouping tolerance is configurable in source frames, not milliseconds. Grouping must use the decoded source-frame ordinal so it remains correct for variable-frame-rate media. The initial default is two frames, subject to validation against additional footage.

### Boundary decision behavior

- At a CUT block's start, if a confirmed hard cut identifies the beginning of the CUT shot inside the permitted envelope, accept the first source frame of that shot as the cut start.
- At a CUT block's end, if a confirmed hard cut identifies the beginning of the following KEEP shot inside the permitted envelope, use that shot's first source frame as the exclusive cut end.
- A suitable confirmed hard cut resolves that boundary directly. **Do not invoke vision refinement to reduce or adjust an already established hard-cut boundary.**
- If no suitable hard cut exists at the boundary, continue to iterative content refinement.
- A hard-cut candidate is usable only if it lies inside the task's permitted envelope and respects the KEEP barrier.
- A hard cut must never cause separate CUT blocks to merge or permit a search to cross a KEEP frame.

The production baseline is FFmpeg `scdet` threshold **2** with duplicate detections consolidated across a maximum gap of **two source frames**. This setting detected all 23 human-reference cuts in the calibrated Alien segment after consolidation (31 raw detections reduced to 23 transitions). Both values are runtime configuration, not architectural constants, so they can be adjusted without changing the boundary-resolution contract. The 250 ms tolerance belongs only to matching the 4 fps human reference during calibration; it is not applied to final boundary timestamps. Keep the calibration command available for regression checks as additional representative footage is evaluated.

Shot analysis provides boundary evidence only. It does not classify objectionable content and cannot alter CUT/KEEP decisions.

## 7. Iterative content refinement

Invoke local vision refinement only when scene detection does not identify an eligible shot-change boundary. The vision model refines the content boundary already established by Directed Scene Analysis; it is not a second general-purpose content scan and is not responsible for finding missed brief flashes.

### Fixed inputs and model contract

The orchestrator receives the original, immutable Block Builder KEEP and CUT reference frames, the directed scene description, and the target filter instructions/exclusions from the canonical archive. It retains both reference frames and their editorial decisions throughout the search.

Every model request contains exactly three images, in this order:

1. The original Block Builder KEEP reference (visual context only).
2. The original Block Builder CUT reference (visual context only).
3. One newly sampled candidate frame (the only frame to classify).

The model must never reclassify or override either reference. It classifies only the candidate against the directed scene's objectionable-content instructions and returns exactly one of:

- `{"classification":"clear"}`
- `{"classification":"flagged"}`

Do not request or accept confidence estimates, probabilities, explanations, timestamps, model-selected sampling instructions, or classifications for the reference images. There are no retries. A failed, malformed, or unusable model response makes this boundary unresolved and invokes the deterministic fallback.

The directed scene description supplies context; the filter instructions and exclusions define the target content. Do not pass prior model explanations for KEEP/CUT reference frames because Block Builder decisions may be editorial rather than content-based.

### Orchestrator-owned search

The orchestrator owns all timestamps, frame acquisition, candidate selection, result tracking, and termination. The model sees one candidate per request and has no control over the search.

- The permitted search interval is exactly the interval in the immutable Block Builder boundary task. Do not add a hardcoded one-second limit or any other independent duration cap.
- The original Block Builder KEEP and CUT references are fixed anchors. For a start boundary, KEEP is before CUT; for an end boundary, CUT is before KEEP.
- Select a candidate inside the remaining bracket (using the midpoint to narrow the interval), decode it through the shared frame provider, and classify that candidate once.
- For a start boundary, `clear` advances the KEEP side and `flagged` moves the CUT side backward.
- For an end boundary, `flagged` advances the CUT side and `clear` moves the KEEP side backward.
- Retain each candidate's requested timestamp, actual PTS/time-base timestamp, and clear/flagged result. Never submit the same source frame twice.
- Resolve only when the source frames on the two sides of the bracket are immediately adjacent in presentation order. The start pair is last KEEP then first CUT; the end pair is last CUT then first KEEP.

The two reference decisions are never reassessed. Candidate classifications refine the bracket; they do not alter any Block Builder editorial decision. Scene detection has already had first opportunity to identify a shot change, so this short-range content refinement does not need to reason about shot changes or perform a new flash-detection pass.

If the interval is exhausted without an acceptable adjacent KEEP/CUT pair, or the candidate request/response fails, use the original Block Builder KEEP reference as the conservative boundary. When no neighboring KEEP reference exists because the block reaches a directed-scene limit, use that existing scene-range limit; do not invent a synthetic KEEP classification.

Start and end results are independent. A start may be shot-aligned while the end is content-refined, for example.

## 8. Boundary result and provenance

Persist a structured result for every block, including:

- Block ID and source CUT frame keys.
- Exact input revision number and revision-payload hash.
- Archive ID, source run ID, scene ID, source movie identity, and decision fingerprint.
- Permitted start/end search envelopes and neighboring KEEP barriers.
- Final half-open cut interval and the resolved adjacent KEEP/CUT frame pair, with source PTS/time-base evidence for both sides of each boundary.
- Per-boundary method: `shot_aligned`, `content_refined`, `defaulted_to_keep`, or `defaulted_to_range_limit`.
- FFmpeg version, `scdet` threshold/configuration, raw detection metadata, consolidation tolerance, representative transition, and cluster membership. Record operational detector failures and whether vision was attempted afterward.
- Vision model ID, prompt/schema versions, immutable KEEP/CUT reference frame keys and PTS, and the ordered candidate evaluation ledger (requested timestamps, actual PTS/time base, and clear/flagged classifications).
- Candidate evaluation count, termination reason, and whether either boundary used a fallback.
- Processing timings and decoder diagnostics.

A model classification and a shot-boundary result are different evidence types and must remain separately represented. Do not collapse them into a single confidence score.

## 9. Run persistence and recovery

Use an archive-level Pass 2 directory separate from the immutable Block Builder revision, for example:

```text
<archive>/review/pass2/<pass2-run-id>/
    pass2-manifest.json
    blocks/
        block-0001.json
        block-0002.json
    review-clips/
        block-0001.mkv
        block-0002.mkv
    run-summary.json
```

The manifest records input revision identity/hash, movie identity, configuration, model/prompt versions, expected block/boundary tasks, and per-task status.

- Persist each completed boundary/block artifact atomically before marking it complete in the manifest.
- Resume only when the exact input revision hash, movie identity, and compatible configuration match.
- Never overwrite a completed immutable block artifact with different content.
- Keep recoverable operational failures separate from a legitimate unresolved-boundary fallback.
- A failure in one block must not discard completed blocks or prevent independent blocks from being resumed.

## 10. Edited scene preview

Generate exactly one local edited MP4 after all CUT boundaries have been finalized. This is a review of the resulting edit, not a context clip of the original Directed Scene.

- Collect every finalized CUT interval from the completed block artifacts and sort them chronologically.
- Treat intervals as half-open: `[cut_start, cut_end)`. Merge overlapping and adjacent intervals before constructing the edit.
- Calculate the preview window from the outermost finalized cuts only:
  - Preview start = first CUT start − configurable lead-in padding, clamped to movie time zero.
  - Preview end = last CUT end + configurable lead-out padding, clamped to the movie duration.
  - The current setting applies the same configurable padding to both ends; default is **5 seconds**.
- Do not use Directed Scene start/end as the preview bounds. KEEP footage that happens to bookend the Directed Scene is not retained unless it falls within the calculated padding window.
- Inside the preview window, concatenate every KEEP segment in source order and remove every finalized CUT interval. KEEP footage between CUT blocks remains intact.
- Preserve A/V synchronization by trimming video and primary audio to the same half-open KEEP segments, resetting timestamps per segment, then concatenating them in order.
- Encode one browser-compatible H.264/AAC-stereo MP4. Reuse AEyes' established frame-extraction color normalization, including the validated HDR-to-SDR tone map and SDR range handling. Tag output as BT.709 SDR. Omit subtitles, alternate audio tracks, attachments, and data streams.
- Record preview bounds, padding, merged CUT intervals, retained KEEP intervals, output path, encoding mode, and generation status in the manifest and run summary.
- Preview generation is independent of boundary validity. If preview encoding fails, record the error without invalidating completed boundary artifacts.
- The local review interface embeds this single edited preview with HTTP byte-range support. No separate download workflow is required.

For a completed Pass 2 run created before this preview implementation, regenerate the MP4 from its immutable boundary artifacts without rerunning scdet or vision:

```powershell
python tools/build_pass2_cut_preview.py `
  --run-directory "<archive>\\review\\pass2\\<run-id>" `
  --padding-seconds 5
```

The utility validates every block artifact and source movie identity, writes `cut-preview.mp4`, and updates the run manifest and summary. It refuses to create a partial preview when any CUT block is not completed.

## 11. Suggested module boundaries

Names are provisional; keep modules cohesive and avoid one large Pass 2 orchestrator.

- `pass2_models.py`: immutable input, task, boundary, provenance, and result data models.
- `pass2_handoff.py`: load/validate the exact saved Block Builder revision and source movie.
- `pass2_planner.py`: CUT block boundary tasks, KEEP barriers, and permitted envelopes.
- `pass2_frame_provider.py`: fast-seek, local decode, PTS preservation, and cache.
- `ffmpeg_scdet.py`: metadata parsing and source-frame-aware duplicate consolidation.
- `ffmpeg_scdet_runner.py`: FFprobe timing inspection and bounded, fast-seeking FFmpeg invocation.
- `pass2_vision.py`: three-image candidate classification and Python-owned iterative bracket refinement.
- `pass2_orchestrator.py`: scdet-first boundary resolution, lazy vision refinement, atomic manifest/block artifacts, resume recovery, and run summary.
- `pass2_cut_preview.py`: one normalized H.264/AAC-stereo MP4 made by concatenating the KEEP segments inside the padded outermost CUT interval.
- `pass2_kodi_edl.py`: minimal Kodi action-0 EDL formatting and safe same-basename export.
- `pass2_cli.py`: local command-line configuration and progress reporting.

The production orchestration and CLI entry point are now implemented. Review-clip generation,
review-interface integration, and EDL handoff remain downstream work.

## 12. Implementation sequence

1. **Contract and data models:** define immutable input identity, boundary task, search envelope, result schema, and status enums. Add fixtures for CUT/KEEP layouts and edge cases.
2. **Handoff and planner:** load exact saved revisions, validate identities, and prove KEEP barriers/search envelopes with unit tests.
3. **Boundary frame provider:** implement keyframe seeking, local decode, PTS validation, and cache instrumentation. Benchmark against known timestamps.
4. **FFmpeg hard-cut adapter:** invoke `scdet`, parse source-frame/PTS metadata, consolidate duplicate detections by source-frame gap while retaining the earliest frame, and test raw-to-consolidated provenance.
5. **Boundary decision engine:** accept suitable hard cuts directly; invoke iterative content refinement only when no suitable hard cut establishes the boundary; preserve conservative fallback.
6. **Durable orchestration:** implemented in `pass2_orchestrator.py`. Each block resolves its start and end independently; scdet runs first, and the vision refiner is constructed only when needed. Block artifacts are atomically written before the manifest is marked complete. Resume validates the exact input/configuration identity and adopts a compatible orphan artifact after a crash.
7. **CLI:** implemented as `aeyes-pass2`, with archive/revision, decoder, scdet, local Ollama model, and resume options.
8. **Review interface:** show the edited scene preview once and let the reviewer navigate among all resolved CUT blocks without splitting the Directed Scene into per-cut jobs.
9. **EDL handoff:** consume finalized Pass 2 intervals in a separate downstream step.


## 12.1 Running the integrated Pass 2 pipeline

Install the project in editable mode so the command entry point is registered:

```powershell
pip install -e .
```

Run a new Pass 2 job against a saved Block Builder revision:

```powershell
aeyes-pass2 `
  --archive "D:\Path\To\DirectedArchive" `
  --revision 1 `
  --run-id "pass2-alien-test" `
  --decoder d3d11va `
  --model "qwen3-vl:8b-instruct"
```

The run writes an archive-local directory at
`<archive>\review\pass2\<run-id>\`, containing `pass2-manifest.json`,
one immutable JSON artifact per CUT block under `blocks\`, and `run-summary.json`.
Each boundary records detector evidence, operational errors, whether a model request
actually occurred, the candidate evaluation ledger, resolved adjacent-frame bracket
when vision succeeds, and the exact fallback method when it does not.

Resume an interrupted run with the same run ID and compatible configuration:

```powershell
aeyes-pass2 `
  --archive "D:\Path\To\DirectedArchive" `
  --revision 1 `
  --run-id "pass2-alien-test" `
  --resume `
  --decoder d3d11va `
  --model "qwen3-vl:8b-instruct"
```

A completed block is never recomputed. If the process stops after atomically writing a
block artifact but before updating the manifest, resume validates the artifact's input
identity and adopts it instead of issuing more detector/model requests.

## 13. Initial test matrix

- First, middle, and last CUT blocks; no preceding/following KEEP; movie and analysis-range edges.
- One or multiple KEEP frames between CUT blocks; prove no search or final interval crosses a KEEP barrier.
- Start and end independently resolved by hard-cut detection, content refinement, or fallback.
- Suitable confirmed hard cut accepted without any model call or subsequent vision refinement.
- No suitable hard cut invokes vision refinement.
- Operational scdet failure emits a warning and still invokes vision refinement.
- A scdet failure followed by successful vision refinement is recorded as degraded-mode content refinement.
- A scdet failure followed by a failed or malformed single-candidate vision response uses the conservative fallback and preserves the detector/model failure records.
- Duplicate scdet detections within two source frames consolidate to one transition and retain the earliest frame even when a later detection has a higher score.
- Detections separated by more than the configured source-frame gap remain distinct.
- Every raw detection, score, PTS, and timestamp remains available after consolidation.
- Gradual transition, camera movement, flash, explosion, and lighting change do not automatically become hard cuts.
- Every vision request attaches exactly the original KEEP reference, original CUT reference, and one candidate; only the candidate is classified.
- The model response accepts only the exact `clear` or `flagged` classification and contains no confidence or explanation fields.
- Each candidate source frame is evaluated at most once; no vision retries occur.
- Candidate history records requested timestamps, actual PTS/time base, and classifications.
- Vision refinement stops only when adjacent source frames establish the transition, or uses the original Block Builder KEEP reference (or existing scene-range limit when no KEEP exists).
- Variable-frame-rate media and non-zero stream start times preserve actual PTS.
- Fast seek begins at a preceding keyframe and does not decode from movie start; instrumentation verifies bounded local decode work.
- Overlapping boundary tasks reuse cached frames.
- Changed source movie, changed revision payload, changed decision fingerprint, or incompatible configuration blocks resume.
- Crash after block artifact write but before manifest update is reconciled safely.
- One failed block does not discard completed block results.
- The edited preview uses padding from the first finalized CUT start and last finalized CUT end, removes all CUT intervals, retains intervening KEEP footage, preserves A/V synchronization, and never changes boundary timestamps.
- Edited preview generation can be retried from immutable block artifacts without rerunning boundary analysis.
- Kodi EDL export uses only finalized CUT intervals, writes no comments or metadata, and protects existing same-basename EDL files.

## 8.1 FFmpeg scdet calibration command

The repeatable Alien reference comparison is available as
`tools/calibrate_ffmpeg_scdet.py`. From the repository root on Windows:

```powershell
python tools/calibrate_ffmpeg_scdet.py `
  --movie "D:\\Temp Projects\\ALIEN\\Alien.mkv" `
  --reference tests/fixtures/hard-cut-reference.json `
  --start 4919 `
  --duration 62 `
  --threshold 2 `
  --threshold 3 `
  --threshold 5 `
  --tolerance 0.250 `
  --max-frame-gap 2 `
  --output "D:\\Temp Projects\\ALIEN\\scdet-calibration"
```

The command runs each threshold independently through the bounded FFmpeg adapter
and writes `scdet-calibration-report.json`. Matching is one-to-one: it first
maximizes the number of reference cuts matched within tolerance, then minimizes
the total absolute timestamp error. The 250 ms matching tolerance reflects the
approximately 250 ms spacing of the 4 fps human reference; it is calibration-only
and never shifts an accepted source boundary. The report keeps missed reference
cuts and unmatched candidates separate and identifies candidates near reviewed
false-positive annotations.

The included reference fixture records the 23 annotated cuts and five reviewed
false-positive timestamps for the Alien wall-pictures scene. These results
calibrate a short sample only; they do not establish a production-wide threshold.


## 14. Kodi EDL export

After all CUT blocks have finalized boundaries, Pass 2 writes a Kodi-compatible
MPlayer EDL beside the source movie. The filename is the movie basename with
`.edl` as its extension (for example, `Alien.mkv` produces `Alien.edl`).

The file contains only one three-field record per finalized CUT interval:

```text
01:22:00.040 01:22:04.044 0
01:22:05.379 01:22:10.884 0
```

- Action `0` is Kodi's Cut action.
- Both timestamps use readable `HH:MM:SS.sss` notation and the original movie timeline.
- No comments, headers, blank records, or metadata are written. This intentionally
  avoids comment handling because some Kodi installations do not tolerate it.
- Overlapping and adjacent half-open CUT intervals are merged before export.
- The EDL is generated only from finalized Pass 2 CUT boundaries; preview padding
  and temporary analysis ranges are never included.
- An existing same-basename EDL is protected. An identical existing AEyes output
  is accepted as an idempotent repeat; different existing content is left untouched
  and the EDL export status is recorded as failed. Use the standalone exporter with
  `--overwrite` only when replacement is intended.

A completed run can regenerate the EDL from its saved block artifacts without
rerunning scdet or vision:

```powershell
python tools\export_pass2_kodi_edl.py --run-directory "D:\Path\To\Pass2\Run"
```

Add `--overwrite` to deliberately replace an existing EDL. The source movie's
size and modification time are checked against the saved Pass 2 identity before
the utility exports.

AEyes stores boundaries as half-open intervals `[start, end)`, with the end
timestamp identifying the first source frame to retain. The current exporter
writes that exclusive end boundary directly at Kodi's millisecond precision.
Kodi's documentation explicitly describes inclusive endpoints for frame-number
entries but does not make the same endpoint rule clear for decimal timestamps;
validate the first EDL in the target Kodi installation before relying on
millisecond endpoint behavior. Do not change this conversion without a playback
test that confirms the exact boundary behavior.
