# Physical Windows 11 project database qualification

Run from a checkout of `feature/project-database-foundation` on the Windows 11 development PC. Use your normal Windows account and a writable directory on a local fixed NTFS drive. Start with CPython 3.12 (record the exact patch, including 3.12.2 if that is your installed version), Git, and FFmpeg and FFprobe on PATH. Use an existing local FFmpeg build that includes the FFV1 encoder and Matroska support. Package installation below uses the configured package index. The qualification itself uses synthetic media and no model services.

```powershell
git switch feature/project-database-foundation
git pull --ff-only
git status --short
git rev-parse HEAD
py -3.12 -m venv .venv-project-qualification
$qualificationPython = Join-Path $PWD '.venv-project-qualification\Scripts\python.exe'
& $qualificationPython -m pip install -e '.[dev]'
if ($LASTEXITCODE -ne 0) { throw 'Qualification dependency installation failed' }
Get-Command ffmpeg, ffprobe
$qualificationRoot = Join-Path $env:LOCALAPPDATA 'AEyesQualification'
New-Item -ItemType Directory -Force -Path $qualificationRoot | Out-Null
& $qualificationPython tools/qualify_project.py --scratch-parent $qualificationRoot --report-dir $qualificationRoot
$qualificationExitCode = $LASTEXITCODE
Get-ChildItem -Path $qualificationRoot -Filter 'aeyes-qualification-*.json' |
    Sort-Object LastWriteTime -Descending | Select-Object -First 1
$qualificationExitCode
```

Check that the source checkout is clean before running. If `LOCALAPPDATA` is redirected, set `$qualificationRoot` to a short writable local NTFS path. The runner creates a unique temporary subtree and a separate, exclusively created JSON report. Temporary trees are disposable and contain generated fixtures exclusively. The runner accepts no project or movie file arguments.

| Suite area | Expected evidence |
|---|---|
| Python and SQLite | Exact interpreter and SQLite versions in the report. Schema installation exercises JSON, foreign keys and triggers. Writer protection, verification, integrity and read-only URI checks pass. |
| Paths and NTFS | Real app reparse, junction, hard-link, alternate stream, alias, DACL and no-overwrite checks. The generated-media test uses Unicode, spaces, `#` and `%` in the same path. |
| Project media and frames | FFmpeg writes a tiny FFV1 clip. Real FFprobe creates the source and video stream. PyAV supplies decoded PTS and time base. Two requested sampling positions can refer to one canonical frame. A rename of the generated source preserves the revision and retains the former location. |
| Transactions and restart | Competing leases, expired leases, rollback and child process exits at creation and registration commit boundaries. Recovery needs durable evidence. Cleanup uses actual NTFS handles and is tested after a process exit. |
| Compatibility | Actual DSA, Pass 1, Block Builder, Pass 2 and export fixtures, with assessment history and editorial checks against separate scratch databases. |

Expected exit code is **0** with `windows_suite_passed` and zero skipped cases. Every case has a name and outcome. A failed, skipped or incomplete run returns **1** and writes its status. Review pytest’s console output locally for the first failure. In particular, a standard account can lack permission to create test symlinks. A skip for those cases records incomplete coverage. If Developer Mode or equivalent policy is already approved on the PC, rerun as the same standard user with that capability available. Junction checks are separate. If FFmpeg, the interpreter or SQLite differs, include the reported versions when comparing results.

Return the JSON report. It contains environment versions, commit, test counts and test identifiers. Raw pytest traces, input paths and media are omitted. For a failed case, optionally include a short locally reviewed console excerpt with personal paths removed. On Linux or hosted Windows, `--smoke` runs the same tests and labels the report `smoke_passed` when pytest succeeds.

## Physical follow-up

Run on the intended volume with normal antivirus and file-sharing policies. Review unexpected sharing, access or timeout errors against the exact case names. Preserve normal endpoint protection. On a synthetic project, a restart of the PC followed by a second run distinguishes repeatable environment issues from transient locks. The suite covers child-process exits and committed SQLite persistence. Power loss, physical disk/write-cache behavior, very long paths, 8.3 alias availability and real-size multistream decode or hardware decoder equivalence require separate evidence. A generated single-stream clip does not establish identity for an arbitrary historical encode. Keep unsupported filesystems and ambiguous legacy evidence gated.
