# AEyes Project Database v1 — Verification and Canonical Hash Contract

**Status** — Historical design proposal. See the [implemented verifier contract](project-database-verifier-implementation-contract.md) and the [execution contract](project-database-v1-reconstruction-execution-contract.md) for current behavior.
**Scope:** define deterministic identities for immutable workflow records and the behavior of a read-only project verifier.

## 1. Four different concepts

Do not conflate:

1. **Logical identity** — database identity of a project, source revision, stream, frame, run, or immutable revision.
2. **Semantic hash** — deterministic digest of the ordered meaning of an immutable collection/configuration.
3. **Artifact digest** — digest of the exact bytes of an external file.
4. **Location** — mutable path/URI where a source or artifact can currently be found.

A path or modification time is not source identity. A moved source may retain identity after verification. A changed encode must become a new source revision; existing frame and analysis history remains attached to the old revision.

## 2. Canonical serialization

Proposed canonical encoding for semantic hashes:

- Construct a JSON-compatible value from an explicit, versioned field allowlist.
- Serialize as UTF-8 JSON with lexicographically sorted object keys and compact separators.
- Preserve array order exactly.
- Encode PTS, frame indices, and rational values as integers; do not use floating-point seconds.
- Use a consistent rule for optional values (explicit null or omitted) per record type.
- Reject NaN and Infinity.
- Prefix the byte stream with a domain separator such as `aeyes:frame-set:v1\0`.
- Compute SHA-256 over the prefixed bytes.
- Store the hash algorithm and canonicalization version, or make the version unambiguous in the domain prefix.

Do not include display labels, UI state, filesystem paths, or mutable timestamps unless explicitly declared semantic. The current project is a single-database reconstruction boundary, so stable database UUIDs/identifiers may participate; row insertion order and transient integer rowids must not.

## 3. Proposed semantic payloads

### Frame set
Include project identity, source revision identity, purpose, and ordered members. Each member contains stream identity and signed PTS (and its explicit sequence position). Exclude image bytes and acquisition-attempt IDs: the frame set defines which canonical frames were selected, not which decoding attempt materialized them. Project/source identifiers are stable within the lifetime of the `.aeyes` database; restoring that database preserves them.

### Range-selection revision
Include project/source identity, ordered range entries, stream identity, inclusive endpoint frame identities, requested leading/trailing padding configuration, and a selection-semantics version. Do not include the actual acquired padding/gap frames here: those are an outcome of Handoff preparation and belong in the Handoff membership hash. Keep notes and display labels out unless they affect selection.

### Handoff
Include project/source identity, exact range-selection revision hash, ordered unique frame identities, each frame's origin type, and ordered associations to selected range entries. This is where actual padding and gap-fill membership becomes explicit. Exclude acquisition IDs and image artifact digests; those are separate provenance/integrity facts.

### Block Builder revision
Include exact Handoff semantic hash and the ordered CUT/KEEP decisions in Handoff frame order, plus a decision-vocabulary version. A changed decision creates a new immutable revision and a new hash.

### Pass 2
V1 hashes configuration separately from results. The result pin covers Handoff and builder hashes, ordered boundary semantics, selected frames and PTS, method, invocation and interval times. Validate actual task/result relationships separately. The JSON also emits database-local identifiers, so compare exact bytes using the artifact SHA-256. No hash domain changes. Preview generation cannot modify analytical records.

## 4. Artifact verification

For each registered artifact, verify:
- the expected relative path exists;
- the resolved path remains beneath the configured asset root;
- path traversal and symlink escapes are rejected;
- byte length matches the recorded size;
- SHA-256 matches the recorded digest;
- file role/type is consistent where a reliable check exists.

A missing image does not erase its acquisition, frame identity, model assessment, or human review. Reacquisition creates a new acquisition/artifact record and preserves historical provenance.

## 5. Read-only verifier

The verifier must never repair data. It should emit structured findings with a stable code, severity, record identity, and actionable explanation.

### Database
- SQLite `integrity_check` and `foreign_key_check`;
- supported schema version and migration history;
- required schema objects for that version.

### Source
- active source revision belongs to the project and is verified;
- a current location exists;
- source is readable and matches stored size/fingerprint;
- stream metadata is internally consistent.

### Frames and model processing
- sealed frame-set count and semantic hash match stored values;
- each invocation frame pins an acquisition for the same canonical frame and source revision;
- assessed invocation frames have valid model assessments;
- completed coverage resolves to an assessed frame in the same run and input set;
- completed model runs meet their declared coverage policy (policy remains to be specified).

### Human review and Handoff
- review scopes reference exact immutable target/taxonomy revisions;
- human assessment supersession chains are linear;
- ready Handoff count/hash and range provenance match;
- analysis-origin frames have range provenance;
- selected range entries contribute expected frames;
- finalized Block Builder decisions cover every Handoff frame exactly once.

### Pass 2
- Pass 2 pins a ready Handoff and finalized Block Builder revision;
- boundary tasks belong to that Handoff;
- vision results originate from the vision model run attached to that Pass 2 run;
- cut intervals reference matching start/end results and satisfy half-open interval ordering.
- When installed, the [opt-in editorial extension](project-database-pass2-editorial-contract.md)
  has separate decode and result pins. It verifies the ambiguity index, decode
  links, actual successor or EOS evidence, finalized decisions, and persisted
  executable intervals. Later ambiguity can make an existing result ineligible
  for export while preserving its recorded provenance.

### Artifacts and recovery
- required artifacts pass containment, size, and digest checks;
- reconstruction dependency graph is acyclic;
- required outputs have sufficient recipes/dependencies;
- unfinished operations and staging artifacts are reported, never automatically cleaned up.

## 6. Verify versus rebuild

Verification is read-only. Rebuilding is a separate explicit action:
1. identify the missing/corrupt artifact and selected recipe;
2. validate all inputs before work begins;
3. write to a new staging path;
4. verify the new output;
5. publish without silently overwriting a valid artifact or authoritative record;
6. record a new artifact/version while preserving prior history;
7. remain resumable or safely discardable after interruption.

## 7. Policy decisions still required

1. **Source fingerprint:** specify a fast deterministic fingerprint (size plus fixed sampled byte ranges) and when full-file SHA-256 is required. Sampling offsets must be deterministic and include file boundaries. A sampled fingerprint is a practical relocation check, not proof of full-file equality.
2. **Path semantics:** confirm `source_media_revision.original_path` is import-time provenance only. Current/alternate locators belong in `source_media_location`; consider renaming the field to `initial_path`.
3. **Run completion:** define whether a completed model run requires every input frame to reach a terminal state and how intentional skips/unsupported frames are represented.
4. **Required artifact roles:** define which evidence images, clips, reports, and previews are mandatory at each workflow stage.
5. **Hash evolution:** any change to canonical fields or serialization requires a new hash version, never silent recomputation under the same version.
6. **Verification depth:** consider fast structural verification as the default and a separate deep mode for full artifact hashing, particularly for large 4K projects.

Until these choices are approved, policy-dependent checks should be reported as warnings or unsupported checks rather than guessed.
