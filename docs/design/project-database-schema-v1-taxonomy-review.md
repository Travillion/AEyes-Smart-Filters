# AEyes Project Database v1 — Taxonomy Scope Verification

**Branch:** `feature/project-database-foundation`  
**Status:** isolated prototype validation; repository integration remains pending.

A focused review-scope test now exercises the optional taxonomy hierarchy used by human review:
- a subcategory review scope is accepted when the subcategory belongs to the exact selected category and taxonomy revision;
- the same subcategory is rejected when paired with a different category, even when that category belongs to the same taxonomy revision.

The isolated schema suite now passes **29 tests**. This remains scratch-only; the actual repository package and full AEyes suite have not yet been changed or run for this work.
