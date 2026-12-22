# Physical Windows qualification for the opt-in DSA writer

Run from the AEyes-Smart-Filters checkout in PowerShell as your normal
Windows account, with Python 3.12, FFmpeg, FFprobe and local Ollama on PATH.
Keep the workspace and the project on a fixed local NTFS volume. Use a fresh
directory for the generated clip. The model sees generated test patterns only.

## Prepare and check the software paths

```powershell
git switch feature/project-database-foundation
git pull --ff-only
git rev-parse HEAD
py -3.12 -m venv .venv
$Python = Resolve-Path .\.venv\Scripts\python.exe
& $Python -m pip install -e '.[dev]'
ffmpeg -version | Select-Object -First 1
ffprobe -version | Select-Object -First 1
& $Python -m pytest -q tests/analysis/test_project_dsa_writer.py
```

Expect the DSA writer and editorial integration tests to pass when FFmpeg and FFprobe are present. The tests use
generated media and a local in-process model stub and require no Ollama model.
PyAV may report the existing normalization setter deprecation warnings.

## Run a two-frame scene with your local vision model

Start Ollama as you normally do. Run `ollama list` and enter the exact name
of an installed vision-capable model at the prompt below. The generated H.264
clip uses one zero-origin video stream. Use the software decoder for this check.

```powershell
$Model = Read-Host 'Installed local Ollama vision model name'
$Root = Join-Path $PWD ('outputs\dsa-qualification-' + [Guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $Root | Out-Null
$Movie = Join-Path $Root 'generated.mp4'
$Spec = Join-Path $Root 'scene.json'
$Archive = Join-Path $Root 'archive'
$Run = Join-Path $Archive 'runs\qualification'
$Db = Join-Path $Root 'generated.aeyes'
$Report = Join-Path $Root 'dsa-parity.json'

ffmpeg -nostdin -v error -f lavfi -i 'testsrc2=size=128x96:rate=24' -frames:v 48 -c:v libx264 -x264-params 'bframes=2:b-adapt=0' $Movie
if ($LASTEXITCODE -ne 0) { throw 'Fixture generation failed' }
@'
{
  "schema_version": "1.0.0",
  "scene": {
    "id": "windows-dsa-qualification",
    "title": "Windows DSA qualification",
    "description": "Generated test pattern.",
    "start_seconds": "0",
    "end_seconds": "1",
    "filters": [
      {"category": "test-pattern", "instructions": "Check whether a green rectangle is visible.", "exclusions": []}
    ]
  }
}
'@ | Set-Content -LiteralPath $Spec -Encoding ascii

& $Python tools/prepare_directed_scene_archive.py --media $Movie --scene-spec $Spec --experiment $Archive --decoder software --fps 2 --qualify-database
if ($LASTEXITCODE -ne 0) { throw 'Archive preparation failed' }

& $Python tools/run_directed_scene_assessment.py --archive-manifest (Join-Path $Archive 'archive-manifest.json') --output $Run --batch-size 1 --model $Model --ollama-url 'http://127.0.0.1:11434' --project-database $Db
if ($LASTEXITCODE -ne 0) { throw 'Legacy assessment failed' }

& $Python tools/compare_directed_scene_database.py --project-database $Db --archive $Archive --run $Run | Tee-Object -FilePath $Report
$ParityExit = $LASTEXITCODE
Write-Host "Parity exit code $ParityExit"
```

Expected preparation output includes `Frames: 2`, `Sampling: 2fps`, and
`Decoder: software`. A completed assessment prints `DSA database parity
matched`, the database run ID, and legacy `Status: completed`. The comparison
exits 0 and reports `status: matched`, `sqlite_integrity: ["ok"]`,
`foreign_key_violations: 0`, and `coverage: {"completed": 2}`. There should
be two completed invocations. Any additional invalid or failed attempts are
reported separately. The exact model labels depend on the selected model.

## Verify human edits and resume

Start review with persistence enabled. On one frame, confirm or reject the
model decision. Change the human classification, then use **Clear human
classification** to withdraw it. Stop the review server with Ctrl+C and rerun
the comparison. The edited frame should show `review_decision: WITHDRAW` and
its effective classification should equal the model classification.

```powershell
& $Python -m aeyes.analysis.directed_review_server $Archive --manifest (Join-Path $Run 'run-manifest.json') --project-database $Db

& $Python tools/compare_directed_scene_database.py --project-database $Db --archive $Archive --run $Run | Tee-Object -FilePath $Report
Write-Host "Parity exit code $LASTEXITCODE"
```

If analysis is interrupted or reports unassessed frames, rerun the same
assessment with `--resume` and the same database, archive, model, batch size
and Ollama URL. You can also use this command to retry a missed database
checkpoint for the same explicitly opted-in run. When the legacy run is
already complete, the runner checks the database without calling Ollama again.
Review divergence requires the original edit evidence and cannot be repaired
from the current snapshot.

```powershell
& $Python tools/run_directed_scene_assessment.py --archive-manifest (Join-Path $Archive 'archive-manifest.json') --output $Run --batch-size 1 --model $Model --ollama-url 'http://127.0.0.1:11434' --project-database $Db --resume
& $Python tools/compare_directed_scene_database.py --project-database $Db --archive $Archive --run $Run | Tee-Object -FilePath $Report
Write-Host "Parity exit code $LASTEXITCODE"
```

Exit 1 indicates an incomplete or divergent projection. Read the report's
`diagnostic`, legacy and database statuses, coverage, invocation counts, and
uncommitted attempt list. An attempt present only in that last list was saved
by the legacy runner before its manifest checkpoint and supplies no coverage.
Keep the archive, manifest and response files, review snapshot and database in
place. Report the Git SHA, Python and FFmpeg versions, parity exit code, JSON
report and any `DSA database projection` or `DSA database review projection`
console warnings. The report includes source and frame IDs. Review diagnostic
messages for local paths before sharing.
