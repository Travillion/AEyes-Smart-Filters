# Windows requalification for native production workflows

The December 24 Windows production qualification passed by user report, including
project relocation and an interrupted Pass 1 resume. This procedure covers the
workflows changed afterward. Use a disposable copy of the qualified project or a
scratch project registered to the same read-only movie. Preserve the production
database and its assets. Run locally with the installed Ollama models and qualified
Intel FFmpeg build.

## Reported workstation results

- **PASS** for directed scenes, ownership, and preparation.
- **PASS** for matching explicit full source verification against the established
  digest and no routine full SHA-256 reads.
- **PASS** for DSA preparation populating the assets folder, Human Review and
  Block Builder reusing valid images, and regeneration restoring deleted images.
- **PASS** for moving the database and sibling assets together and for moving
  and relinking the assets independently through the dashboard.
- **PASS** for the default Kodi EDL and preview MP4 destinations.
- **PASS** for Pass 2 cancellation and resuming a cancelled Pass 2 run on the
  workstation, as reported by the user. Resume completed the requested
  workstation checks for this requalification.
- For the navigation and stop controls, confirm **Open human review** opens the
  editor directly. Save each form and check focus moves to **Prepare scene** or
  **Start analysis**. Stop a multi-image regeneration and verify saved images
  remain. Stop and resume a directed analysis and verify completed batches are
  skipped.

The remaining procedure documents repeatable checks. Individual workstation
results were not reported for the controlled decoder timing comparison, export
overwrite and output parity, the disposable source metadata-change check, or
the expanded Pass 1 matrix below.

## Capture the run

Record the branch SHA, Windows version, Python/PyAV and FFmpeg builds, GPU and
driver, media codec and time base, model names, and sampling settings. Save the
dashboard terminal log for cold preparation, warm preparation, and reopen.
Report PASS, FAIL, or SKIPPED for the checks below.

## Directed scenes, ownership and preparation

1. Open the scratch project. In **Movie**, confirm the active source and assets
   paths and the routine metadata policy. Save a scene with a fractional
   HH:MM:SS bound. Confirm its definition appears before preparing it.
2. Prepare the scene and cancel during indexing or extraction. Confirm the phase
   stops, the saved definition stays available, and preparation can resume without
   reentry. If a complete index was committed, record its decode ID and confirm
   that resume reuses it.
3. Close the dashboard after preparation, reopen, and prepare a second scene
   using software images and the default occurrence setting. Use a movie with
   a qualified hardware census. Confirm the log reports the previous hardware
   decode ID and no new whole-stream software index. Capture the image count,
   extraction duration, lossless normalization input duration and FFmpeg
   normalization duration. For a decoder-speed comparison, use the same source
   range and sampling schedule for both decoders.
4. Create an analysis run and confirm its parent scene stays expanded and the
   run is ready to start. Start it explicitly. While inference is active, open
   human review for a different completed scene. Refresh the dashboard and check
   that the running scene shows committed coverage and continues advancing.
   Trigger a duplicate Resume from another tab or CLI while the worker is active.
   Confirm only one worker submits the pinned batches.
5. On the scratch copy, stop the dashboard after committed assessment batches.
   Reopen and check that the operation is interrupted and the committed frame
   count remains visible. Resume and use request/checkpoint evidence to verify
   only unfinished batches are submitted. Separately cancel during a scratch
   analysis and check that any completed response checkpoint remains in SQLite.

## Assets, review and outputs

1. Confirm DSA preparation populated the assets folder with the selected JPEGs.
   Reopen review, run a second model assessment, and open Block Builder. Check
   that valid images are reused. Use **Delete frames** for one snapshot in the
   enlarged review view of a disposable project after checking that Conceal
   and Reveal leave the file intact. Reopen Review and Block Builder and
   confirm the same frame is missing in both, including saved revisions.
   Verify the unique JPEG was removed from assets. Use **Regenerate frames**
   in Block Builder with the default hardware option. Verify the image returns
   in both interfaces, including zoom. Repeat with deletion in Block Builder
   and software regeneration in Review. Confirm model outcomes, human decisions
   and saved revisions are unchanged.
2. Close the dashboard, move the database and sibling assets directory together,
   and reopen. Confirm the cached image and saved work both resolve. Then move
   the assets directory separately, refresh, and confirm **Movie** shows the
   missing path and offers **Relink assets folder**. Relink it, confirm that
   the notice clears, and reopen once more to confirm the relink persisted.
3. Save a Block Builder revision and start Pass 2. Observe block counts and the
   current phase while it runs. Confirm the result appears automatically. On a
   separate scratch run, cancel during the last block. An in-flight Ollama
   request may return before the run stops. Confirm the run shows cancelled,
   prior committed blocks remain, and no result appears for that run. Choose
   **Resume Pass 2** for that same run and confirm it processes only
   unfinished blocks before publishing the result.
4. Check that the Kodi EDL destination defaults to the registered movie directory
   and movie stem. Use a disposable movie directory or edit the destination.
   Place a test EDL at that path and decline replacement. Confirm its bytes are
   untouched. Accept replacement of the test file and verify the EDL covers
   the selected editorial result. Confirm the MP4 destination uses the assets
   root and scene name, and that exact JSON, Kodi EDL and the approximate preview
   remain consistent with D-017. Check the **Artifacts** section for saved products.
5. Run **Verify source in full** once and record whether it matched a prior digest
   or established one. Under the routine metadata policy, confirm the logs show
   no routine full SHA-256 reads across preparation, analysis, review, Block
   Builder and Pass 2. To test metadata changes, work with a disposable source
   copy. Change its modification timestamp, confirm processing requests explicit
   verification, and verify it in full against the registered digest before
   continuing.

## Limited Pass 1 checks

Create a short multi-window scan with a custom image bucket and follow-up reserve.
Check the effective plan and flagged-only JPEG retention in a fresh assets root.
Interrupt after one committed window, reopen and resume. Compare the stored plan,
occurrence decode ID and completed-window evidence across the interruption. Review
the findings and resolve one saved single-window revision through shared Pass 2.
In Pass 1 Human Review, keep or reject a finding within a group and across a
group boundary. Confirm the selection skips reviewed findings and stays on
the last finding when no later finding is unreviewed. Check that the frame
image and decision controls appear above the overview, and that the singular
snapshot actions affect the selected frame. Use **Build all** to generate the
missing qualifying snapshots. Use **Open Block Builder for window** to open
the selected finding’s window in the dashboard.

For a terminal CUT without a following KEEP, the native eligibility filter has
no KEEP bracket for an acceptable end-side shot, and vision has no KEEP
reference. An end-side detector may still run within the plan envelope. Check
that the executable fallback ends at the decoded successor of the final CUT, or
at verified EOF. With a single CUT and a start fallback already at that CUT,
this can produce a one-frame interval. The shared boundary contract does not
authorize expanding the editorial window for this check.
