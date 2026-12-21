# Physical Windows 11 project database qualification

Use an ordinary, unelevated PowerShell session on your Windows 11 workstation.
From the clean, up-to-date `feature/project-database-foundation` repository root,
activate your existing editable AEyes development environment. Then run

```powershell
.\tools\Qualify-Project.ps1
```

Full mode includes preflight. Allow roughly **1–5 minutes** on a local SSD.
Reserve 512 MiB free per run. Linux used about 30 MiB in a smoke run.
Expect short bursts of CPU use for software FFV1 encoding and decoding,
many small synchronous SQLite and filesystem writes, and child Python
processes. Endpoint scanning can increase elapsed time. No model calls,
GPU tests, full movie scans, downloads, package installs or settings changes
are part of qualification.

## Options

```powershell
# Environment and tiny encode/probe only, usually 5–15 seconds
.\tools\Qualify-Project.ps1 -Preflight

# Full suite plus a read-only sample of one trusted local movie
.\tools\Qualify-Project.ps1 -Movie 'D:\Movies\Example Movie.mkv'

# Select an existing, private writable folder on the intended volume
.\tools\Qualify-Project.ps1 -ScratchParent 'D:\Scratch'
```

Use a short local path. The default parent is LOCALAPPDATA. Each invocation
creates a fresh AEyes-* subdirectory and prints its absolute path. Keep this
directory private and outside project data, shared folders and synced drives.
The harness never reuses or removes prior evidence. Tests deliberately replace,
move and remove their own disposable synthetic objects to exercise safeguards.
There is no input for a real project or manifest.

The optional movie is only read by the project sampled fingerprint API
(up to ten 64 KiB samples twice) and FFprobe (file protocol, 5 MB probe
setting, 5 second analysis setting, 30 second process timeout). Container
index reads and seeks can exceed the probe setting. No full hash, decode,
registration or relocation. Only video stream descriptors and sample stability
are reported. A requested movie check counts toward success. Preflight ignores
the movie. A matching sample cannot prove whole-file equality.

## Prerequisites and interpretation

- Required for a physical pass are Windows workstation build 22000 or later,
  standard user, active Python 3.12+ virtual environment, this checkout installed
  editable with its development dependencies, Git HEAD, and FFmpeg and FFprobe
  on PATH. Use the Python 3.12 line for direct CI comparison. The tiny
  testsrc2 / FFV1 / Matroska round trip checks tools in practice. The larger
  fixture also needs FFmpeg stream mapping, setpts and -fps_mode passthrough.
- SQLite must install the real schema with JSON, recursive triggers and
  foreign keys enabled and pass integrity checking. Runtime version and
  compile options are diagnostic. Disk tests use real independent connections.
- Use a local fixed NTFS drive with persistent ACLs, named streams, reparse
  support and hard links. The runner rejects mounted subvolumes because
  production staging checks the drive root. Unicode, spaces and dot segment
  normalization are exercised. Case behavior, interpreter activation variable,
  tracked changes and a path over 260 characters are diagnostic. A long-path
  limitation alone does not block execution. Review changes before attributing
  results to a commit.
- No administrator-only test is requested. Windows may deny creation of
  file symlinks with error 1314. Those cases report unsupported separately
  from junction coverage. Return the result without changing policy or
  elevating. Preserve normal antivirus and sharing policies.

The supported managed reconstruction layout uses regular files and directories.
It requires no symlink creation privilege. The workstation owner may accept an
unverified file-symlink rejection case when the account cannot create that test
fixture. Record the exact case names alongside the original result, and keep
the overall harness status unchanged. Junction checks remain separate, and
reconstruction still rejects links and reparse points within managed paths.

## Test evidence

| Area | Expected observations in the selected pytest suites |
|---|---|
| Creation and identity | Atomic initialization, sampled and full fingerprints, real probe and relocation, wrong-source rejection, exact PyAV frame PTS and rational time bases on reopen, distinct streams with irregular timing and a nonzero origin |
| Integrity | Immutable records, canonical assessment and editorial ancestry, rollback, competing writers, deep verification and retained canonical results when optional exports disappear |
| Reconstruction | Read-only planning, fenced leases, exclusive staging, verified bytes, no-replace publication, transactional registration, v2 recovery, completed reconciliation and read-only assessment before explicit cleanup |
| Windows | Pinned file and directory identities, DACL checks, real handle rename, sharing violation 32 and handle disposition, junctions, hard links, alternate streams, aliases and replacement attempts |
| Restart | Test-owned children exit at creation, registration, recovery and cleanup boundaries. Reopened databases and files must agree with committed state. Only the runner's own pytest child is killed on its 20 minute timeout. |
| Integration | Synthetic DSA, Pass 1, Block Builder, Pass 2 and export comparisons. No live workflow or migration is enabled. |

The runner selects the suites in `tools/qualify_project.py`, disables external
pytest plugin autoload and cache, and directs temporary files to the new run.
The suite combines actual operating system tests with deliberate fault injections.
It cannot simulate power loss, verify physical disk caches or establish hardware
decoder equivalence, repeat-PTS semantics or production-scale lease headroom.

## Return files and report format

Return the printed **AEyes-*.json** and **AEyes-*.txt** from the same run,
including on failure. JSON alone contains the consolidated evidence. Review
before sharing. Keep `pytest.log`, `cases.xml` and test fixtures local. They
may contain paths, host information and full tracebacks. If Python cannot
start or the workspace cannot be created, return the console error instead.

Format 2 JSON records run ID, UTC start, platform, SQLite, mode, smoke flag,
elapsed seconds, status, counts, checks and cases. Checks include requirement
flag, elapsed seconds and diagnostic values or exception codes. Cases include
suite, case, seconds, status and applicable reason or diagnostic tokens and
source locations. Cases default to required. Counts combine checks and cases,
including informational observations. The text summary lists checks and
non-passing cases. Inspect `$LASTEXITCODE` immediately after execution.

| Exit | Interpretation |
|---|---|
| 0 | Passed all required checks for the indicated mode |
| 1 | Required check or test failed |
| 2 | Unsupported environment or privilege, required skip, missing suite, timeout or inconclusive completion |

Preflight alone never establishes physical qualification. Hosted CI uses
`-Smoke` on Windows and `python -I -B tools/qualify_project.py --smoke` on Ubuntu.
Smoke allows hosted OS/account and interpreter differences and known
Windows-only skips on Linux. A physical result must have smoke false, mode
full, passed status and the expected checkout commit.
