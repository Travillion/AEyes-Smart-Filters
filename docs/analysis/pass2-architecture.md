# Pass 2 architecture

**Status:** Design proposal  
**Scope:** Architecture and behavioral contract for temporal boundary refinement after Directed Scene Review and Block Builder. This document does not implement the runtime.

## 1. Purpose

Pass 2 converts an immutable Block Builder revision into precise, reviewable cut intervals. It refines the temporal boundaries of editorial CUT blocks without changing Pass 1 content assessments, human content decisions, or Block Builder CUT/KEEP decisions.

Pass 2 is local-only. The source movie and all derived artifacts remain on the user's machine; only selected image evidence is sent to the configured local Ollama model when model refinement is needed.

The final deliverables are:

- A durable, resumable Pass 2 run with a refined interval for every CUT block.
- Boundary provenance and evidence sufficient to audit every decision.
- A contextual review clip for every finalized cut, containing approximately five seconds before and after the proposed cut.
- A result suitable for downstream EDL generation (EDL generation itself remains a separate downstream concern).

## 2. Invariants

1. **Block Builder is authoritative for editorial intent.** Pass 2 consumes one exact saved revision. It never edits that revision.
2. **Content and editorial decisions remain separate.** Pass 2 does not rewrite model classifications, human review decisions, or CUT/KEEP statuses.
3. **KEEP is an absolute barrier.** A boundary search must not cross or include an established KEEP frame. Separate CUT blocks separated by KEEP remain separate.
4. **Refine each CUT block independently.** Start and end boundaries are separate tasks and may use different methods.
5. **Prefer deterministic evidence.** A sufficiently reliable Python shot-boundary result is accepted without a vision-model call. Vision refinement is used only when shot analysis cannot establish the boundary.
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

## 6. Shot analysis before vision inference

Run shot analysis locally before calling the vision model.

The initial implementation should use deterministic computer-vision signals (for example, frame-difference, histogram, and structural-similarity features) over a short sequence around the candidate boundary. Do not classify a shot transition from one large pairwise difference alone.

A high-confidence shot transition requires temporal evidence that distinguishes a real edit from motion, flashes, explosions, or lighting changes. The detector should examine multiple frames on both sides and assess within-shot consistency. A local PySceneDetect integration may be evaluated, but the first implementation should keep the detector interface small and testable.

The initial prototype lives in `aeyes.analysis.shot_detection`. It compares adjacent frames using normalized RGB pixel difference, per-channel histogram distance, and a global structural-similarity change measure. It identifies the candidate pair from the first decoded frame at or after the requested candidate timestamp, then checks median within-shot change on both sides. A transition is returned only when the cross-boundary score is strong and clearly isolated from changes within both adjacent shots. Low change is reported as no transition; unstable or insufficient context is ambiguous.

The prototype's weights and thresholds are provisional engineering defaults, not calibrated production thresholds. They must be evaluated against representative directed-scene footage, including hard cuts, camera motion, flashes, explosions, and lighting changes, before the result is allowed to bypass vision refinement in production. The detector consumes actual decoded frame timestamps and returns the actual timestamp of the first frame after an accepted transition. It does not infer content, duration, or editorial intent.

Decision behavior:

- At a CUT block's start, if a high-confidence transition identifies the beginning of the CUT shot, accept the first source frame of that shot as the cut start.
- At a CUT block's end, if a high-confidence transition identifies the beginning of the following KEEP shot, use that shot's first source frame as the exclusive cut end.
- A shot boundary is accepted only if it lies inside the task's permitted envelope and respects the KEEP barrier.
- If shot analysis is high-confidence, do not send that boundary to the vision model.
- If shot analysis is absent or ambiguous, continue to iterative content refinement.

Shot analysis provides boundary evidence only. It does not classify objectionable content and cannot alter CUT/KEEP decisions.

## 7. Iterative content refinement

Use the existing local vision model only for boundaries not established by shot analysis.

Refinement is localized and bracket-based:

1. Start from the nearest known CUT evidence and the permitted KEEP/analysis boundary.
2. Sample frames outward around the candidate transition.
3. Increase temporal density progressively, narrowing the interval between the last objectionable frame and the first cleared frame.
4. Each newly sampled frame is independently classified by the model under the relevant content definitions. The model does not author timestamps or workflow decisions.
5. Python resolves model frame IDs to actual decoded PTS and maintains the bracket.
6. Stop when the immediately adjacent source frames are established: the last objectionable frame and the next cleared frame (or the first excluded KEEP frame), for an end boundary; the last cleared/KEEP frame and the first objectionable frame, for a start boundary.

The earlier exploratory density ladder (for example 125 ms, 62.5 ms, 31.25 ms, 15.625 ms, 7.8125 ms, and 3.90625 ms) is a possible sampling schedule, not a promise of boundary precision. The true stopping condition is adjacent source frames, using the movie's actual frame cadence and PTS. Avoid repeatedly sampling a timestamp that resolves to a frame already in the evidence ledger.

If the model cannot establish a boundary within the permitted envelope or configured refinement budget, use the KEEP boundary (or movie/analysis-range boundary when no KEEP exists) as the conservative fallback. Mark the boundary as `defaulted_to_keep` or `defaulted_to_range_limit`; do not raise a run-level error.

Start and end results are independent. A start may be shot-aligned while the end is content-refined, for example.

## 8. Boundary result and provenance

Persist a structured result for every block, including:

- Block ID and source CUT frame keys.
- Exact input revision number and revision-payload hash.
- Archive ID, source run ID, scene ID, source movie identity, and decision fingerprint.
- Permitted start/end search envelopes and neighboring KEEP barriers.
- Final half-open cut interval with source PTS/time-base evidence for each boundary.
- Per-boundary method: `shot_aligned`, `content_refined`, `defaulted_to_keep`, or `defaulted_to_range_limit`.
- Shot detector signals, threshold/configuration version, and relevant frame references where applicable.
- Vision model ID, prompt/schema versions, requested sample timestamps, actual frame PTS, validated classifications, and attempt history where applicable.
- Refinement rounds, termination reason, and whether either boundary used a fallback.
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

## 10. Contextual review clips

After a block's final boundaries are fixed, generate a local review clip containing:

- Approximately five seconds before the final cut start.
- The complete proposed cut interval.
- Approximately five seconds after the final cut end.

Clamp only to the actual movie start/end, not to the narrower directed-analysis range, so the reviewer can see context outside the selected analysis interval when available.

Preserve audio/video synchronization. Clip generation is downstream of boundary finalization and cannot modify the boundary result. Persist clip start/end source timestamps, output path, encoding/copy mode, and generation status. Clip-generation failure should be recoverable independently and must not invalidate the finalized boundary.

The review interface should play the clip alongside the proposed cut interval and visually identify the cut start/end. Codec/container strategy (stream copy versus re-encode) should be selected during implementation after testing frame-accurate seeking and boundary behavior on representative MKV/MP4 sources.

## 11. Suggested module boundaries

Names are provisional; keep modules cohesive and avoid one large Pass 2 orchestrator.

- `pass2_models.py`: immutable input, task, boundary, provenance, and result data models.
- `pass2_handoff.py`: load/validate the exact saved Block Builder revision and source movie.
- `pass2_planner.py`: CUT block boundary tasks, KEEP barriers, and permitted envelopes.
- `boundary_frame_provider.py`: fast-seek, local decode, PTS preservation, and cache.
- `shot_detection.py`: CPU shot-boundary evidence and deterministic decision thresholds.
- `boundary_refinement.py`: iterative vision requests and Python-owned bracket refinement.
- `pass2_artifacts.py`: atomic manifest, per-block artifacts, summary, and resume validation.
- `review_clip_writer.py`: contextual review clip generation after boundaries are finalized.
- `pass2_orchestrator.py`: run lifecycle, task scheduling, retries, and progress.

CLI and review-interface integration should follow once these core contracts are tested.

## 12. Implementation sequence

1. **Contract and data models:** define immutable input identity, boundary task, search envelope, result schema, and status enums. Add fixtures for CUT/KEEP layouts and edge cases.
2. **Handoff and planner:** load exact saved revisions, validate identities, and prove KEEP barriers/search envelopes with unit tests.
3. **Boundary frame provider:** implement keyframe seeking, local decode, PTS validation, and cache instrumentation. Benchmark against known timestamps.
4. **Shot-analysis prototype:** compare paired/multi-frame regions on the directed-scene archive; measure false shot boundaries and missed transitions before setting acceptance thresholds.
5. **Boundary decision engine:** integrate high-confidence shot alignment, then iterative content refinement and conservative fallback.
6. **Durable orchestration:** manifest, immutable per-block artifacts, recovery, and summary.
7. **Review clips and interface:** generate five-second-context clips and add playback/markers to review UI.
8. **EDL handoff:** consume finalized Pass 2 intervals in a separate downstream step.

## 13. Initial test matrix

- First, middle, and last CUT blocks; no preceding/following KEEP; movie and analysis-range edges.
- One or multiple KEEP frames between CUT blocks; prove no search or final interval crosses a KEEP barrier.
- Start and end independently resolved by shot analysis, content refinement, or fallback.
- High-confidence hard cut accepted without any model call.
- Gradual transition, camera movement, flash, explosion, and lighting change do not automatically become hard cuts.
- Ambiguous shot result invokes vision refinement.
- Vision refinement stops only when adjacent source frames establish the transition, or uses the conservative fallback.
- Variable-frame-rate media and non-zero stream start times preserve actual PTS.
- Fast seek begins at a preceding keyframe and does not decode from movie start; instrumentation verifies bounded local decode work.
- Overlapping boundary tasks reuse cached frames.
- Changed source movie, changed revision payload, changed decision fingerprint, or incompatible configuration blocks resume.
- Crash after block artifact write but before manifest update is reconciled safely.
- One failed block does not discard completed block results.
- Review clips contain the full cut plus available five-second context, preserve A/V synchronization, and never change boundary timestamps.
- Clip generation can be retried without rerunning boundary analysis.
