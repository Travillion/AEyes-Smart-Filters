# Project database production closeout

## Baseline and audit

The starting branch head was `51f601f`. The Ubuntu and Windows workflows
passed on that revision. Earlier red runs from `10f3d8c` were superseded by
`d1c322c` and the green head. Carry forward the recorded workstation
qualification for native DSA, source and asset relocation, source-change
acceptance, scene rename, review and snapshots, Trash, Pass 2 and Movie EDL.
The earlier handoff's targeted follow-ups are retained as procedures where
a standalone result was never reported. They do not reopen the accepted
integrated production path.

| Severity and status | Audit evidence and production impact |
|---|---|
| High, addressed | The database held substantial durable work with no application-level online copy or pre-purge backup. `backup.py` copies a committed snapshot through SQLite. Trash reserves the writer before the copy and cancels deletion if publication or rotation fails. The restored fixture reopens review and reproduces the Movie EDL from stored imports and results. |
| Medium, addressed | Scene export and preview had weaker directory checks than Movie EDL. A preview rendering over an existing destination could lose another writer's intervening changes. Scene outputs and preview now pin the destination directory, check the target, and use exclusive creation for a previously vacant path. Direct preview also protects the verified input. |
| Medium, tracked | Explicit replacement still relies on a final destination check followed by atomic rename. An unrelated process can change a file in the final interval between those operations. Default to a fresh output path when another process may write the target. |
| Low, tracked | Output publication and receipt commits are separate. A process exit can leave a complete output without an Artifacts listing. Check the chosen destination before retrying. |
| Low, tracked | Trash deletes some older view-scoped JPEG copies before the transaction commits. Rollback can leave a missing regenerable image while the durable work remains, and shared canonical snapshots are outside those view-scoped removals. Preserve the source for replay. |
| Current limits | Pass 2 covers the primary stream. Ambiguous occurrence identity, mismatched pinned reference bytes and unresolved terminal cuts fail closed. Legacy-linked review can still need the original archive. Native Pass 1's single-window editor is technically usable and remains deferred for everyday workflow improvements. |

The review traced the transaction and worker boundaries in `source.py`,
`native_worker.py` and the native DSA and Pass 2 execution paths. Source
acceptance binds the user's reviewed file snapshot to a locator and keeps
prior evidence. Leases and committed checkpoints fence resumed workers.
Review writes compare displayed heads before appending decisions. Saved
Block Builder revisions keep independent analytical and review pins.
`snapshots.py` uses canonical frame ownership and checks other references
before removing shared bytes. `trash_purge.py` verifies dependencies within
the write transaction, and `movie_composition.py` retains imported bytes,
result pins and immutable recipes. Generated tests exercise rollback,
reopen, interruption, shared images, stale Trash and offline composition
rebuilds.

The closeout adds no schema migration. Native records remain readable in
existing production v1 files. The existing writer supplies missing supplemental guards to original v1
projects on the connection. The backup preserves the original file schema.
Keep verified backups before upgrades. Publishing a future version that
changes the persistent schema requires a tested pre-migration gate, including
failure and rollback coverage, under D-030.

[Baseline Ubuntu and database workflows](https://github.com/Travillion/AEyes-Smart-Filters/actions/runs/51990028247) ·
[Baseline Windows and NTFS workflow](https://github.com/Travillion/AEyes-Smart-Filters/actions/runs/51990028246)

## Legacy dependency and retirement assessment

| Relationship | Current boundary |
|---|---|
| Shared implementation required | Native workflows reuse analysis prompts, review servers and interfaces, Block Builder logic, the Pass 2 boundary engine, and decoder and rendering tools from the analysis package. Keep these shared components. Native completed DSA needs no legacy run directories. |
| Useful compatibility | Dashboard bridge entry points validate legacy directories and manifests before opening file-backed review. Mirrored Pass 1 and DSA evidence, read-only comparison, and explicit reconstruction keep older work accessible. These paths need the relevant original external files. |
| Historical candidates | Legacy archive/manifest writers, JSON review and revision stores, and legacy Pass 2 launchers are candidates only after callers and retained projects have a supported replacement. Their stored evidence remains valuable for parity and recovery. |
| Transition gates | Inventory real legacy callers and projects, define export and rollback procedures, preserve provenance, qualify native Pass 1's practical editorial path and the relevant hardware workflow, and obtain explicit approval for each default or retirement change. Decide historical backfill and retention separately. |

Keep the current defaults and compatibility readers through integration.
Once the native Pass 1 workflow meets its acceptance criteria, propose
cutover for one writer at a time. Retire writer entry points only after
parity and rollback are demonstrated, then revisit remaining readers based
on retained projects. [Authority transition](project-database-authority-transition.md)

## Focused Windows acceptance

Use a disposable project on local NTFS with one completed reviewed scene,
a saved Block Builder revision and a saved Movie EDL containing an imported
contribution. Use disposable media and asset paths.

1. Open Movie and take a backup while the dashboard is idle. Edit the suggested
   name and select a different directory. Verify the success path, then try
   the identical destination and confirm the backup's SHA-256 is unchanged.
2. Take another backup while an analysis is active on the scratch project.
   Confirm the running project can continue committing coverage. Restore the
   copy to a new folder with the expected project ID. Review its saved state
   and confirm that a captured running checkpoint has no live owner.
3. Open the restored project with an empty assets folder. Reopen Human Review
   and the saved Block Builder revision. Move the test import aside and export
   the saved Movie EDL to a fresh path. Compare it byte-for-byte, or with
   `Get-FileHash`, against the original export. Relink dedicated assets and
   regenerate one JPEG using the verified source.
4. On the scratch project, permanently delete a disposable unpinned Trash
   item and confirm the displayed protective copy contains the item. Block
   the protective directory with a disposable file and retry with another
   item. Verify the failure leaves the item in Trash. Render a preview to a
   fresh directory and check that a declined replacement preserves the file.

[Backup and restore commands](../project-workflow.md#back-up-and-restore)

## Integration

The remaining physical gate is the focused Windows backup, restore and
affected destination checks above. Playback investigations, Pass 1 interface
work and authority changes are independent. Review the feature branch
against the current main, require green Ubuntu and Windows runs, and obtain
approval before opening the PR. Preserve the documented staged authority
transition and carry the Windows results into the handoff before merge.
