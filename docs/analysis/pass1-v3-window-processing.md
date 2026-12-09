# Pass 1 v3 Window Processing Foundation

## Scope

This milestone establishes budget-driven planning and an isolated, single-window
v3 processor. It does not replace the production v2 movie orchestrator. The v2
runtime remains unchanged until v3 movie orchestration and end-to-end validation
are complete.

## Initial image budget and window sizing

The initial model request is limited to 12 scheduled images. The four additional
images remain reserved for a later follow-up request and do not increase the
initial window size. The total initial-plus-follow-up allowance is therefore 16,
but only 12 images are attached to the initial assessment.

The default trailing-context policy is:

- 20% of the primary ownership duration;
- capped at 3 seconds;
- counted against the same 12-image initial-request budget.

For selection interval Δ and initial budget B=12, the planner chooses the
largest primary duration P satisfying:

    P + min(0.2P, 3) <= BΔ

The analysis duration is the primary duration plus overlap. The exact global
selection cadence remains anchored to the movie timeline and is never restarted
at window boundaries.

Selection timestamps remain rational values. The existing video timeline uses
Decimal boundaries, so derived boundaries are conservatively rounded down to
nanosecond precision. This can make a window fractionally shorter than its
theoretical maximum, but cannot cause it to exceed the initial image budget.

## Persisted plan

The run manifest's configuration snapshot should include a
selection_window_plan record produced by serialize_pass1_window_plan. The record stores:

- the versioned selection schedule and window configuration;
- the 12-image budget and overlap policy;
- every planned window's analysis and primary ownership boundaries;
- the global selection indexes and exact rational target timestamps assigned
  to each primary region.

restore_pass1_window_plan reconstructs the immutable plan from this record
and validates the saved window records against the schedule and budget policy.
It does not inspect or decode the movie. Each configuration revision should
retain its own plan record so future mid-run setting changes can append a new
immutable planning segment without rewriting completed work.

The explicit window records are intentionally small metadata. No decoded image
pixels are stored in the plan.

## Single-window processing

Pass1V3WindowProcessor owns one planned window lifecycle:

1. Build a local extraction schedule from the saved global selection indexes.
2. Decode only that window's analysis range.
3. Restore global selection indexes on the decoded frames.
4. Classify primary-owned frames and trailing context using the planned
   ownership boundary.
5. Submit the initial request to the v3 analyzer.
6. Strictly validate the response and resolve frame IDs against that exact
   request manifest.
7. Persist the immutable v3 window artifact.

A planned window with no primary target selections is skipped without model
inference. The processor and current v3 analyzer adapter both enforce the 12-image
initial-request budget. The four follow-up images are reserved for a separate
request and are not attached to the initial window.

The processor does not yet implement the independent malformed-response retry.
Attempt-history persistence must be extended before that retry is added, so
both raw responses and their validation diagnostics remain durable.

## Resume performance

The current v2 D3D11VA path performs a metadata-only pass over the full
remaining analysis range before selective image transfer begins. That means
inference cannot start until the prepass finishes.

The v3 window processor deliberately avoids that architecture. It extracts one
planned window at a time. The decoder can seek to the window's start, produce
its bounded set of images, and then hand the window to the model. On resume, the
orchestrator can load the saved plan, reconcile completed artifacts, identify
the next unfinished window, and start extraction there.

This first implementation accepts repeated decoding of shared overlap frames
between adjacent windows. Reusing cached overlap images or batching multiple
windows is a later optimization, to be guided by local measurements. A durable
cache of all sampled images is not part of this milestone.

## Future-compatible planning

The manifest should continue to treat configuration revisions as immutable
planning segments. Each segment owns its own selection schedule, budget policy,
window plan, and window records. This supports a future settings change at a
safe ownership boundary without altering completed artifacts.

The same plan/processor abstractions should eventually accept a scan scope
containing multiple requested time ranges and optional category filters. Full
movie scanning remains the primary workflow; targeted scans should reuse the
same extraction, window processing, evidence validation, and artifact
persistence rather than introduce a separate pipeline.

For targeted scans, requested categories should guide what the model looks for,
not restrict the artifact schema from representing other observations. The
policy for retaining or suppressing out-of-scope observations can be decided
when that feature is implemented.


## Sequential movie orchestration

`run_pass1_v3_movie` coordinates the saved plan and single-window processor
without changing the v2 movie orchestrator.

For a new run, it validates that the processor, movie identity, processing
metadata, output directory, and plan agree, then creates the movie manifest
before processing any window. It processes only plan entries with primary
selection targets, in manifest order. Each window attempt is durably started
before decoding; the processor publishes its immutable artifact; and the
manifest marks the window complete only after validating that artifact. The
movie run is marked completed only after every active window is complete.

On resume, the manifest's serialized plan is authoritative. The caller may omit
the plan; if supplied, it must exactly match the saved plan. Movie identity,
processing metadata, configuration, and window layout must remain unchanged in
this initial orchestration version. The manifest is reconciled against canonical
artifacts before pending work is selected, so an artifact published just before
a process interruption can recover the corresponding window without repeating
inference. Completed windows are skipped and attempt history is retained.

The progress callback runs only after a window's completion is durable and
receives completed count, total active windows, manifest window index, and the
window result. The result reports only windows processed during the current
invocation, along with the number already completed before this invocation.

This milestone intentionally remains sequential. It does not add automatic
retries, parallel processing, overlap-frame caching, flexible configuration
revisions, cutsheet generation, review-interface integration, or EDL output.
Those remain separate follow-up decisions. The v2 production path remains
untouched until the v3 path has local end-to-end validation.


## Pass 1 v3 command-line entry point

The v3 movie runner is available separately from the existing v2 command:

The default Ollama model is `gemma4:12b`. Override it with `--model` when testing
an alternative, such as `qwen3-vl:8b-instruct`.

```powershell
python tools/run_movie_pass1_v3.py `
  --media "E:\Movies\Example\Example.mkv" `
  --model gemma4:12b `
  --selection-rate 1:1 `
  --decoder d3d11va `
  --start 0 `
  --end 120
```

Selection frequency is a rational `frames:seconds` ratio anchored to movie
time zero. For example, `1:1` requests one target per second and `2:1`
requests two targets per second. Window duration and trailing overlap are
derived from the persisted initial-image budget and overlap policy; callers do
not choose window duration independently.

The default initial-image budget is 12. It may be lowered with
`--initial-image-budget`, but cannot exceed the v3 analyzer's 12-image limit.
The default selection frequency is `1:1`; the default decoder is `d3d11va`.
At startup, the CLI prints the planner-derived analysis-window duration,
trailing overlap, and primary ownership duration alongside the selection rate,
image budget, and decoder. These values come directly from the persisted
window plan rather than being independently recalculated for display.
All analysis and frame processing remain local through the local Ollama
endpoint.

The run directory defaults to
`<movie directory>/aeyes-pass1/<run-id>`. Resume using the same media path and
run directory:

```powershell
python tools/run_movie_pass1_v3.py `
  --media "E:\Movies\Example\Example.mkv" `
  --output "E:\Movies\Example\aeyes-pass1\pass1-v3-..." `
  --resume
```

The saved manifest supplies the original model, selection plan, image budget,
decoder, range, and processing metadata. Explicitly supplied analysis settings
must match the saved run. The Ollama URL and request timeout remain operational
connection settings and may be adjusted when resuming. If the manifest already
marks the run as `completed`, `--resume` reports the completed summary and
exits successfully without contacting Ollama or invoking the orchestrator.
Interrupted, failed, and running runs continue through the normal resume path.
This CLI is an isolated v3 entry point; `tools/run_movie_pass1.py` and the v2
production workflow are unchanged.
