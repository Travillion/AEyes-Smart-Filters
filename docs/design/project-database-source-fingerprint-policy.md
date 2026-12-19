# AEyes Project Database v1 — Source Fingerprint and Location Policy

**Status:** `sampled-sha256-v1` and verified source relocation are implemented and covered by the current cross-platform test suite. New source-revision creation for a different encode remains to be implemented.

## 1. Path is a locator, not identity

The source revision represents one exact movie encode. Its path is only one way to locate it.

- `source_media_revision.original_path` preserves import-time path provenance.
- `source_media_location` stores current and alternate paths.
- A source revision may have multiple location rows, but at most one is current.
- A move updates location records only after the candidate file is verified against the existing source revision.
- A file that does not match is not a relocation. It must be registered as a new source revision; that operation is the next source-lifecycle feature.
- Modification time is a stability diagnostic, never source identity proof.

This supports drive-letter changes, folder reorganizations, and restored backups without silently reusing analysis from a different encode.

## 2. Implemented sampled fingerprint v1

The implementation uses a fixed sample block size of 65,536 bytes.

1. Read the file size (N). Reject empty/unreadable files.
2. If N is at most one block, read the entire file once at offset 0.
3. Otherwise select 10 offsets: 0, N-B, and eight interior offsets at floor(i(N-B)/9), i=1,...,8.
4. Deduplicate offsets, sort ascending, and read exactly B bytes at each offset.
5. Hash a domain/version marker, file size, each offset, each sample length, and sample bytes using SHA-256.
6. Store algorithm `sampled-sha256-v1`, file size, and digest. Full SHA-256 is optional.

The implementation is in `src/aeyes/project/fingerprint.py`. It uses one open file handle and checks file metadata before and after reading. Project creation and relocation also compare file snapshots across probing/fingerprinting and before commit. If the file changes during an operation, the attempt is rejected.

This is a fast relocation/change detector, not proof that every byte is identical. A deliberately modified unsampled region can evade it.

## 3. Full-file verification

- Full SHA-256 is available during initial project creation with `--full-source-hash`.
- Full-file hashing remains opt-in because it requires reading the entire movie.
- If a source revision has a stored full digest, relocation automatically recomputes and checks it in addition to the sampled fingerprint.
- If no full digest is stored, relocation reports/uses sampled verification only.
- The verifier reports whether full digests were skipped in standard mode; deep verification checks stored full digests.
- The source revision's identity digest is immutable. Verification does not silently rewrite it.

## 4. Implemented relocation behavior

```powershell
aeyes project relocate "Alien.aeyes" --source "E:\\Movies\\Alien.mkv"
```

The relocation service:
- resolves the candidate path and verifies that it is a regular file;
- checks the source revision's status and supported fingerprint algorithm;
- verifies size and sampled fingerprint, plus full SHA-256 if stored;
- records a new or reactivated location and marks the previous current location non-current;
- retains old location rows as history;
- preserves the source revision ID and all analysis references;
- uses a savepoint when called inside a caller-owned transaction, and does not commit that outer transaction.

A mismatch raises `SourceIdentityMismatchError` and leaves the database unchanged. The database enforces one current location per source revision and one row per source revision/path pair. Current locations require a verification timestamp and a verified source revision.

## 5. Filesystem and artifact safety

- Source media paths are external user-selected locators; they are not constrained to the managed artifact directory.
- Managed artifacts use relative paths under the default sibling `<project-stem>.assets` directory, or an explicit `--assets-root` override.
- The verifier rejects absolute/UNC paths, traversal, symlink/reparse escapes, non-files, and byte-length mismatches.
- Missing/unavailable external artifacts are reported; they do not erase historical analysis/review records.

## 6. Remaining decisions and implementation

1. Whether the 10 × 64 KiB sample budget should become configurable. Keep the current deterministic policy until evidence supports changing it.
2. Whether full SHA-256 should ever become the default for new imports. Current behavior is opt-in.
3. Whether verification events need a dedicated append-only table. Current implementation records the latest verification timestamp on each location row; historical location rows remain preserved.
4. Implement explicit new-source-revision registration for a changed encode, with supersession ordering and active-revision update. A candidate that matches the current identity should use relocation instead.

## Validation

The source fingerprint, project creation, and relocation paths are covered by the 80-test focused suite, which passes on Windows and Ubuntu with Python 3.12. The full repository suite also passes on Ubuntu/Python 3.12 with FFmpeg.
