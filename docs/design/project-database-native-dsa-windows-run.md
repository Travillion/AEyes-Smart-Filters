# Native DSA workstation qualification

**Status:** Pending physical Windows execution. This procedure qualifies the
native dashboard workflow. Earlier accepted Windows registrations, hardware
occurrence tests, legacy DSA and Pass 1 review checks carry forward.

## Prepare

Use the feature branch revision identified in the handoff, a normal Windows
account, a fresh test folder on local NTFS, FFmpeg and FFprobe on PATH, the
previously qualified Intel D3D11VA adapter, and a running local Ollama with a
vision model already installed. Prefer the existing representative local 4K
HDR10 HEVC MKV. Choose a short scene inside the movie with a known target and
visible KEEP content on both sides. Use a different path for every preview.
Keep the movie in place and keep all existing projects and outputs.

```powershell
python -m pip install -e .
ollama list
aeyes project create "NativeDSA.aeyes" --source "D:\Movies\Example.mkv" --full-source-hash
aeyes project open "NativeDSA.aeyes"
```

If you already created the fresh qualification project, open it directly.
Creation and the first D3D11VA scene can take time on a large movie. The
first scene records a source-level hardware occurrence census.

## Run from the dashboard

| Action | Expected outcome |
|---|---|
| In **Directed scenes**, choose **Define a database-native scene**. Enter the known bounds in seconds, one category, instructions and relevant exclusions. Select **d3d11va** and a suitable sampling rate. | The scene appears with its title and D3D11VA, with the verified source revision recorded in its details. |
| Expand it and choose **Create an analysis run**. Use a model from `ollama list`, the default local URL and a suitable batch size. Open the run and click **Start analysis**. | The run completes with all planned frames assessed. Incomplete runs show the assessed count and a resume action. |
| Choose **Open human review** and follow **Continue to review**. Pick a frame, save a human decision, correct it, then withdraw it. Save the final decisions you want for the cut. | Corrected decisions replace the effective value and withdrawal reveals the original model verdict. The original verdict and prior decisions remain in project evidence. Frames display using the qualified acquisition route. |
| Open **Block Builder** in review. Set a short CUT span for the known target and retain a KEEP on both sides. Save the revision. From the saved revision run **Pass 2**. Use the installed vision model and local URL. | The revision remains visible with the saved choices. Pass 2 completes with every CUT block checkpointed. If the detector cannot establish a boundary, the shared resolver may use vision or a conservative fallback. |
| Refresh the dashboard and expand the matching result in **Pass 2 results**. Download **Exact interval JSON** and **Kodi EDL**. Choose **Render approximate preview** and supply a new MP4 destination. | Exact JSON shows integer source ticks on the verified stream and half-open boundaries. An effective KEEP lies outside each cut, including a KEEP at the exclusive end. Kodi EDL renders the same intended intervals at millisecond precision. The approximate MP4 plays with the intended section removed. |
| Close the browser tabs and stop the project server. Copy only `NativeDSA.aeyes` into a new empty folder and open that database with `aeyes project open`. Review the scene, completed analysis, saved revision and Pass 2 result. Use a new output location and download/render again. | The same decisions, revision and exact cut intent are available. The copy continues to use the original verified movie in place. Keep the original project and exports. The copy needs no legacy directories, archive JPEGs, manifests or exported files. |
| If practical, create a second short D3D11VA scene in the same project. Compare the `decode_id` shown in the two scene details. | The scenes reuse the same occurrence evidence on the same verified stream and FFmpeg build. Their review scopes are independent. |

Save and inspect the primary result before trying a second scene. Test normal
completion on the workstation. Automated coverage exercises interruption,
resume, mismatched images and fallback behavior.

## Consolidated report

Record the branch commit, Windows release, Intel adapter and driver, FFmpeg
version, Ollama model tag, movie codec/resolution/HDR, scene duration and
sampling rate. Keep movie names, paths, exported evidence and media local.

| Check | Automated coverage | Physical result |
|---|---|---|
| Native scene, assessment and review | Generated media, local Ollama stub, independent scopes and append-only review | Pending |
| Hardware acquisition and census reuse in native Pass 2 | Simulated D3D11VA route with distinct image bytes, reused census and real software boundary processing | Pending |
| Saved revision, CUT/KEEP, exact successor and exports | Native checkpoint resume, software/legacy parity, hardware census cross-check and D-017 exports | Pending |
| Reopen and rederive outputs | Database/source-only replay, historical revisions and preview decode | Pending |

Report each physical row as PASS, FAIL or SKIPPED with one observation. For a
failure, include the displayed message and the last completed step. A short
report can include the cut and KEEP tick values and the EDL times without
including private frames or movie paths.

## Measure indexing and resume in the same session

Run project creation and the dashboard from PowerShell with output captured
locally. Use the same fresh database and the same 4K HDR HEVC source as above.

```powershell
aeyes project create "NativeDSA.aeyes" --source "D:\Movies\Example.mkv" --full-source-hash 2>&1 |
    Tee-Object -FilePath "native-create-timing.log"
aeyes project open "NativeDSA.aeyes" 2>&1 |
    Tee-Object -FilePath "native-dashboard-timing.log"
```

1. Create the first short DSA scene with D3D11VA images and matching indexing.
   Record the cold packet metadata, decoded occurrence indexing, index save,
   SHA-256 and scene extraction phases separately. Confirm that
   **Occurrence indexes** lists the verified stream as eligible for reuse.
2. Create the second short scene later in the same movie with software images
   and **Intel D3D11VA** occurrence indexing. Record index lookup/validation,
   SHA-256 and extraction times. Confirm both scenes show the same decode ID.
   Repeat one scene or start a second model run after restarting the dashboard.
   Expect no packet census or full decode. Continue the first scene's review,
   saved revision and Pass 2 checks above. Verify one regenerated JPEG for the
   software-image scene against its submitted digest.
3. In the same project, plan a short native Pass 1 range with more than one
   window, software images and **Intel D3D11VA** occurrence indexing. Run it
   until at least one window is committed. For this scratch project, stop
   the dashboard process while a later window is underway, reopen the same
   database, then choose **Resume Pass 1**. Record the remaining count,
   SHA-256, index validation, frame extraction and model time. Expect the
   same index and zero full-stream decodes. Confirm completed windows retain
   their assessments and are skipped. If the scan finishes before interruption,
   record that and repeat with a longer scratch range.
4. Review the Pass 1 observations, correct and withdraw a decision, and use
   one completed window to save an editorial revision with explicit CUT and
   KEEP decisions. Run shared Pass 2 with an explicit vision target. Download
   the exact JSON and Kodi EDL. Verify the successor at the exclusive end and
   render an approximate preview to a new path. Reopen to confirm the saved
   result is still available. Leave the source, test projects and evidence in place.
5. If hardware qualification fails, record the exact error and phase. For
   an explicit software comparison use a separate scratch project, only if
   you can let the full decode finish. Keep the cold software measurement
   separate from reuse results.

For each case, record the phase durations and total elapsed time before the
first inference, the number of full SHA-256 passes, the decoded frame count
if a census ran, whether an existing index was reused, and windows completed
before and after resume. Record whether the file was local, external or
network-backed and whether it had recently been read. Share timings and
anonymized provenance only. The project dashboard shows active elapsed and
progress, and the console log retains completed phase durations.
