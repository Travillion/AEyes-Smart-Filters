# Physical Windows qualification for database Pass 2 and D3D11VA occurrences

Use the generated fixtures from the accepted DSA editorial and D3D11VA
qualification at `021b69d`. Run from PowerShell on the feature branch after
updating the checkout and its existing virtual environment. The project and
generated outputs should be on local NTFS. Record the checked-out commit.
Prior DSA, Block Builder, filesystem and selected-image diagnostics are
already qualified.

```powershell
git switch feature/project-database-foundation
git pull --ff-only
git rev-parse HEAD
$Python = Resolve-Path .\.venv\Scripts\python.exe
& $Python -m pip install -e '.[dev]'
```

## Pass 2 on the qualified generated scene

Set `$Archive`, `$Run`, `$Db`, `$Movie`, `$Root`, and `$Scope` to the
existing generated DSA qualification paths and review scope. Use a finalized
mirrored revision with a KEEP followed by a CUT and an intervening decoded
frame. Pass 2 uses the review sealed with that revision, even after
later review edits. Set `$Run` to the original DSA run directory for that
revision. If the layout has yet to be saved, save it once in the existing
review UI with `--persist-editorial`. A KEEP
followed by a CUT gives vision a bracket on the start side and exercises the
missing-KEEP rule at the end. Use the actual revision number.

```powershell
$Number = [int](Read-Host 'Current mirrored Block Builder revision number')
$Model = Read-Host 'Installed local Ollama vision model name'
$Editorial = & $Python tools/compare_directed_editorial_database.py --project-database $Db --review-scope $Scope --revision-number $Number
if ($LASTEXITCODE -ne 0) { throw 'Could not load the mirrored editorial revision' }
$RevisionId = ($Editorial | ConvertFrom-Json).database_revision_id
$RunId = 'pass2-qualification-' + [Guid]::NewGuid().ToString('N')
& $Python -m aeyes.analysis.pass2_cli --archive $Archive --source-manifest (Join-Path $Run 'run-manifest.json') --revision $Number --run-id $RunId --decoder software --model $Model --scdet-threshold 100 --project-database $Db --editorial-revision-id $RevisionId
if ($LASTEXITCODE -ne 0) { throw 'Qualifying Pass 2 run did not complete' }

$Pass2Run = Join-Path $Archive "review\pass2\$RunId"
if (-not (Test-Path -LiteralPath (Join-Path $Pass2Run 'pass2-manifest.json') -PathType Leaf)) { throw 'Run manifest missing. Complete the Pass 2 command before comparison.' }
$Before = (Get-FileHash -LiteralPath $Db).Hash
$Comparison = & $Python -m aeyes.project.pass2_cli --project-database $Db compare $Pass2Run
if ($LASTEXITCODE -ne 0) { throw 'Pass 2 parity failed. Preserve the original evidence.' }
if ($Before -ne (Get-FileHash -LiteralPath $Db).Hash) { throw 'Read-only comparison changed SQLite' }
$Comparison | Set-Content -LiteralPath (Join-Path $Root "$RunId-comparison.json") -Encoding utf8
$Comparison | Out-Host
```

Expect `compatible`. The end can report `exact_contract_adjustment` because
the database cuts through the last supplied CUT frame and ends at its decoded
successor. The start should retain the vision bracket or its conservative
fallback. Confirm the local Ollama route attempted at least one candidate
in the saved start boundary evidence. The raised detector threshold is for
this fixture run to exercise vision. Hosted integration covers shot
selection. After reviewing the report, explicitly persist its comparison ID.

```powershell
$ComparisonId = ($Comparison | ConvertFrom-Json).comparison_id
$ResultId = & $Python -m aeyes.project.pass2_cli --project-database $Db persist $Pass2Run --comparison-id $ComparisonId
if ($LASTEXITCODE -ne 0 -or $ResultId -ne $ComparisonId) { throw 'Pass 2 persistence failed' }

$Recovery = Join-Path $Root "$RunId-recovery"
New-Item -ItemType Directory -Path $Recovery | Out-Null
$Copy = Join-Path $Recovery 'recovered.aeyes'
Copy-Item -LiteralPath $Db -Destination $Copy
& $Python -m aeyes.project.pass2_cli --project-database $Copy export $ResultId | Set-Content -LiteralPath (Join-Path $Recovery 'exact.json') -Encoding utf8
if ($LASTEXITCODE -ne 0) { throw 'Database-only exact export failed' }
& $Python -m aeyes.project.pass2_cli --project-database $Copy edl $ResultId | Set-Content -LiteralPath (Join-Path $Recovery 'recovered.edl') -Encoding ascii
if ($LASTEXITCODE -ne 0) { throw 'Database-only Kodi EDL export failed' }
& $Python -m aeyes.project.pass2_cli --project-database $Copy preview $ResultId --source $Movie --output (Join-Path $Recovery 'preview.mp4')
if ($LASTEXITCODE -ne 0) { throw 'Database preview adapter failed' }
```

Confirm that the recovered export contains the comparison's source, Handoff,
review and editorial pins, integer PTS, time base, and expected boundary
methods. Read the independent Kodi EDL at millisecond precision and open the
transcoded preview for an approximate visual check. The explicit preview
destination keeps the legacy preview and source-side EDL authoritative.
Hosted integration also deletes the temporary test archive and verifies
exact JSON and EDL recovery with the source missing.

## D3D11VA occurrence census

Use the already qualified generated H.264 MKV for `$HardwareMovie`. This is
a new occurrence check over all pre-selection hardware surfaces. The
optional short software reference compares ordered decoded PTS for generated
fixtures. The full-length diagnostic defaults to the hardware census and a
compressed packet scan. Both routes omit image download, normalization and
image comparison. Use a fresh report directory.

```powershell
$OccurrenceRoot = Join-Path $Root ('occurrences-' + [Guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $OccurrenceRoot | Out-Null
& $Python tools/qualify_d3d11va_occurrences.py $HardwareMovie --short-software-reference --report (Join-Path $OccurrenceRoot 'unique.json')
$UniqueExit = $LASTEXITCODE

$RepeatedMovie = Join-Path $OccurrenceRoot 'repeated-pts.mkv'
ffmpeg -nostdin -v error -f lavfi -i 'testsrc2=size=96x64:rate=8' -frames:v 24 -vf 'setpts=floor(N/2)' -fps_mode passthrough -c:v libx264 -bf 0 $RepeatedMovie
if ($LASTEXITCODE -ne 0) { throw 'Repeated-PTS fixture generation failed' }
& $Python tools/qualify_d3d11va_occurrences.py $RepeatedMovie --short-software-reference --report (Join-Path $OccurrenceRoot 'repeated.json')
$RepeatedExit = $LASTEXITCODE
Write-Host "Unique exit $UniqueExit, repeated exit $RepeatedExit"
```

Expect exit 0 for the unique fixture with no multiplicity or ordinal
differences. Expect exit 1 for the repeated fixture and two distinct local
ordinals per repeated tick. A mismatch or incomplete observation needs
investigation. Retain both JSON reports and the exit codes, along with
`ffmpeg -version` and the GPU driver version. Report only generated-fixture
evidence. A matching compressed packet census is a cross-check, and the
software reference qualifies only the tested streams. D3D11VA persistence
remains gated on source-occurrence qualification.
