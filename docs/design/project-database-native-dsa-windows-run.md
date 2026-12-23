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
