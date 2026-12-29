# AEyes projects on Windows

## Install or upgrade

Use 64-bit Python 3.12 or later, FFmpeg and FFprobe on PATH, and Ollama with the
local model you plan to use. For D3D11VA use the FFmpeg build and driver
already qualified on your workstation. Run these commands in PowerShell
from the AEyes checkout at the intended revision. Use the virtual
environment's executable directly if PowerShell blocks activation.

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install .
.\.venv\Scripts\aeyes.exe --help
ffmpeg -version
ffprobe -version
ollama list
```

Before upgrading, back up your projects and close AEyes, including any review
or worker sessions. Use the old version's backup workflow if available. With
older versions, shut down all writers first and check for pending SQLite
journals. If sidecars remain, reopen and close cleanly before taking a plain
file copy, or use SQLite's online backup command. Keep your qualified media
tools and local models if you need to resume work with pinned settings. Rerun
`python.exe -m pip install .` through the same virtual environment after
updating the checkout. AEyes uses project schema v1.
Existing production files open directly and keep their stored source, settings
and history.

## Create and open a project

```powershell
.\.venv\Scripts\aeyes.exe project create "D:\Projects\Alien.aeyes" --source "D:\Movies\Alien.mkv"
.\.venv\Scripts\aeyes.exe project open "D:\Projects\Alien.aeyes"
```

Creation registers the source, video streams, file metadata and a sampled
fingerprint. Append `--full-source-hash` to read and hash the entire movie at
registration. The dashboard binds to loopback. Keep its PowerShell window
running while you work.

**Movie → Project settings** controls routine source verification. The default
uses the registered file metadata. **Verify source in full** can establish or
compare a full digest independently, and switching the routine policy to full
SHA-256 incurs full reads when the verifier needs them.

After moving a source, choose **Relocate this source revision**. If you
intentionally edited container metadata, such as a default MKV audio track flag,
review **Accept source changes** in Movie or in the relocation message. Confirm
only after checking that the video and its timeline are unchanged. Register a
materially changed encode as a new source revision with `aeyes project add-source`.
Existing evidence remains tied to its original revision. Under full verification,
establish a digest for the accepted file with **Verify source in full**.

Move the `.aeyes` file and its sibling assets together after closing AEyes.
For an independent move, choose **Relink assets folder** in Movie and select
the folder for this project. The default sibling for `Alien.aeyes` is
`Alien.assets`.

## Build a full-movie occurrence index

In **Movie**, expand the registered source revision and open **Occurrence
indexes**. Select a video stream and decoder to see whether a compatible index
is available, then choose **Build occurrence index**. AEyes suggests Intel
D3D11VA when the Windows Intel device is available for the primary video stream.
Choose **Software** explicitly when you want the software route or when a
hardware build fails.

The dashboard reports the current phase and the frame count as decode proceeds.
**Cancel indexing** stops at a safe point. An index becomes available for reuse
after the full census and database publication complete. Scene preparation
and Pass 1 can still build a missing index automatically. Pass 2 uses its
upstream index pin. The standalone action needs only the registered movie
and does not extract JPEGs or start a model.

To run the same operation in PowerShell:

```powershell
.\.venv\Scripts\aeyes.exe project index-movie "D:\Projects\Alien.aeyes" --decoder software
```

The command uses the active source revision and primary video stream by
default. Use `--source-revision` and `--stream-index` to select another
registered input. Use `--decoder d3d11va` for the Intel primary-stream route.

## Directed scenes through export

1. Under **Directed scenes**, choose **Define a database-native scene**. Set
   the bounds, category, instructions and sampling and decoder settings. Save,
   choose **Prepare scene**, then create and start analysis with an installed
   local Ollama model. Resume interrupted preparation or analysis from the
   same entry. Committed checkpoints remain available.
2. Use **Rename scene** for a display label change. Use **Revise scene** for
   changes to the analytical definition or sampling. It creates a new
   preparation and retains earlier analyses, decisions and compositions.
3. Choose **Open human review** on the completed run. Saved decisions belong
   to the scene's review scope and survive model reruns. Use **Flag** for
   qualifying content, **Clear** when the frame has no qualifying content, or
   **Reset review** to withdraw a label. Either classification is available
   for every frame, including in the enlarged view. Group **Flag remaining**
   and **Clear remaining** apply to unreviewed frames.

   Use **Select** on a thumbnail, Shift-click to extend within the same group,
   or choose **Select all in group**. The selection bar stays at the top of
   the window while you scroll. It shows the count and offers **Conceal
   selected**, **Reveal selected**, and **Deselect all** in both views. Human
   Review also offers **Flag selected**, **Clear selected**, and **Reset
   selected reviews**. A refresh after saving retains only selected frames
   still in the view. Switching filters or entering or leaving Block Builder
   clears selection. Bulk review saves together against the displayed review state.

   In Human Review, press **F** to flag, **C** to clear, or **R** to withdraw
   the human review and restore the original model assessment as the effective
   result. **V** conceals every targeted image if any are visible. Press **V**
   again to reveal them. These keys act on the explicit thumbnail selection
   first, then on the active frame. Focus or click a thumbnail card, or open
   its enlarged view, to make it active. In the enlarged view, use the arrow
   keys to browse frames. **X** clears the selection and keeps the active frame
   and scroll position. Block Builder supports **V** and **X** for thumbnails.

   **Conceal** and **Reveal** affect the image while the card and its controls
   stay visible. Group controls apply to their images, and individual controls
   can override the group choice afterward. A concealed image can still belong
   to an explicitly selected card. Revealing a missing image displays its missing
   state. Use regeneration to recover it. In **Block Builder**,
   review the inherited choices, make any explicit overrides, and save a
   revision. Reopen a saved revision to inspect the choices and review
   events that were used at the time.
4. Start Pass 2 from a saved revision using the intended local model. If it is
   interrupted or cancelled, use **Resume Pass 2** on that run. Committed block
   results are reused. Finalized work can export exact intervals and a scene
   EDL or render a scene preview. Preview playback is approximate.
5. For a movie-wide sidecar, open **Movie EDL**, select the source revision
   and intended scene results, and import existing Kodi cut/mute EDLs
   as needed. Confirm each import belongs to that source. Inspect the preview
   and the origin of each edit. Save the composition and use **Export saved
   revision** to publish it. The saved composition can regenerate its EDL
   from imported data in the database. Check the Kodi guidance for touching
   edits and review a sidecar before confirming replacement.
6. To conceal the picture while keeping original audio, open **Movie ASS**,
   select the movie revision and explicitly choose completed results and
   intervals. Optionally import a matching local SRT and enable its dialogue.
   Preview the effective blackouts, save a revision, and export to an unused
   `.ass` path. The default is `Alien.en.forced.ass` for `Alien.mkv`. Select
   that track and turn subtitles on in Kodi. An overlapping Movie EDL cut
   skips the original interval, including its audio.
7. Use **Regenerate frames** when a cached JPEG is missing. It needs the
   verified source and a suitable decoder. **Delete frames** applies to the
   selected canonical frames across views and retains durable history.
   Moving work to **Trash** is reversible. **Delete permanently** checks
   dependencies and requires explicit confirmation. To keep a recovery copy,
   use **Backup project** before deleting.

[Movie EDL details](design/movie-edl.md) · [Movie ASS details](design/movie-ass.md)

## Manage project storage

Open **Movie → Project storage** for current file sizes. The total includes
the project database and its SQLite sidecars, tracked frame snapshots,
registered previews and generated exports in the assets folder, and worker
lock files beside the database. Shared JPEGs count once per file. Open the
section or refresh the dashboard to remeasure. Use **Open assets folder**
to open the registered location in the file manager on the computer running
AEyes.

After completing a movie, choose **Delete all regenerable snapshots** and
confirm. Stop active movie work first. AEyes removes verified project
snapshot JPEGs across the movie's source revisions and reports the bytes
reclaimed. It skips unverified or inaccessible files and leaves unknown
files, external legacy archives, previews and source media in place.
Analysis evidence, review decisions, Block Builder, Pass 2, and saved Movie
EDLs remain available. Use the existing **Regenerate frames** action with
the verified source if you need images again.

Choose **Delete preview videos** or **Delete generated exports** to review
the files and confirm a cleanup. AEyes checks for changes after review.
New previews carry a checksum. For older previews, include them only after
recognizing their paths in the review. Generated exports include copies of
scene EDLs, exact interval JSON and Movie EDLs. Imported EDLs, the movie's
playback sidecar, and exports outside the project assets are protected.
The dashboard reports reclaimed space and skipped files. Export receipts
stay in the project so missing outputs can be identified and generated again.

The worker lock folder sits beside the database. For `Alien.aeyes`, its name
is `.Alien.aeyes-workers`. It holds small, usually empty files that let
separate AEyes processes coordinate jobs. The files can remain after a job
finishes. To remove the folder, first close every AEyes dashboard server and
command using that project. AEyes recreates the locks as needed.

## Back up and restore

Project backups are manual. In **Movie**, choose **Backup project**, select a
destination and edit the timestamped `.aeyes` name if desired. Use a directory
on a filesystem that supports atomic hard links, such as local NTFS. You can choose a different
local disk. AEyes verifies the SQLite structure, foreign keys, schema and
project ID before publishing the backup. Existing files and SQLite sidecar
names are protected. Wait for **Verified project backup saved** before closing.
The copy reflects a single committed snapshot. It can run during analysis.
On a rollback-journal database a writer can wait briefly to commit while the
copy reads. If a backup reports a busy database, retry when activity subsides.

Any earlier automatic copies in `<project>.aeyes.protective-backups` remain
available to restore. If AEyes is killed during a copy, a private
`.aeyes-copy-…` staging folder can remain. Once all copy operations are
closed, treat that folder as incomplete staging. Restore only from the
published `.aeyes` name.

To restore, create a destination folder and give AEyes the backup file and
a new project filename.

```powershell
.\.venv\Scripts\aeyes.exe project restore "E:\Backups\Alien-backup-20261226T180000000000Z.aeyes" "D:\Recovery\Alien-restored.aeyes"
.\.venv\Scripts\aeyes.exe project open "D:\Recovery\Alien-restored.aeyes"
```

The backup alone is sufficient for restoration. AEyes verifies the backup
and preserves the project ID stored in it. If you have an expected ID,
append `--project-id "EXPECTED-PROJECT-ID"` to catch a backup mix-up. To identify a backup before restoring, run
`aeyes project report` with the backup path. Check the source and asset
paths after opening. Before working in the restored project, use a dedicated
asset folder, especially if the project retained an absolute path to production
assets. Create a fresh folder and use **Relink assets folder**,
or use `aeyes project init-assets` for the default sibling and relink to it
if needed. Relocate sources through Movie if their paths changed. Inspect a
known review, revision and EDL composition before resuming production.

| What you need | External dependencies |
|---|---|
| Read native decisions and revisions, regenerate saved Movie EDL or Movie ASS | The restored database holds the source registration, imported subtitle or EDL bytes and pinned results. Pick a fresh writable export directory. |
| Rebuild JPEGs or render a preview video | The matching source revision and suitable local PyAV/FFmpeg and decoder. Some pinned model inputs require replay that matches the original digest. |
| Resume unfinished analysis or vision-based Pass 2 | Matching source, qualified tools and pinned local Ollama model. The restored dashboard presents previously active work as interrupted when its worker lease is absent. |
| Reopen linked legacy archives or reviews | Their original manifests, run folders, review files and assets where the bridge requires them. Keep these independently. |

Ordinary project backups contain the durable SQLite records. JPEG snapshots,
preview videos, standalone exports, movie files and Ollama model files live
outside the database.
