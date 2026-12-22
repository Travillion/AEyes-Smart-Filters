# Open one AEyes project

**Read-only entry point approved and implemented.** Open a project with
`aeyes project open PROJECT.aeyes` or list the same stable IDs with
`aeyes project list PROJECT.aeyes`. Use the
current review interfaces for edits. Preserve the files that current commands
use for analysis, resume, review, and export until each workflow has a verified
replacement.

## User workflow

1. Open the movie’s `.aeyes` file. Show its display name, the active source
   revision, other registered encodes, and the availability of their latest
   verified locations. Show movie assets relative to the default sibling
   `<project>.assets` or an explicitly supplied root. Keep historical paths and
   show missing media alongside the analyses it belongs to.
2. Select a directed scene or Pass 1 scan. A scene shows its description,
   exact target revision, source stream and model runs. A Pass 1 movie scan
   shows its window plan, actual coverage and attempts. Group projected windows
   under their legacy run identity. An unassessed window is visible as incomplete.
   Open the appropriate existing browser review with the chosen run. Display
   whether its live files are present and whether its database copy matches.
3. Open a saved Block Builder revision or completed Pass 2 result by ID.
   Show the pinned source, model run and human revision alongside the exact
   interval result. Existing Block Builder saves are listed separately by
   revision. Archived revisions remain visible when a newer review exists.
   Cross-scene disagreements remain attached to their original scopes.
4. In each result, show available artifacts and what can be rebuilt, with
   required inputs and blocked reasons. Rebuild is explicit, records provenance
   and uses a new destination. Keep exact interval JSON, approximate transcoded
   previews, and faithful Kodi EDL translation under D-017.
5. Offer **Relocate source** when media moves and **Verify project** from the
   same view. Relocate checks identity, shows the revision being updated and
   retains locator history. Show a different encode as a distinct revision
   available through **Add source**. Verification is read-only and separates
   database validity, media availability and asset availability.

## Connect the existing surfaces

| Project view | Existing entry points and data |
|---|---|
| Project and source | `aeyes project report/verify/create/relocate/add-source`, source revisions, video streams, and locations |
| Directed scenes | DSA writer, archive and run parity, archive-local reviews and the directed review server |
| Pass 1 scans | Saved v3 plan and run checkpoints, shared scan/model/frame coverage, existing Pass 1 review server |
| Editorial revisions | Sealed Handoff and Block Builder records plus original revisions; existing directed review editing surface |
| Completed Pass 2 | Qualified result IDs, exact export, EDL and explicit preview through `aeyes-project-pass2` |
| Assets and rebuild | Artifact catalog, planner and trusted Pass 2 JSON executor, current source resolver and verifier |

The current report is mostly counts. Add a listing API and render those results
in one read-only command before choosing an app shell. List by stable IDs, use
the copied originals to identify legacy dependencies, and link out to the
current interfaces when the selected files are present and verified. Provide
explicit selection of a legacy directory when the current DB cannot locate it.
If persisted state cannot identify a legacy run, report that gap without
auto-scanning or claiming the run. Later, store verified portable locators where
a workflow really requires them. Keep a single database, the sibling asset
root and existing commands as the first implementation.

## File authority during qualification

| File family | Current authority | Conditions for eventual disposal |
|---|---|---|
| Source movie | Authoritative media and stream timing for reacquisition | Keep a verified copy of the registered revision |
| DSA archive manifest, scene spec, run manifest and attempt responses | Exact acquisition, submitted bytes’ digests, instructions, outcomes and resume state | Keep equivalent original data and operative checkpoints through a reviewed migration |
| DSA archive JPEGs | Original submitted image bytes. Retain acquisition provenance, digests, ordered submitted slots and model responses as durable evidence | File disposal requires a separate retention decision. Visual review may explicitly regenerate a usable frame from qualified source evidence, even when its bytes differ |
| DSA and Pass 1 review decisions | Authoritative human edits, corrections and independent scopes | Verify complete history and a shared writer, then review transfer of authority |
| Pass 1 window results, attempt records and run manifest | Exact findings, model evidence, submission and window/session state | Preserve original model and plan evidence and verify database-driven resume |
| Pass 1 review PNGs and movie thumbnails | Rebuildable display caches | Validate reacquisition from the pinned source, PTS and decoder provenance |
| Handoff, Block Builder revisions and human-reference exports | Saved intent and per-block settings drive current Pass 2 | Preserve finalized revision provenance and verify the existing workflow against reopened database revisions |
| Pass 2 run manifest and block JSONs | Exact legacy evidence, inputs and resumable block state | Verify equivalence of result, boundary evidence and checkpoints before transferring authority |
| Pass 2 summaries, transcoded previews, exact JSON exports, Kodi EDL | Derived result files with downstream consumers | Rebuild from a pinned result; protect actual user destinations and preserve D-017 |

## Review gate

The composite generated regression exercises two source revisions with missing
media, two independent directed scenes, partial Pass 1 coverage, missing frame
files and multiple saved revisions. An explicit regeneration returns a separately
labeled JPEG with its own digest and a checked comparison to the original when
available. It never changes the original acquisition, model, review or editorial
records. Retained review and analysis data remain accessible when a qualified
editor still requires original evidence files.

Review the [staged authority proposal](project-database-authority-transition.md)
before any ownership change. Combining scopes and resolving conflicting
observations require separate editorial approval.
