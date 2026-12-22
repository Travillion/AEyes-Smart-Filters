# Opt-in database Handoff and Block Builder for DSA

## Read-only comparison and explicit writes

Run `tools/compare_directed_editorial_database.py` against the selected archive,
completed model run and a legacy revision built from the current review. The
reader opens SQLite in read-only mode. It qualifies the selected run with the
existing DSA comparison, obtains canonical frame, acquisition, source and stream
records, and applies the database scene's FLAG, CLEAR or withdrawal against
that run. It calls the shared Block Builder logic and compares the complete
legacy editorial content, including override intent, sequence and gap
membership and finalized per-frame status. Creation time and the storage
revision number do not affect content parity.

In the same existing review interface, enable `--persist-editorial` together
with `--project-database` to mirror **new** Block Builder saves. The legacy
JSON is published first. The SQLite writer runs the read-only parity gate
before writing its transaction. A projection failure is reported to the
server log and the legacy save remains authoritative. A current saved revision
can be retried through the API with the same evidence and settings. A stale
legacy-only revision cannot establish its original review or model inputs.

## Durable revision

The writer creates the standard range selection, ready Handoff and finalized
Block Builder rows, then validates their existing semantic pins. It stores
one immutable DSA editorial evidence record keyed by the database Block
Builder revision. The record pins the original scene range, ordered canonical
frames and acquisitions, exact source PTS and time base, requested timestamps,
selected model run, review scope and target, and each frame's selected review
event or absence. Withdrawals remain identifiable. Subsequent review events
and different analyses create new Handoffs as needed. An existing Handoff can
serve additional saves of the same inputs. Legacy revision numbers are unique
within the original archive-local scope.

Explicit KEEP and CUT frame overrides preserve gap intent alongside the
derived contiguous groups. The legacy UI stores no per-block threshold.
Callers of `persist_dsa_editorial` can supply exact decimal `block_thresholds`
by saved block ID. The settings stay with that snapshot and its block
membership. They have no legacy default or inheritance rule and are unused
by production Pass 2. Reopening verifies the snapshot hash, the existing
editorial collection pins and the relational decision and provenance links.
It returns the original Block Builder content and Handoff from the database
alone. Current-input parity still requires the legacy archive and its images.
The existing review UI and Pass 2 continue to read legacy saves.

## Source qualification

Software qualification uses the existing exact PTS sampler and a sealed
sequential observation per registered video stream. Subsequent scenes reuse
the observation and replay only the bounded archive schedule. The observation
detects duplicate occurrences that could be missed by the sampler's target
selection. Container-relative scene time stays separate from stream PTS.
The synthetic multi-stream MKV fixture proves software selection on stream 1
with a three-second origin. Legacy Pass 2 is primary-video only and rejects
newly qualified non-primary archives at its input boundary.

For D3D11VA, the existing metadata-only route keeps frames on the GPU, and
the production image route normalizes only selected images. The bounded
diagnostic can compare their exact selection and test D3D11VA image replay
on the same machine. This test is evidence about selected outputs. Both
routes select frames, so neither proves uniqueness of a selected PTS among
unselected occurrences. Software packet PTS and hardware/software sample
agreement alone also leave that question open. A hardware observation that
counts occurrence PTS before selection, with original stream mapping and
time base verified, is a possible lower-cost qualification path. Hardware
projection remains gated on physical evidence.
