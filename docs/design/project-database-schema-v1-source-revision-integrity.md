# AEyes Project Database v1 — Source Revision Integrity

**Branch:** `feature/project-database-foundation`  
**Status:** scratch prototype validated; repository source integration remains pending.

The project/source relationship now has two additional protections:

- A project's active source revision must be verified before it can be selected as active.
- A new source revision may supersede only an earlier revision in the same project; self-supersession and forward references are rejected.

Video stream average-rate numerator and denominator must also be either both absent or both positive, avoiding incomplete rational metadata.

The isolated prototype suite now passes **38 tests**, including active-source verification and source-revision supersession ordering. Repository runtime code and current movie workflows remain untouched.
