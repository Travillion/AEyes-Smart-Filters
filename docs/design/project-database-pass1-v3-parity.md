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
