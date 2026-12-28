# Pass 1 review interface

Press **F** to flag the active finding, **C** to clear it, **R** to withdraw
its human review, and **V** to toggle its snapshot. Flag and Clear save the
current note and category correction and advance to the next unreviewed
finding when available. Review remains scoped to the selected observation.

## Purpose

Provide a local, movie-wide human review workflow for completed Pass 1 runs. The reviewer triages model-generated frame observations before those observations are handed to Pass 2.

The review interface does not run inference, change Pass 1 artifacts, consolidate scenes, refine temporal boundaries, or generate EDL files.

## User workflow

1. Open a completed or partially completed Pass 1 run by selecting its run directory.
2. Review the eligible observations in movie-timestamp order.
3. Inspect the observation's model assessment, category, explanation, source window, and model provenance. Use the visibility controls to conceal or reveal the current snapshot and group previews.
4. Record one review outcome:
   - `keep`: a human has verified the finding. Pass 2 must preserve it and may refine its boundaries, but must not disqualify it.
   - `reject`: a human has disqualified the finding. Exclude it from Pass 2.
   - no decision: the observation remains unreviewed and follows normal model-driven Pass 2 analysis; Pass 2 may confirm or disqualify it.
5. Optionally add a reviewer note and correct the category when the model's category is wrong.
6. Reopen the run later; saved review decisions and progress are restored. A saved finding shows its human classification. **Reset review** returns it to the unreviewed state.

## Review unit and scope

The first version reviews individual frame-level observations, not scenes. A frame observation is the stable unit already represented by `FrameObservation.observation_id` in the immutable window artifact.

Only `qualifying` and `suspicious` observations enter the initial review queue. `clear` and `context_only` assessments remain available in the source artifacts but are not review tasks.

This is intentionally a triage queue, not temporal scene consolidation. Findings in the same category are grouped for review navigation only when they belong to consecutive analyzed target frames. Any intervening analyzed target frame without that category assessment splits the group, even when the timestamp gap is small. Target-frame identity is deduplicated across overlapping windows using source PTS/time-base metadata; missing window indices also split groups. A group is not a scene, and no temporal boundaries or EDL markers are inferred from it.

## Existing data sources

The run directory is the source of truth:

- `run-manifest.json`: run identity, movie identity, run status, expected windows, and completed-window artifact paths.
- Immutable `window-*.json` artifacts: canonical frame observations, exact decimal timestamps, model reasoning, category, source PTS/time base, and complete model interactions.
- `cutsheet/manifest.json` and `cutsheet/frames/`: optional cached evidence images and per-frame assessment details.

The review reader must trust only completed windows recorded in the run manifest. It must validate artifact identity and window bounds using the existing artifact reader. Missing cutsheet images must not make an otherwise valid observation disappear; show the observation and its metadata with an explicit evidence-unavailable state.

The cutsheet is an evidence cache, not a review database. The existing cutsheet HTML is a read-only artifact and will not be extended to own review state.

## Review decision persistence

Human decisions are stored separately under:

```text
<run-directory>/
  review/
    decisions.json
```

The decision file is versioned and identifies the Pass 1 run. Explicit decisions are keyed by stable observation ID and include either `keep` or `reject`, a reviewed/updated timestamp, optional reviewer note, and optional corrected category. An observation without an entry is unreviewed; do not persist `pending` or `uncertain` as decision values.

Writes must be atomic (temporary file, flush, replace). Updating a decision must never rewrite a window artifact, cutsheet, run manifest, or model response. The reader must reject decisions for unknown observation IDs and mismatched run IDs rather than silently applying them to another run.

The decision file is append/update state for the review workflow, not a new analysis artifact. Re-reviewing an item replaces only that item's human decision record and preserves its original model evidence.

## Pass 2 decision contract

Human review is optional. Pass 2 must also support runs with no review decision file and partially reviewed runs.

For each Pass 1 observation:

- `keep` means a human verified that the finding exists. Pass 2 must preserve the finding and its human-accepted category (including an explicit corrected category, if supplied). Pass 2 may refine the temporal boundaries and consolidate it with related observations, but may not silently disqualify it.
- `reject` means a human disqualified the finding. Pass 2 must exclude that observation from analysis.
- No decision record means the observation is unreviewed. Pass 2 applies its normal model-driven verification and may confirm or disqualify it.

The absence of a decision is not approval, rejection, or a persisted third outcome. This contract allows fully automated, partially reviewed, and fully reviewed runs to use the same Pass 2 pipeline.

## Interface approach

Use a small local browser interface served by Python's standard library; do not add a heavyweight web framework or external service. Bind only to loopback by default. The interface is generated from the selected run directory and reads evidence images from that run.

The movie-wide queue is sorted by exact movie timestamp and supports filtering by review outcome and category. Findings in the same category form a navigation group only when their analyzed target frames are consecutive. A missing analyzed target frame, a gap in completed window indices, a category change, or a rejected finding splits the sequence. Duplicate physical frames from overlapping windows share one sequence position. Rejected findings remain available through the Rejected filter so their decisions can be cleared.

Selecting a group opens its first frame and displays a Frame overview directly below the snapshot. The overview lists every active finding in that group with its movie timestamp, frame and window identifiers, category, assessment, decision state, and complete original model explanation. The explanation is displayed verbatim, not summarized or regenerated. Selecting an overview row opens that individual finding and its snapshot. The overview remains available when snapshots are hidden, missing, or still being built. The selected group also has evidence-cache controls: Build missing queues absent snapshots for that group; Delete snapshots removes cached images referenced only by that group and preserves any image shared with an observation outside the group; Show snapshots and Hide snapshots toggle the group's inline evidence previews. These actions do not alter findings or review decisions.

Group-level Keep and Reject actions apply only to currently unreviewed findings in the group. Existing individual decisions are preserved. Each action is persisted through the ordinary finding-level decision record; groups do not create synthetic finding IDs or replace individual review history. An individual decision can still be changed or cleared independently. Rejecting findings may split or remove the current group as the active queue refreshes. These groups are for review convenience only and do not represent consolidated scenes.

Individual review actions and notes are saved to the separate decision file. The reviewer can clear a decision, removing its record so the observation returns to normal model-driven Pass 2 handling.

Context clips are not generated automatically. A later on-demand clip feature may use the original local movie and the recorded timestamps; browser playback of the source MKV/HEVC is not assumed.

## Launching the interface

After installing the project in its virtual environment, launch a review session from PowerShell with:

```powershell
aeyes-review "E:\Movies\Example\aeyes-pass1\pass1-YYYYMMDDTHHMMSSZ"
```

Pass the path to the run directory itself (the directory containing `run-manifest.json`). The command starts a temporary HTTP server bound to `127.0.0.1`, opens the browser, and prints the local URL. Keep the terminal open while reviewing; press Ctrl+C there to stop the server. Decisions are saved under the run's `review\decisions.json` and are restored when the same command is run again.

The server uses only the Python standard library for HTTP, listens on an ephemeral local port, and requires a random per-session token for page and API access. It does not expose a network-facing service. The interface does not attempt to play the source MKV; it displays cached evidence images when present. Snapshots are hidden by default. If an image is missing but its cutsheet manifest entry remains, the reviewer can rebuild it on demand from the original movie. Reconstruction verifies the movie file size and modification time against the run manifest, then checks the extracted frame's exact timestamp, PTS, and time base before atomically restoring the PNG. It does not rerun inference or modify Pass 1 artifacts or review decisions. If the cutsheet manifest entry itself is missing, individual reconstruction is not currently available.

## Non-goals

- No EDL generation or export.
- No Pass 2 analysis or temporal refinement.
- No automatic merging of nearby observations into scenes; category groups are navigation-only.
- No automatic creation of contextual video clips.
- No mutation or deletion of immutable Pass 1 artifacts.
- No cloud upload or remote review service.

## Implementation sequence

1. Add a validated review-domain reader that loads completed artifacts and joins them to optional cutsheet evidence.
2. Add a versioned, atomic binary review-decision store with tests for identity, unknown IDs, updates, and interrupted writes.
3. Add the loopback-only review server and browser UI with timestamp ordering, filters, evidence display, and the two explicit review outcomes (`keep` and `reject`), with unreviewed represented by no decision record.
4. Add the `aeyes-review` CLI entry point and document how to launch/reopen a review session.
5. Test against synthetic runs and an existing short local Pass 1 run before relying on the interface for a feature-length movie.

## Pass 1 v3 integration

The same review command also supports v3 movie runs. The v3 run manifest is
recognized by its persisted `selection_window_plan`, and only windows marked
`completed` are read. Each completed artifact is validated against its
manifest window identity before its assessments enter the queue.

The v3 review unit is one category assessment for one target frame. A frame
assessed under multiple categories therefore produces separate review items,
each with its own stable finding ID and decision. Because v3 frame IDs are
request-local and restart in each window, the stable review decision key
includes the manifest window index, frame ID, and category:
`v3:<window-index>:<frame-id>:<category>`. Context-only frames never enter the
queue.

V3 window artifacts do not include a cutsheet image cache. The interface can
rebuild a requested snapshot on demand under `review/evidence/`. The frame overview has its own scroll area; previous/next controls beside the snapshot navigate within the selected group and keep the active frame's explanation in view. Reconstruction
uses the original local movie and verifies its recorded file identity, exact
timestamp, PTS, time base, and dimensions before writing the image. It does not
rerun inference or modify the immutable window artifact.

A v3 review session may be opened while the movie run is still active. The
server reloads the manifest when it changes and incrementally adds newly
completed windows; the browser refreshes the queue every five seconds. Pending,
failed, or interrupted windows are not treated as completed and do not expose
partial artifacts. The review server remains loopback-only and does not
participate in inference.


## V3 evidence snapshot lifecycle

When a v3 review session opens, the server automatically queues snapshots for
all flagged target-frame findings. Newly completed windows discovered during
the five-second manifest refresh are queued as well. Snapshot generation runs
in a background worker so the review page remains responsive. The worker
deduplicates by evidence path, batches timestamps in ascending movie order, and
extracts each unique source timestamp once. Existing cache files are reused.
Extraction progress is reported after each timestamp is validated and its
snapshot files are atomically written, rather than only after the whole batch
finishes. The interface reports completed/ready, queued, building, and failed
counts, the current batch position and movie timestamp, worker liveness/state,
time since the last progress update, and the most recent worker error. If a
batch fails partway through, already-written snapshots remain completed and
only missing snapshots are marked failed. The Build all action queues only
missing snapshots and can retry failed builds.

Snapshots are stored only under `review/evidence/`. Delete all removes
cached PNGs only when every finding that references the image has an explicit
`reject` decision. A kept or unreviewed finding retains the shared image,
including when another category's finding for the same frame was rejected.
The action never changes findings or review decisions. It does not modify the
run manifest or immutable window artifacts. Deletion is serialized with
snapshot generation so queued work cannot recreate files after the delete
operation completes. The original movie identity and per-frame timestamp, PTS,
time base, and dimensions are still verified before a reconstructed image is
written.

An evidence image is a shared resource, not owned by one category assessment.
Multiple category findings for the same frame reference the same cache path.
When another category finding that references the image is still unreviewed or
kept, the snapshot view identifies that other category and explains that the
image is retained because another finding still references it. A rejected
finding does not by itself keep a shared image alive. Category groups do not own evidence files. Snapshot visibility and the existing
bulk build/delete controls continue to operate on the shared evidence cache
using the same reference rule across the entire v3 review run. A group-level
decision does not delete or rebuild snapshots; evidence management remains
independent of review decisions.

Show all and Hide all control snapshot visibility in the current review list
and selected item only. They do not change findings, decisions, or evidence
files. Individual snapshot visibility remains available independently.
