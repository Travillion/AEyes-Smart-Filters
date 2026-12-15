# Directed Scene Chronological Analysis View

The chronological analysis view is an additional, read-only tool. It does not replace or modify the existing Directed Scene Review interface, its flagged/cleared/unassessed groups, or its human-review actions.

## Launch

Install the updated project in editable mode so the new console command is registered:

\`\`\`powershell
pip install -e .
\`\`\`

Launch with one run:

\`\`\`powershell
aeyes-directed-analysis "D:\Temp Projects\ALIEN\directed-scene-test-001\runs\gemma-batch4"
\`\`\`

Compare multiple runs by repeating \`--compare-run\`:

\`\`\`powershell
aeyes-directed-analysis "D:\Temp Projects\ALIEN\directed-scene-test-001\runs\gemma-batch4" \`
  --compare-run "D:\Temp Projects\ALIEN\directed-scene-test-001\runs\gemma-batch8" \`
  --compare-run "D:\Temp Projects\ALIEN\directed-scene-test-001\runs\gemma-batch12" \`
  --compare-run "D:\Temp Projects\ALIEN\directed-scene-test-001\runs\qwen-batch4" \`
  --compare-run "D:\Temp Projects\ALIEN\directed-scene-test-001\runs\qwen-batch8" \`
  --compare-run "D:\Temp Projects\ALIEN\directed-scene-test-001\runs\qwen-batch12"
\`\`\`

The first positional run is the primary run. Its canonical image files are used for the snapshots. Every additional run is loaded as a model-result overlay.

## Compatibility and alignment

Runs are aligned by canonical \`frame_key\`, not by approximate timestamp. Every loaded run must match the primary run's:

- Archive ID and movie fingerprint.
- Scene ID and exact scene start/end.
- Sampling rate.
- Complete set of canonical frame keys.
- Requested/actual timestamps, decoded PTS, and time base for every frame.

Runs with different canonical frames are rejected instead of silently dropping or nearest-matching frames. Batch size and model identity may differ. Batch boundaries are taken from each run's actual \`batch_index\` values.

## Human decisions and error highlighting

The view reads human decisions from the \`review/decisions.json\` files of all loaded runs. This lets a label created in the existing review workflow appear in the analysis view without creating a second set of labels.

If loaded runs contain different human labels for the same canonical frame, the view marks that frame as a human-label conflict. It does not choose one label or overwrite either file. Reconcile the conflicting labels in the existing review workflow before relying on the comparison.

Each frame card displays its snapshot, timestamp, human decision, and every loaded run's model decision and explanation. The view can filter to false positives, false negatives, agreements, unreviewed frames, model-unassessed frames, or conflicting human labels. Filtering never changes chronological ordering.

The view is read-only: it does not expose human-decision controls, change classifications, write review files, or modify model results. Continue to use \`aeyes-directed-review\` for the established flagged/cleared/unassessed human-review process.

## Local-only behavior

The analysis server binds to \`127.0.0.1\`, uses a random per-session token, and serves the canonical snapshots from the selected local run archive. No movie frames or run data are uploaded to a remote service.
