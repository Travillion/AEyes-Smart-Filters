# Physical Windows qualification for production D3D11VA database writes

Use the normal Windows account, local NTFS, the installed Intel adapter,
FFmpeg with D3D11VA and zscale, and your existing local Ollama vision model.
Pull the feature branch and use its Python 3.12 environment. One film may
cover several rows.

| Source to cover | What to check |
|---|---|
| HEVC Main or Main 10 MKV | Production decoder, primary stream, reorder and seek |
| 4K 10-bit HDR10 MKV | P010 download and HDR normalization through the production JPEG route |
| Irregular PTS and a nonzero source origin | Exact source ticks and movie-relative time after a seek |

Use a new scratch directory and `.aeyes` database per source. For one source,
run two short independent scenes against the same database. Choose one scene
well after the beginning and preferably one around a cadence change. Use a
single directed filter, roughly one second per scene and 2 fps. Each scene
needs a separate archive directory. Local filenames, images, and model
responses can stay on the workstation.

```powershell
$Python = Resolve-Path .\.venv\Scripts\python.exe
$Movie = 'D:\Movies\your-source.mkv'
$Root = Join-Path $PWD ('outputs\hardware-' + [Guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $Root | Out-Null
$Db = Join-Path $Root 'qualification.aeyes'
$Model = Read-Host 'Installed local Ollama vision model name'
$Spec = 'D:\Qualification\scene.json'
$Archive = Join-Path $Root 'scene-a'
$Run = Join-Path $Archive 'runs\qualification'

& $Python tools/prepare_directed_scene_archive.py --media $Movie --scene-spec $Spec --experiment $Archive --decoder d3d11va --fps 2 --qualify-database
if ($LASTEXITCODE -ne 0) { throw 'Archive preparation failed' }
& $Python tools/run_directed_scene_assessment.py --archive-manifest (Join-Path $Archive 'archive-manifest.json') --output $Run --batch-size 1 --model $Model --project-database $Db
if ($LASTEXITCODE -ne 0) { throw 'Legacy analysis failed' }
& $Python tools/compare_directed_scene_database.py --project-database $Db --archive $Archive --run $Run
$ParityExit = $LASTEXITCODE
& $Python -m aeyes.main project verify $Db --json
```

Use the [DSA scene JSON example](project-database-dsa-windows-run.md) for
`$Spec`. Set the boundaries in movie-relative seconds and the instruction to
a visible property you can recognize locally. Repeat with the second spec and
a fresh archive using the same `$Db`. A first write can take several minutes
while it reads compressed packet metadata and decodes the movie to hardware
surfaces without downloading pixels. The next scene reuses that census and
does bounded extraction checks. Leave the optional standalone occurrence
diagnostic for cases that need investigation so it does not duplicate the census.

Record the branch commit, adapter and driver, FFmpeg version, anonymized format,
pixel format, origin, whether spacing was irregular, legacy status, parity exit
code, source stream and the census identifier from the comparison. Expect two
matching scenes on the same source to have the same census ID. Inspect one HDR
JPEG locally for usable evidence. Parity establishes identity and reproducible
acquisition for the tested route. It does not require hardware and software
JPEG bytes to match.

On an unsupported result, retain the legacy run and its files. Capture the
projection warning, decoder exit or packet discrepancy. If needed, run
`tools/qualify_d3d11va_occurrences.py` with a fresh `--report` and a longer
`--timeout` for that local source. The short software reference remains for
clips of at most 1,000 packets. A movie with missing PTS, repeat PTS, a packet
multiplicity mismatch, or a short or inconsistent extraction cannot qualify
through this route.

The existing physical H.264 fixture, software DSA, editorial, and Pass 2
results already cover their accepted routes. This procedure exercises the new
production hardware write path.
