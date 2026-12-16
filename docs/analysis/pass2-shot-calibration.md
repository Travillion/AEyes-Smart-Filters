# Pass 2 hard-cut calibration

## Goal

Calibrate the deterministic shot-boundary detector primarily for **hard-cut recall** using an existing canonical directed-scene frame archive. This is a focused experiment, not an exhaustive labeling project.

The calibration tool reads the archived JPEGs and their recorded PTS/time-base metadata. It does not decode the movie, call Ollama, modify the archive, or change Pass 2 runtime behavior.

## 1. Create an archive-bound reference

Create a reference file once for the canonical archive:

```powershell
python tools/calibrate_shot_detection.py --archive-manifest "D:\Temp Projects\ALIEN\directed-scene-test-001\archive-manifest.json" --init-reference "D:\Temp Projects\ALIEN\directed-scene-test-001\hard-cut-reference.json"
```

The reference is bound to the archive ID and movie fingerprint. It contains two annotation lists:

- `hard_cuts`: verified hard cuts, each represented by the **actual_timestamp of the first archived frame showing the new shot**.
- `reviewed_false_positives`: detector candidates that have been inspected and confirmed not to be hard cuts.

Add only genuine hard cuts to `hard_cuts`. A minimal entry looks like:

```json
{
  "timestamp": "4920.25",
  "note": "Optional short description"
}
```

Use timestamps from the archive manifest's `frames[].actual_timestamp`, not rounded display times or requested timestamps. Do not label every non-transition. The existing Directed Scene Review interface can be used to inspect the chronological archive; record only clear hard cuts.

## 2. Run calibration

```powershell
python tools/calibrate_shot_detection.py --archive-manifest "D:\Temp Projects\ALIEN\directed-scene-test-001\archive-manifest.json" --reference "D:\Temp Projects\ALIEN\directed-scene-test-001\hard-cut-reference.json" --output "D:\Temp Projects\ALIEN\directed-scene-test-001\shot-calibration.json"
```

Defaults match the current prototype:

- Two context frames per side.
- 32 histogram bins.
- Minimum change score: 0.42.
- Maximum within-shot side change: 0.14.
- Minimum consistency ratio: 3.0.
- Match tolerance: 0.25 seconds (one interval at the archive's 4 fps sampling rate).

The detector computes adjacent-frame metrics once, then evaluates each candidate boundary with the same context policy as the Pass 2 prototype.

The command writes both a machine-readable JSON report and a compact HTML report beside it.

## 3. Review only the extra accepted candidates

The report lists accepted transitions that did not match a labeled hard cut. These are **unreviewed**, not automatically false positives.

For each candidate:

- If it is a genuine hard cut, add its timestamp to `hard_cuts`.
- If it is not a hard cut, add its timestamp to `reviewed_false_positives`.

Rerun calibration after updating the reference. This makes the review effort proportional to the detector's extra accepted candidates rather than requiring a frame-by-frame negative annotation pass.

## Metrics and interpretation

- **Recall** is matched labeled hard cuts divided by all labeled hard cuts.
- **Reviewed precision** is matched detections divided by matched detections plus explicitly reviewed false positives.
- Unmatched accepted detections that have not been reviewed are excluded from precision. The report lists their count and timestamps separately.
- Matching is one-to-one: it maximizes the number of matches within tolerance, then minimizes total timestamp error. One detection cannot satisfy two reference cuts.
- A labeled cut with no matching detection is reported as missed.

A positive-only reference set measures recall but cannot establish precision by itself. Reviewed precision remains provisional until the unmatched accepted candidates have been inspected. Do not interpret a small single-scene sample as a statistically conclusive threshold calibration.

## Scope and next validation

This first stage measures the existing 4 fps archive. It is useful for repeatable initial calibration, but a hard cut can fall between sampled frames and the exact transition instant is quantized by the archive cadence.

After the detector behaves well on the labeled archive cuts, validate those same boundaries against densely decoded raw-video frames. That second stage should establish frame-accurate transition timestamps and expose cuts that the 4 fps archive could not represent.

This tool is an offline calibration harness only. It does not alter the detector thresholds, Pass 2 planner, KEEP barriers, or production handoff.
