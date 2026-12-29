# AEyes production workflow backlog

DSA remains the primary production workflow. Items 1 through 3 are implemented. Their regression criteria remain below.
The current workstation status is in the handoff. Comprehensive Pass 1 Block Builder
redesign remains deferred. Work within the existing project database, source
verification, immutable revision, and provenance contracts.

## 1. Full scene revision editing

Expand **Revise scene** for prepared scenes and saved preparations. Prepopulate
the name, start and end, category, description, instructions, exclusions, sampling
rate, image extraction decoder, and occurrence indexing decoder. Use the same
validation and compatible decoder choices as scene creation. Retain the pinned
source revision and any applicable settings outside the form.

Saving creates a new scene revision through the existing preparation flow.
Preserve the original definition, analysis runs, review decisions, and editorial
history. Keep the revision link so Movie EDL can identify alternative results
and continue to regenerate earlier saved compositions.

The current revision service copies the preparation definition and edits its
bounds. Extend that path. Reuse verified occurrence evidence and compatible
acquisitions when source revision, stream, sampling range and schedule, decoder
provenance, and image encoding agree, or when exact per-frame compatibility can
be demonstrated. A title or prompt change alone should require no repeat image
extraction when compatible bytes are present. Pin the new filter definition
and keep reuse of pixels independent of any reuse of model or human decisions.
Target missing images for reconstruction and qualify incompatible inputs
through the existing path.

**Regression coverage**

- Open both a prepared scene and a pending preparation and verify all existing values.
- Exercise each editable field, invalid bounds and incompatible decoder choices.
- Save a prompt-only revision and verify acquisition reuse with no image extraction.
- Change sampling inputs or decoder and verify compatibility is checked before reuse.
- Reopen the original run, decisions, editorial result and saved Movie EDL.

## 2. Chronological group snapshot controls in DSA Human Review

Add **Regenerate frames** and **Delete frames** to each chronological group.
The group's frame keys define the selection. Reuse the explicit snapshot API
and progress controls. Default to hardware decoding and offer software.
Regenerate missing snapshots only, report exact progress, make each completed
image available immediately, and stop cooperatively while retaining completed
images.

Preserve D-026's explicit regeneration rule. Opening or expanding a group
reads available snapshots. D-029 governs storage ownership across views.
Confirmed deletion acts on the group's canonical frame IDs, so the same frames
also disappear from other views. Retain identical bytes while a distinct frame
still uses them, along with all model evidence, human review decisions and
editorial revisions. Conceal and Reveal remain independent UI actions.

**Regression coverage**

- Open a group with missing images and verify no regeneration request is sent.
- Trigger a group action and verify it sends only that group's frame keys.
- Mix available and missing snapshots and verify the progress total, incremental
  images, stop, and retry behavior.
- Verify deletion requires confirmation, leaves unrelated frames available,
  follows shared-frame rules across views, and preserves review and editorial history.

## 3. Collapsible Movie EDL section

Use the dashboard's existing disclosure and open-state tracking conventions
for Movie EDL. Keep a stable disclosure identity through rerenders. Preserve
the editor, including unsaved choices, across collapse, refresh and unrelated
actions. Keep the Movie EDL navigation link useful when the section is closed.

**Regression coverage**

- Verify open and closed states both survive a refresh and unrelated dashboard action.
- Collapse and reopen an editor with unsaved changes and verify its selections survive.
- Open Movie EDL from dashboard navigation and reach the existing composition.

## 4. Kodi playback investigation

The consolidated [Kodi playback optimization backlog](pass2-random-access-end-boundaries.md)
covers cut and commercial skip, random-access alignment, shared endpoints,
short cuts, and passthrough. Playback comparisons are independent of the
database closeout. D-017 applies.

## 5. Application-wide workflow defaults

Remember the preferred scene sampling rate, image decoder, occurrence
decoder, analysis model and batch size, Block Builder gap and visibility
preferences, Pass 2 settings, preview padding, and source verification policy.
Apply defaults to new work. Preserve the pins of existing runs and historical
revisions across preference changes.

## 6. Project-wide storage management

Implemented **Movie → Project storage**, the file manager shortcut and
confirmed cleanup of verified project snapshots. Shared JPEGs count once per
file. Source media, historical evidence, previews and external assets are
retained. [Windows project workflow](../project-workflow.md#manage-project-storage)

Database space reclamation remains deferred. Evaluate disk headroom,
reader and worker coordination, and verified backup if maintenance is
added.

## 7. Pass 1 integration and scene discovery

The native Pass 1 Block Builder is functional but impractical for everyday
use. Integrate Pass 1 evidence and editorial ranges into the practical DSA
Block Builder. Investigate using broad Pass 1 scans to find clusters that
can prepopulate directed scenes for focused DSA. Keep scan evidence and
new directed-scene review and provenance independent. Qualify the practical
flow before any default authority change.

## 8. Lower-priority audit follow-ups

- Medium. Explicit overwrite still leaves a small check-to-replace window
  for independent external writers. Evaluate platform support for stronger
  destination conditions if concurrent writes are a practical concern.
- Low. Explore reconciling a complete export without its database receipt
  after interruption. Preserve the file and use its digest to verify it.
- Low. Consider deferring removal of obsolete scoped JPEG copies until
  after Trash commit, with safe orphan detection. Durable evidence and
  shared frame ownership rules apply.
- Legacy retirement remains gated by practical native Pass 1 qualification
  and explicit authority-transition approval.
  [Closeout assessment](project-database-production-closeout.md#legacy-dependency-and-retirement-assessment)

## 9. Standalone indexing and thumbnail review

Implemented the standalone index build in Movie and the CLI. The regression
criteria cover both decoder routes, reuse, cancellation before publication,
and exclusion against automatic workers using the same index.

Implemented individual conceal/reveal, chronological group visibility,
and multi-selection for DSA Human Review and Block Builder. DSA supports
Flag, Clear, and Reset review for selected frames. Regression criteria cover
range selection, clear-on-filter and navigation, retention on in-view
refresh, conflict rejection, agreement statistics, and preservation of
snapshots and editorial history.

Physical acceptance remains to exercise the standalone Intel option, cancel
and retry, and verify reuse on a supported Windows workstation.

## Validation

For each implementation, add the focused coverage above, run applicable lint
and regression suites, and run the full suite and hosted Ubuntu and Windows
checks before closing the work. Investigate and resolve hosted failures on the
changed branch. Record implemented behavior, test results and remaining
workstation checks in the handoff. Use the decision log for material policy
decisions.


## Movie ASS physical playback qualification

Movie ASS v1 is implemented on `feature/movie-ass`. Generated libass
regressions exercise opacity, edges, aspect ratio, timing and dialogue layers.
Run the physical playback procedure on the Windows workstation and NVIDIA
Shield to qualify active track selection, HDR, audio passthrough, EDL
interaction, seeking and resume. Record device-specific results when confirmed.
[Acceptance procedure](movie-ass.md#physical-kodi-acceptance)
