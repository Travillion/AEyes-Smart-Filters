# Pass 2 hard-cut calibration

## Goal

Calibrate the deterministic Pass 2 shot-boundary detector primarily for **hard-cut recall** using an existing canonical directed-scene frame archive. The workflow uses the archived images directly; no movie decoding or Ollama inference is required.

## 1. Visually label the archive

Launch the local hard-cut review interface:

```powershell
aeyes-shot-review --archive-manifest "D:\Temp Projects\ALIEN\directed-scene-test-001\archive-manifest.json"
```

Or, from a development checkout:

```powershell
python -m aeyes.analysis.shot_calibration_review_server --archive-manifest "D:\Temp Projects\ALIEN\directed-scene-test-001\archive-manifest.json"
```

The interface opens in your browser and displays the canonical frames in chronological order.

- **Mark hard cut** on the first archived frame showing a new shot.
- Detector candidates are highlighted and can be viewed separately.
- **Mark not a cut** records a detector candidate as a reviewed false positive.
- Selections are saved immediately to `hard-cut-reference.json` beside the archive.
- Existing selections are restored when the interface is reopened.
- The timestamp saved is the exact `actual_timestamp` from the selected archive frame.

You do not need to edit JSON or convert timestamps. You only need to mark genuine hard cuts and review the detector's accepted candidates. The reference file is archive- and movie-fingerprint-bound.

To use a different reference path, add `--reference "path\to\reference.json"`.

## 2. Run calibration

After labeling, run:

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

The detector computes adjacent-frame metrics once, then evaluates each candidate boundary with the same context policy as the Pass 2 prototype. The command writes a machine-readable JSON report and a compact HTML report beside it.

## Metrics and interpretation

- **Recall** is matched labeled hard cuts divided by all labeled hard cuts.
- **Reviewed precision** is matched detections divided by matched detections plus explicitly reviewed false positives.
- Unmatched accepted detections that have not been reviewed are excluded from precision and listed separately.
- Matching is one-to-one: it maximizes the number of matches within tolerance, then minimizes total timestamp error.
- A labeled cut with no matching detection is reported as missed.

A positive-only reference set measures recall but cannot establish precision by itself. Reviewed precision remains provisional until unmatched accepted candidates have been inspected. Do not interpret a small single-scene sample as a statistically conclusive threshold calibration.

## Scope and next validation

This first stage measures the existing 4 fps archive. A hard cut can fall between sampled frames, so the exact transition instant is quantized by the archive cadence.

After the detector behaves well on the labeled archive cuts, validate those same boundaries against densely decoded raw-video frames. That second stage should establish frame-accurate transition timestamps and expose cuts that the 4 fps archive could not represent.

This is an offline calibration harness only. It does not alter detector thresholds, the Pass 2 planner, KEEP barriers, or production handoff.
