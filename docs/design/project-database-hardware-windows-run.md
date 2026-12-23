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

## Remaining nonzero-origin fixture

The accepted 4K HDR HEVC and two-scene census reuse results stand. Use this
fixture in the same session as the short Pass 1 procedure, with the same
Ollama model. The generated H.264 MKV isolates a nonzero origin in a small,
repeatable file. It qualifies the fixture route only.

```powershell
$Movie = Join-Path $Root 'offset-h264.mkv'
ffmpeg -nostdin -v error -n -f lavfi -i testsrc2=size=320x180:rate=24 -frames:v 96 -c:v libx264 -pix_fmt yuv420p -g 24 -bf 2 -output_ts_offset 3 $Movie
ffprobe -v error -select_streams v:0 -show_entries stream=codec_name,start_pts,start_time,time_base -of json $Movie
```

Use a fresh database and one scene with movie-relative range `[1.25, 2.25)`,
at 2 fps, and a filter for the visible test pattern. Run archive preparation,
DSA persistence and parity using the D3D11VA commands above. Expect the archive
to pin origin `3` and time base `1/1000`, with requested movie times 1.25 and
1.75 at absolute PTS 4250 and 4750. Use the occurrence diagnostic with
`--short-software-reference` if the parity or timing differs. Expect a
compatible census with 96 frames, zero missing or repeated PTS and zero
ordered-reference differences. Also open the project dashboard and explicitly
regenerate one review image by acquisition ID. Record its comparison label,
decoder build and parity result. The Linux software preflight confirmed the
fixture origin and PTS. D3D11VA device creation could not run there.

## Source hashing measurement

On Cloud Linux, five warm runs over an allocated 512 MiB synthetic file
measured median 0.351 s for a full fingerprint and 0.00044 s for the ten
64 KiB sampling reads. That is roughly 1.43 GiB/s for the full pass in this
environment. Production storage, cache state and file size determine the
actual cost. The check that preceded creation of a new DSA database duplicated
a full read. Creation now checks the acquisition digest against the same
fingerprint it registers, before committing the project. That saves one full
read per newly created project.

Archive capture still checks the full digest around acquisition. First decode
qualification and final parity remain independent full checks. A reused
hardware census skips the full decode and packet census for the same verified
stream and FFmpeg build. An independent parity invocation still checks the
full source. A future optimization may share a verification result between
synchronous consumers while the same verified media is held under an enforceable
immutability or write-exclusion guarantee. Size, modification time and path
snapshots can detect churn during an operation. They do not establish content
identity across sessions.

For current native workflows, use the consolidated
[workstation performance procedure](project-database-native-dsa-windows-run.md).
The [indexing contract](project-database-occurrence-indexing.md) records the
current verified-read counts and the legacy measurements above remain historical.
