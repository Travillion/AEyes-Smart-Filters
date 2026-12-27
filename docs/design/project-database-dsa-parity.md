# DSA database writer and read-only comparison

## What the review UI records

DSA stores explicit human classifications in the archive's `review/decisions.json`,
keyed by its legacy frame key. For a single assessed frame, Confirm records the
selected run's verdict and Reject records its opposite. For an unassessed frame
the reviewer chooses Mark flagged or Mark cleared. The group endpoint skips
existing human decisions. Saving another single-frame classification replaces
its entry. The endpoint that clears a human classification deletes the entry,
after which the selected run supplies the effective verdict. A different run
over the same archive can expose a different verdict after withdrawal.

Each scene archive owns its decisions. Two overlapping scenes can review the
same decoded frame independently. The legacy frame key also includes requested
time, so comparing scene overlap requires the established source, stream and
integer PTS identity. The old per-run snapshot fallback can write a migrated
archive snapshot. It rejects disagreeing legacy labels and chooses the timestamp
for identical labels. The parity reader bypasses that fallback.

An original archive or run snapshot establishes the labels it contains. Its
timestamps, an absent entry and a derived human-reference export cannot
establish overwritten decisions, withdrawals, original action types or the
order of edits. Preserve original files, even when their evidence is incomplete.
An absent entry in an existing archive snapshot means there is no current
override in that snapshot.

## Opt-in writer

Prepare a new archive with `--decoder software --qualify-database`. This pins
the full source SHA-256 at acquisition. Start a new analysis with
`--project-database PATH.aeyes` and use the same flag on resume. Use the review
server's separate `--project-database` flag to record review actions. See the
[Windows procedure](project-database-dsa-windows-run.md) for exact commands and
the read-only JSON report.

The writer admits one target and one selected software-decoded video stream.
New qualified manifests record the absolute input stream index, exact stream
time base and movie-relative timeline origin. Use `--video-stream-index` to
select a stream explicitly. Without it, DSA uses the first video stream.
Original qualified manifests use the initial zero-origin, stream-zero rules.
A full source fingerprint and sequential software observation qualify the
canonical PTS and detect repeat occurrences. Reuse that observation for
subsequent scenes on the same registered stream and replay only the requested
schedule for the JPEG comparison. Canonical identity uses integer PTS and
rational time bases. Actual display time follows the existing movie-relative
sampler calculation. Regression fixtures exercise FFV1 and reordered H.264,
including an offset Matroska movie with two video streams. Hardware decoding
requires separate qualification.

SQLite stores original archive and scene JSON, run checkpoints, attempt files,
and authored review snapshots as append-only bytes. A successful invocation's
typed v1 response uses canonical IDs for the existing completion guards.
Its original model text remains verbatim in the attempt bytes, together with
legacy submission labels, prompts and SHA-256 hashes of the image payloads
prepared for the call. Failed invocations retain their ordered acquisition
mapping and error. The caller can examine both the literal model content and
its typed projection. The legacy archive owns the JPEGs. Artifact rows record
their digests and describe the absent managed asset copies.

Legacy files are committed first. Each database checkpoint uses a single guarded
SQLite transaction for the canonical changes and their evidence. A batch
recorded as complete by the legacy runner is reused on resume. The writer
validates previously committed attempt identities and exact bytes. A response
file ahead of the manifest after a crash remains uncommitted evidence and
does not provide authoritative coverage. An interrupted call without a saved
response record has unknown outcome. Coverage stays pending for unassessed
frames until a committed success. A completed legacy run can retry a missed
database checkpoint with `--resume --project-database` without resubmitting
model requests. Database errors leave the legacy operation intact and surface
in the console and parity report.

Review mutations append the original snapshot and the affected scoped events
in one transaction. The writer checks the exact previous snapshot and active
predecessors. A missed or external review edit leaves parity divergent. The
writer never reconstructs missing history from the current snapshot. No older
run can be opted in by resuming it.

## Comparison setup

Use `aeyes.project.dsa_parity.compare_dsa_run` with an explicitly selected
archive, legacy run directory, completed database model run ID, registered
stream ID and existing sequential decode observation. The function reads both
sides in place and returns frame-level results, the IDs of current review events
and original manifest, response artifact and review snapshot bytes. It works
with a read-only SQLite connection. The generated-media fixture in
`tests/analysis/test_project_dsa_parity.py` builds the disposable projection
using the guarded v1 tables. The writer uses the comparator after a completed checkpoint. A separate CLI runs it read-only.

1. Register the generated source with `create_project_database` and a full
   SHA-256. Reuse the software decode observer and its ambiguity index in the
   scratch project. The comparator checks the current source at the archived
   path against the registered full and sampled fingerprints and the archive's
   original quick fingerprint. The selected software observation must agree
   with the qualified stream and timeline and have one observed occurrence at
   each selected PTS. Reject repeated or unknown
   selected PTS, including ambiguity found by another recorded observation.
2. Use the existing canonical frame, acquisition, image artifact and sealed
   input frame set. Compare source, stream, PTS, time base, requested time and
   the archived JPEG hash and byte length. JPEG hashes identify the available
   archived bytes. Historical DSA did not independently capture bytes on the
   Ollama transport.
3. Use the existing request, run, invocation, assessment and coverage records.
   The supported legacy run is complete, uses the current prompt and has one
   filter. The run configuration pins `legacy_run_id`, `archive_sha256`,
   `run_manifest_sha256` and `prompt_version` for the scratch projection. The writer pins the final
   manifest as the latest immutable run snapshot. Each invocation's request
   metadata binds the legacy tuple `batch_index`, `session_number`,
   `attempt_number` and `legacy_artifact_sha256`. Compare original prompts,
   ordered slots, attempts, verdicts and reasons. Invalid response text must
   agree exactly, including whitespace. The original successful payload keeps
   its legacy IDs and exact bytes in the response artifact. The disposable
   v1 projection uses canonical IDs for the existing completion guards.
   Preserve original artifact bytes alongside that projection. The read result
   exposes those bytes in memory and performs no archival copy.
4. Use a v1 `dsa_target` review scope whose ID is generated by
   `dsa_scene_scope_id`. The source revision, stream, target revision and
   original archive manifest digest define the scope. Its `definition_hash`
   is the digest portion of the scope ID. Keep the archive ID, scene ID and
   frame-key evidence in the original manifests. An edited archive manifest is
   outside this exact-snapshot qualification. The same archive and target
   scope applies across repeated analysis runs.

For this isolated representation, FLAG and CLEAR are active human decisions.
A correction appends FLAG or CLEAR with the current event's ID as its
predecessor. WITHDRAW appends a successor to an active FLAG or CLEAR and
returns the frame to the explicitly selected model run. An initial observation
of a legacy explicit label can be a root FLAG or CLEAR. A missing legacy label
can match no history or an independently evidenced withdrawal. It cannot
create a withdrawal event. The existing v1 triggers enforce append-only
supersession and prohibit cross-scope links and branches. The parity reader
also validates scene frame membership, decision vocabulary, chain structure
and valid withdrawal predecessors. This requires no v1 schema change.

The comparison rejects unattributed attempts other than retained uncommitted files,
legacy run-only review fallback,
unqualified stream or hardware samples, unverified timestamp origins and ambiguous
frame identity. It does not establish historical decode pixel equivalence,
transport completeness or model-binary identity. Use settled inputs when
running the reader. The fixture uses generated video and a local model stub.

## Editorial approval gates

- A combined Handoff with opposing FLAG and CLEAR for a frame and exact target
  needs an approved disposition. Options include keeping the scenes independent
  or recording an explicit, separately scoped reconciliation. The read-only
  conflict helper returns participating scope IDs. It supplies no combined
  classification.
- Approve how a resampled or revised scene can explicitly carry forward prior
  review, and whether any movie-wide override should exist. The qualified
  scope is the exact archive and target revision.
- Historical migration and production cut changes remain outside this slice.
  A separate opt-in mirrors new independent DSA Block Builder saves. Saved legacy Block Builder revisions retain their
  bytes and existing Pass 2 freshness checks.

## Production D3D11VA qualification path

For an explicitly qualified primary-video archive, use `--decoder d3d11va
--qualify-database` and then the existing assessment database flag. The
source fingerprint, stream timing and FFmpeg build are pinned with the
archive. Qualification stores an ordered hardware occurrence census
and compressed packet multiplicity checks under the source stream. This
uses hardware decode without downloading movie-length pixels. A previously
stored compatible census is reused for the same source stream and build.
Bounded metadata comparison and JPEG replay verify a new archive. The
durable archive registration allows later writer checkpoints to reuse its
qualification. Acquisition records preserve the hardware decoder and
census reference. The parity tool also exposes the census ID and metadata.

A census with repeated PTS records those ordinals and fences ambiguous
canonical identities. Missing, mismatched, repeated or unsupported timestamps
block the new hardware projection. Legacy analysis remains available. The
census provides no exact stream-end duration. The Pass 2 software qualification
and D-017 output contract retain their existing conditions. See the
[production Windows procedure](project-database-hardware-windows-run.md)
for the remaining local production qualification.
