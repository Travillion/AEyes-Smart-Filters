# AEyes Project Database v1 — Source Fingerprint and Location Policy

**Status:** sampled fingerprint v1 implemented in the new project package; execution and Windows/Python 3.12 validation pending. No existing source workflow changes have been made.

## 1. Path is a locator, not identity

The source revision represents the exact movie encode. Its path is only one way to locate it.

- `source_media_revision.initial_path` (or the existing `original_path`, if retained) is import-time provenance: where the source was first registered.
- `source_media_location` stores current and alternate paths/URIs.
- Moving a file updates location records only after the candidate file is verified against the existing source revision.
- A file that does not match is not a relocation. It must be registered as a new source revision, optionally superseding the old one.
- Modification time is a diagnostic hint and must never be used as identity proof.

This supports external-drive letter changes, folder reorganizations, and restored backups without silently reusing analysis from a different encode.

## 2. Fast sampled fingerprint v1

For large UHD files, a quick deterministic fingerprint is useful during import and relocation. Proposed algorithm:

1. Read the file size (N). Reject empty/unreadable files.
2. Use a fixed sample block size (B = 65,536) bytes.
3. If (N <= B), read the entire file once at offset 0. Otherwise select 10 unique offsets:
   - offset 0;
   - offset (N-B);
   - eight interior offsets at floor(i(N-B)/9) for i=1,...,8, using integer arithmetic.
4. Deduplicate offsets, sort ascending, and read exactly (B) bytes at each offset.
5. Hash a domain/version marker, file size, each offset, each sample length, and each sample's bytes using SHA-256.
6. Store algorithm identifier `sampled-sha256-v1`, file size, digest, and optional diagnostic mtime.

The implementation must calculate offsets deterministically with integer arithmetic and explicitly test small files, files just over one block, duplicate offsets, sparse files, and files whose size changes during reading. If the size changes during fingerprinting, abort and retry rather than recording a mixed snapshot.

This is a relocation/change detector, not proof that every byte is identical. A deliberately modified unsampled region can evade it.

## 3. Full-file verification

Support an optional full SHA-256 digest for stronger identity assurance.

- Full hashing should be available at import and on demand.
- A source revision with a full digest can be matched cryptographically against a relocated candidate, subject to the usual assumptions of SHA-256.
- If only the sampled fingerprint is available, label the result as sampled verification rather than implying full-file equality.
- Do not silently upgrade a source revision's identity by changing its digest. Record the full digest as additional verification metadata or an immutable verification event.

A practical default is sampled verification for routine discovery/relocation and explicit deep verification for high-assurance checks or before a user-selected archival/export workflow. The verifier should expose the verification level in its report.

## 4. Race and filesystem safety

- Open the file once and fingerprint through the same file handle.
- Capture size and high-resolution metadata before and after sampling; if size or stable file identity changes during the operation, fail the attempt.
- Where supported, use file descriptor metadata to detect replacement while open.
- Treat inaccessible/network/offline locations as unavailable, not mismatched.
- Do not follow a path outside a configured asset root when resolving managed artifacts; source media paths are external user-selected locators and need their own explicit policy.

## 5. Open implementation decisions

1. Whether the proposed 10 × 64 KiB sampling budget is sufficient, or whether a configurable number of blocks is desirable.
2. Whether a full SHA-256 should be calculated automatically for new source imports despite the cost of reading an entire 4K movie.
3. Whether verification events should be stored in a dedicated append-only table or represented through source-location verification metadata.
4. Whether source relocation should require only sampled match or require full digest when one exists.

Until these choices are approved, retain both the sampled fingerprint and optional full digest fields in the schema design, and make verification reports state exactly which check was performed.


## Initial implementation note

The fresh reconstruction implements `sampled-sha256-v1` in `src/aeyes/project/fingerprint.py` using one open file handle, the proposed 65,536-byte block size and deterministic boundary/interior offsets, file metadata checks before and after reading, and optional full SHA-256. Full-file hashing is opt-in. The implementation is not yet runtime-tested; do not treat it as validated until the focused tests run on Python 3.12 and Windows.
