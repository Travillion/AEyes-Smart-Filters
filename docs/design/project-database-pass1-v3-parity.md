# Pass 1 v3 project database qualification

The movie runner, review UI, and existing run files control analysis, resume,
and editorial review during qualification. The database stores an opt-in
projection tied to a fully registered source stream. Use a fresh output
directory for a newly opted-in run.

```powershell
aeyes project create Movie.aeyes --source $Movie --full-source-hash
python tools/run_movie_pass1_v3.py --media $Movie --output $Run --model $Model --decoder software --qualify-database
aeyes project pass1-parity Movie.aeyes $Run
python tools/run_movie_pass1_v3.py --media $Movie --output $Run --resume --project-database Movie.aeyes
aeyes project pass1-parity Movie.aeyes $Run
aeyes-review $Run --project-database Movie.aeyes
aeyes project pass1-parity Movie.aeyes $Run
```

Use the installed `aeyes` and `aeyes-review` entry points from the same
environment as the runner. The first comparison validates the prepared legacy evidence and reports
`unprojected`. Pass `--project-database` on a fresh run to opt into writing
from the start. Use the normal range, rate, budget and fallback arguments. An explicitly opted-in run keeps the source pin and attempt
evidence if resumed without persistence. Pass the database again on resume
to reconcile that run. Repeating the command with `--resume` on an already
completed run can retry a missed database checkpoint without inference.
The parity command opens SQLite read-only and returns 0 for `matched`, 1
for `unprojected`, or 2 for mismatched or invalid inputs. A matched partial
run still has incomplete coverage. Check `legacy_status` and `window_statuses`.

## Evidence and identity

- Read-only validation restores each saved non-overlapping window plan and
  compares the explicit target timestamps, successful attempt, original
  response and positive findings before projecting. Normal model turns
  capture the exact system and user prompts, taxonomy text in the system
  prompt, ordered submission mapping and submitted JPEG digests. Review
  image caches are a different artifact.
- The exact manifest, attempt artifacts, completed window records, and review
  JSON are stored as original bytes. The manifest retains window retries,
  circuit breaker and transport failures. Individual model records retain
  validation retries, fallback identities, and the images and roles supplied to
  each successful or invalid response. The current v3 runner reserves
  follow-up capacity. It does not execute a second follow-up inference loop.
  The adapter preserves submitted slots as recorded and creates no new
  follow-up work. There is no historical backfill of missing prompts or
  original response evidence.
- A completed window uses the existing v1 scan, sealed frame set, model run,
  invocation, and coverage tables. Empty arrays are assessed-clear with no
  findings. Pending, interrupted or unresolved windows never get synthetic
  coverage. The movie run ID and configuration/history remain visible in the
  run checkpoints. The native successful invocation normalizes target IDs for
  the shared verifier and retains its exact legacy response separately.
- Model input and acquisition records pin the exact stream, PTS and rational
  time base, explicit requested time and decoder. Canonical attribution is
  blocked when selected PTS are ambiguous or unqualified. D3D11VA uses the
  hardware census path and is pending physical production qualification.
- The existing browser review saves first to its normal decision file. With
  persistence enabled, the database mirrors the active decisions and
  withdrawals in independent observation scopes using the shared taxonomy
  review and supersession tables. Review corrections preserve the author’s
  category choice and never relabel the original finding. Decisions on
  different categories, windows or runs may disagree on a source frame.
  There is no cross-scope precedence or new Pass 1 editorial writer.
- A checkpoint runs when the runner concludes or exits through its error
  handler and after opted-in browser review edits. A hard stop can leave
  the legacy run ahead. Resume and retry use its existing durable files.
  Source checks apply when projecting new windows; rereading a known review
  does not require access to the movie. SQLite parity checks the observed
  legacy snapshot, exact evidence bytes, completed coverage, findings,
  taxonomy, and current review heads.

## Short physical Windows procedure

Use your installed local Ollama model and a disposable project. Pick 6–12
seconds of locally available footage with at least one recognizable category
finding and some clear frames. The model may require a second short range to
produce both outcomes. Use separate fresh run directories for distinct scans.

```powershell
$Python = Resolve-Path .\.venv\Scripts\python.exe
$Model = Read-Host 'Installed local Ollama vision model name'
$Movie = 'D:\Movies\your-source.mkv'
$Root = Join-Path $PWD ('outputs\pass1-v3-' + [Guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $Root | Out-Null
$Db = Join-Path $Root 'scan.aeyes'
$Run = Join-Path $Root 'run'
$Start = '00:02:00'
$End = '00:02:10'
& $Python -m aeyes.main project create $Db --source $Movie --full-source-hash
& $Python tools/run_movie_pass1_v3.py --media $Movie --output $Run --model $Model --decoder software --start $Start --end $End --image-bucket-size 4 --follow-up-reserve 1 --project-database $Db
& $Python -m aeyes.main project pass1-parity $Db $Run
& $Python -m aeyes.main project list $Db
& $Python -m aeyes.main project open $Db
```

Use the listed Pass 1 run ID to select the review editor. Record one positive
finding and one assessed-clear frame. Keep a finding with a corrected category
and reject an independent observation where available. Check parity, withdraw
the correction using the existing review UI and check parity again. The
original model category and the other observation remain independent.

For incomplete coverage, pause with Ctrl+C after a completed window and before
the last window on a fresh short scan. If SQLite lags after interruption, reopen
with the runner using `--resume --project-database $Db` in that environment
and inspect before the next window finishes, or retain the interruption report
when the runner records partial state. Expect pending/failed windows to have
no manufactured assessed-clear coverage. Resume normally and compare again.
Record only the commit, model name, window counts/status, category correction
and withdrawal results, and comparison exit codes. Keep source and images local.

## Shared editorial planning

`aeyes project pass1-handoff PROJECT MODEL_RUN_ID --cut FRAME_ID --keep FRAME_ID`
builds a read-only draft for one fully assessed window and calls the existing
Block Builder and Pass 2 boundary planner. Use the model run and canonical
frame IDs from `project list`. Supply an explicit CUT or KEEP for each frame
with findings. Assessed-clear frames inherit KEEP unless explicitly overridden.
Review events and model findings stay attached to their original observations.
Opposing active observation decisions block planning pending editorial approval.
This slice stops at the boundary plan. It creates no saved authoritative
revision and starts no Pass 2 execution or additional inference.

## Database-native scan mode

The dashboard's opt-in scan action seals the same explicit selection cadence
and non-overlapping plan directly in SQLite. Use **Start Pass 1** or
**Resume Pass 1** on the scan. Completed coverage and original model
attempts survive a restart. **Open Pass 1 review** uses the existing editor
with independent SQLite observations and regenerated evidence. In the
dashboard expand a completed window to check the shared boundary plan for
explicit frame decisions and save the checked revision. Open the saved
revision in **Editorial revisions**, choose **Run Pass 2**, and enter the
vision target category, instructions and any exclusions for that window's
CUT blocks. The same local resolver used by DSA tries an eligible shot change,
then vision, then the exact fallback. Review the exact result, Kodi EDL and
approximate preview under **Pass 2 results**. This workflow operates on one
saved window independently. The procedure above qualifies the established
legacy and parity route.
