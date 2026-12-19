# AEyes Project Database v1 — Source Location Integrity

**Branch:** `feature/project-database-foundation`  
**Status:** isolated prototype validated; repository source integration remains pending.

Source revisions may have multiple historical locations, but each source revision may have at most one location marked current. A location cannot be marked current until the associated source revision has been verified. Old/non-current locations remain available as history and do not alter source identity.

The isolated prototype enforces the single-current-location rule with a partial unique index and the verified-source requirement with INSERT and UPDATE triggers.

The scratch suite now passes **36 tests**, including checks for duplicate current locations and current locations attached to unverified source revisions.

This does not change repository runtime code or existing movie workflows.
