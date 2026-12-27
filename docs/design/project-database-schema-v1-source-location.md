# AEyes Project Database v1 — Source Location Integrity

**Branch:** `feature/project-database-foundation`  
**Status:** implemented in the reconstructed package and covered by cross-platform tests.

## Identity and location

A source revision is the identity of a particular movie encode. Its file path is only a locator. A source revision may have multiple historical locations, but at most one location per revision may be marked current. Location rows are append-only with respect to identity: a path is never rewritten; a move creates or reactivates a location row.

The schema enforces:
- One current location per source revision with a partial unique index.
- One location row per source revision/path pair.
- A current location must have a verification timestamp and belong to a verified source revision.
- An active or current source revision cannot become unverified.
- Historical non-current locations remain recorded.

## Relocation behavior

`relocate_source_location()` and the CLI command verify that a candidate file represents the same source revision before changing the current locator:

```powershell
aeyes project relocate "Alien.aeyes" --source "E:\\Movies\\Alien.mkv"
```

The operation:
1. Resolves the new path and snapshots file identity metadata.
2. Recomputes the stored sampled fingerprint and compares file size and fingerprint.
3. If the source revision has a stored full SHA-256, recomputes and verifies that digest too.
4. Adds or reactivates the new location, marks the previous current location non-current, and preserves both records.
5. Rechecks file stability before committing.

A mismatch raises an error and leaves the database unchanged. The operation preserves the source revision ID, so all prior frame identities, assessments, and analysis runs remain attached to the same source. It uses a savepoint when called inside an existing transaction and does not commit the caller's transaction.

The relocation operation does not silently create a new source revision. Handling a different encode is a separate explicit operation and remains the next source-lifecycle feature.

## Validation

The focused project foundation suite currently contains 80 tests and passes on Windows and Ubuntu with Python 3.12. It includes successful relocation, location-history preservation, mismatch rejection, full-digest checking, and caller-transaction preservation.
