from __future__ import annotations

import hashlib
import html
import json
import os
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import asdict
from decimal import Decimal, InvalidOperation
from fractions import Fraction
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image

from aeyes.analysis.shot_detection import (
    ShotBoundaryAssessment,
    ShotDetectionConfig,
    ShotDetectionStatus,
    assess_shot_boundaries,
)
from aeyes.video.sampler import SampledFrame


class ShotCalibrationError(ValueError):
    """Raised when a hard-cut calibration archive or reference is invalid."""


REFERENCE_SCHEMA_VERSION = "1.0.0"


def _decimal(value: Any, field: str) -> Decimal:
    try:
        result = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        raise ShotCalibrationError(f"{field} must be a finite decimal value.") from None
    if not result.is_finite():
        raise ShotCalibrationError(f"{field} must be a finite decimal value.")
    return result


def _read_object(path: Path, description: str) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ShotCalibrationError(f"Unable to read {description}: {exc}") from exc
    if not isinstance(value, dict):
        raise ShotCalibrationError(f"{description} must be a JSON object.")
    return value


def _atomic_json(path: Path, payload: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{path.stem}.", suffix=".tmp", dir=path.parent
    )
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="") as stream:
            json.dump(payload, stream, indent=2, ensure_ascii=False, allow_nan=False)
            stream.write(chr(10))
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary_name, path)
    finally:
        if os.path.exists(temporary_name):
            os.unlink(temporary_name)


def create_reference_template(archive_manifest_path: str | Path, output_path: str | Path) -> Path:
    """Create a minimal archive-bound reference file for verified hard-cut timestamps."""
    manifest_path = Path(archive_manifest_path).expanduser().resolve()
    manifest = _read_object(manifest_path, "canonical archive manifest")
    frames = manifest.get("frames")
    if not isinstance(frames, list) or not frames:
        raise ShotCalibrationError("Canonical archive must contain a non-empty frames list.")
    if not isinstance(manifest.get("archive_id"), str) or not manifest["archive_id"]:
        raise ShotCalibrationError("Canonical archive is missing archive_id.")
    movie = manifest.get("movie")
    scene = manifest.get("scene")
    if not isinstance(movie, dict) or not isinstance(scene, dict):
        raise ShotCalibrationError("Canonical archive is missing movie or scene metadata.")

    reference = {
        "schema_version": REFERENCE_SCHEMA_VERSION,
        "archive_id": manifest["archive_id"],
        "movie_fingerprint": movie.get("fingerprint"),
        "scene_id": scene.get("id"),
        "hard_cuts": [],
        "reviewed_false_positives": [],
        "annotation_guidance": (
            "Add each verified hard cut as an object with timestamp equal to the "
            "actual_timestamp of the first archived frame showing the new shot. "
            "Do not annotate dissolves, flashes, camera movement, or other non-hard-cut changes. "
            "After reviewing unmatched detector candidates, add confirmed non-cuts to "
            "reviewed_false_positives as timestamp strings."
        ),
    }
    destination = Path(output_path).expanduser().resolve()
    if destination.exists():
        raise FileExistsError(f"Reference file already exists: {destination}")
    _atomic_json(destination, reference)
    return destination


def load_archive_frames(
    archive_manifest_path: str | Path,
) -> tuple[dict[str, Any], tuple[SampledFrame, ...]]:
    """Load canonical archive JPEGs as the same SampledFrame type used by Pass 2."""
    manifest_path = Path(archive_manifest_path).expanduser().resolve()
    manifest = _read_object(manifest_path, "canonical archive manifest")
    raw_frames = manifest.get("frames")
    if not isinstance(raw_frames, list) or not raw_frames:
        raise ShotCalibrationError("Canonical archive must contain a non-empty frames list.")
    root = manifest_path.parent.resolve()
    result: list[SampledFrame] = []
    previous_timestamp: Decimal | None = None

    for index, raw in enumerate(raw_frames):
        if not isinstance(raw, dict):
            raise ShotCalibrationError(f"Archive frame {index} must be an object.")
        requested = _decimal(raw.get("requested_timestamp"), f"frames[{index}].requested_timestamp")
        actual = _decimal(raw.get("actual_timestamp"), f"frames[{index}].actual_timestamp")
        if previous_timestamp is not None and actual <= previous_timestamp:
            raise ShotCalibrationError("Archive actual timestamps must be strictly increasing.")
        previous_timestamp = actual
        pts = raw.get("pts")
        numerator = raw.get("time_base_numerator")
        denominator = raw.get("time_base_denominator")
        if any(
            isinstance(value, bool) or not isinstance(value, int)
            for value in (pts, numerator, denominator)
        ):
            raise ShotCalibrationError(f"Archive frame {index} has invalid PTS/time-base metadata.")
        if numerator < 1 or denominator < 1:
            raise ShotCalibrationError(f"Archive frame {index} has an invalid time base.")
        relative_image = raw.get("image_path")
        if not isinstance(relative_image, str) or not relative_image.strip():
            raise ShotCalibrationError(f"Archive frame {index} has no image_path.")
        image_path = (root / relative_image).resolve()
        try:
            image_path.relative_to(root)
        except ValueError:
            raise ShotCalibrationError(
                f"Archive frame {index} image path escapes the archive."
            ) from None
        if not image_path.is_file():
            raise ShotCalibrationError(f"Archive image is missing: {image_path}")
        expected_hash = raw.get("image_sha256")
        if expected_hash is not None:
            if not isinstance(expected_hash, str) or len(expected_hash) != 64:
                raise ShotCalibrationError(f"Archive frame {index} has an invalid image_sha256.")
            actual_hash = hashlib.sha256(image_path.read_bytes()).hexdigest()
            if actual_hash != expected_hash.lower():
                raise ShotCalibrationError(f"Archive image integrity check failed: {image_path}")
        with Image.open(image_path) as image:
            pixels = np.asarray(image.convert("RGB"), dtype=np.uint8).copy()
        result.append(
            SampledFrame(
                index=index,
                requested_timestamp=requested,
                timestamp=actual,
                pts=pts,
                time_base=Fraction(numerator, denominator),
                width=pixels.shape[1],
                height=pixels.shape[0],
                image=pixels,
            )
        )
    return manifest, tuple(result)


def _load_reference(path: str | Path, manifest: Mapping[str, Any]) -> dict[str, Any]:
    reference = _read_object(Path(path).expanduser().resolve(), "hard-cut reference")
    if reference.get("schema_version") != REFERENCE_SCHEMA_VERSION:
        raise ShotCalibrationError("Unsupported hard-cut reference schema_version.")
    if reference.get("archive_id") != manifest.get("archive_id"):
        raise ShotCalibrationError("Hard-cut reference belongs to a different canonical archive.")
    movie = manifest.get("movie")
    expected_fingerprint = movie.get("fingerprint") if isinstance(movie, dict) else None
    if reference.get("movie_fingerprint") != expected_fingerprint:
        raise ShotCalibrationError(
            "Hard-cut reference movie fingerprint does not match the archive."
        )
    hard_cuts = reference.get("hard_cuts")
    false_positives = reference.get("reviewed_false_positives", [])
    if not isinstance(hard_cuts, list) or not isinstance(false_positives, list):
        raise ShotCalibrationError(
            "Reference hard_cuts and reviewed_false_positives must be lists."
        )
    return reference


def _timestamps(values: Sequence[Any], field: str) -> list[Decimal]:
    result = []
    for index, item in enumerate(values):
        value = item.get("timestamp") if isinstance(item, dict) else item
        result.append(_decimal(value, f"{field}[{index}]"))
    if len(set(result)) != len(result):
        raise ShotCalibrationError(f"{field} contains duplicate timestamps.")
    return sorted(result)


def _match_one_to_one(
    reference_timestamps: Sequence[Decimal],
    detections: Sequence[Decimal],
    tolerance: Decimal,
) -> tuple[list[tuple[Decimal, Decimal]], list[Decimal], list[Decimal]]:
    """Maximize one-to-one matches, then minimize total timestamp error."""
    references = sorted(reference_timestamps)
    candidates = sorted(detections)
    rows, columns = len(references), len(candidates)
    scores = [[(0, Decimal(0)) for _ in range(columns + 1)] for _ in range(rows + 1)]
    choices = [["" for _ in range(columns + 1)] for _ in range(rows + 1)]

    for row in range(1, rows + 1):
        choices[row][0] = "reference"
    for column in range(1, columns + 1):
        choices[0][column] = "detection"

    for row in range(1, rows + 1):
        for column in range(1, columns + 1):
            options = [
                (scores[row - 1][column], "reference"),
                (scores[row][column - 1], "detection"),
            ]
            distance = abs(references[row - 1] - candidates[column - 1])
            if distance <= tolerance:
                previous_count, previous_cost = scores[row - 1][column - 1]
                options.append(((previous_count + 1, previous_cost + distance), "match"))
            best_score, best_choice = max(
                options,
                key=lambda item: (item[0][0], -item[0][1], item[1] == "match"),
            )
            scores[row][column] = best_score
            choices[row][column] = best_choice

    matches = []
    row, column = rows, columns
    while row or column:
        choice = choices[row][column]
        if choice == "match":
            matches.append((references[row - 1], candidates[column - 1]))
            row -= 1
            column -= 1
        elif choice == "reference":
            row -= 1
        elif choice == "detection":
            column -= 1
        else:
            break

    matches.reverse()
    matched_references = {reference for reference, _ in matches}
    matched_detections = {detection for _, detection in matches}
    missed = [value for value in references if value not in matched_references]
    unmatched = [value for value in candidates if value not in matched_detections]
    return matches, missed, unmatched


def _assessment_payload(
    item: ShotBoundaryAssessment,
    config: ShotDetectionConfig,
) -> dict[str, Any]:
    metrics = asdict(item.candidate_metrics) if item.candidate_metrics is not None else None
    score = item.candidate_metrics.change_score if item.candidate_metrics is not None else None
    left_pass = (
        item.left_consistency is not None
        and item.left_consistency <= config.maximum_side_change_score
    )
    right_pass = (
        item.right_consistency is not None
        and item.right_consistency <= config.maximum_side_change_score
    )
    ratio_pass = (
        item.consistency_ratio is not None
        and item.consistency_ratio >= config.minimum_consistency_ratio
    )
    consistency_pass = left_pass and right_pass and ratio_pass
    failures = []
    if score is None:
        failures.append("insufficient_candidate_metrics")
    elif score < config.minimum_change_score:
        failures.append("minimum_change_score")
    if item.left_consistency is None:
        failures.append("left_context_unavailable")
    elif not left_pass:
        failures.append("left_consistency")
    if item.right_consistency is None:
        failures.append("right_context_unavailable")
    elif not right_pass:
        failures.append("right_consistency")
    if item.consistency_ratio is None:
        failures.append("consistency_ratio_unavailable")
    elif not ratio_pass:
        failures.append("consistency_ratio")
    return {
        "status": item.status.value,
        "acceptance_gates": {
            "score_pass": score is not None and score >= config.minimum_change_score,
            "left_consistency_pass": left_pass,
            "right_consistency_pass": right_pass,
            "consistency_ratio_pass": ratio_pass,
            "consistency_pass": consistency_pass,
        },
        "failed_gates": failures,
        "candidate_timestamp": str(item.candidate_timestamp),
        "transition_timestamp": (
            str(item.transition_timestamp) if item.transition_timestamp is not None else None
        ),
        "candidate_metrics": (
            {
                key: str(value) if isinstance(value, Decimal) else value
                for key, value in metrics.items()
            }
            if metrics is not None
            else None
        ),
        "left_consistency": item.left_consistency,
        "right_consistency": item.right_consistency,
        "consistency_ratio": item.consistency_ratio,
        "algorithm_version": item.algorithm_version,
        "reason": item.reason,
    }


def _write_html_report(path: Path, result: Mapping[str, Any]) -> None:
    metrics = result["metrics"]
    rows = []
    for item in result["unmatched_detections"]:
        rows.append(
            "<tr><td>{}</td><td>{:.4f}</td><td>{:.4f}</td><td>{}</td></tr>".format(
                html.escape(item["timestamp"]),
                item["change_score"],
                item["consistency_ratio"] or 0.0,
                html.escape(item["reason"]),
            )
        )
    table_rows = "".join(rows) or '<tr><td colspan="4">No unmatched accepted transitions.</td></tr>'
    diagnostic_rows = []
    for item in result["assessments"]:
        candidate_metrics = item["candidate_metrics"] or {}
        values = [
            item["candidate_timestamp"],
            candidate_metrics.get("change_score"),
            item["left_consistency"],
            item["right_consistency"],
            item["consistency_ratio"],
            ", ".join(item["failed_gates"]) or "none",
        ]
        cells = [
            html.escape(str(value)) if value is not None else "n/a"
            for value in values
        ]
        diagnostic_rows.append(
            "<tr><td>{}</td><td>{}</td><td>{}</td><td>{}</td><td>{}</td><td>{}</td></tr>".format(
                *cells
            )
        )
    diagnostics_table = "".join(diagnostic_rows) or (
        '<tr><td colspan="6">No assessable candidate boundaries.</td></tr>'
    )
    report = f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>AEyes hard-cut calibration</title>
<style>
body{{font:16px/1.5 system-ui,sans-serif;max-width:1100px;margin:2rem auto;padding:0 1rem;color:#222}}
.metrics{{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:1rem}}
.metric{{border:1px solid #ddd;border-radius:8px;padding:1rem}}.value{{font-size:1.6rem;font-weight:650}}
table{{border-collapse:collapse;width:100%;margin-top:1rem}}th,td{{text-align:left;border-bottom:1px solid #ddd;padding:.6rem;vertical-align:top}}
small,.muted{{color:#555}}code{{overflow-wrap:anywhere}}
</style></head><body>
<h1>Hard-cut calibration</h1>
<p class="muted">Archive: {html.escape(str(result["archive_id"]))} · Algorithm: {html.escape(result["algorithm_version"])}</p>
<div class="metrics">
<div class="metric"><div>Reference hard cuts</div><div class="value">{metrics["reference_count"]}</div></div>
<div class="metric"><div>Matched detections</div><div class="value">{metrics["matched_count"]}</div></div>
<div class="metric"><div>Missed hard cuts</div><div class="value">{metrics["missed_count"]}</div></div>
<div class="metric"><div>Hard-cut recall</div><div class="value">{metrics["recall"] if metrics["recall"] is not None else "n/a"}</div></div>
<div class="metric"><div>Reviewed detections</div><div class="value">{metrics["reviewed_detection_count"]}</div></div>
<div class="metric"><div>Reviewed precision</div><div class="value">{metrics["reviewed_precision"] if metrics["reviewed_precision"] is not None else "n/a"}</div></div>
</div>
<p>Unmatched accepted transitions are <strong>not counted as false positives</strong> until reviewed. Add confirmed non-cuts to <code>reviewed_false_positives</code> in the reference JSON and rerun.</p>
<h2>Threshold sweep</h2>
<p>Score-only recall ignores consistency gates. Combined recall applies the configured left/right stability and ratio gates. Candidate counts are evaluated against every archived boundary; this table does not change production defaults.</p>
<table><thead><tr><th>Score threshold</th><th>Score candidates</th><th>Score-only recall</th><th>Consistency-qualified</th><th>Combined recall</th></tr></thead><tbody>{''.join('<tr><td>{:.3f}</td><td>{}</td><td>{:.1%}</td><td>{}</td><td>{:.1%}</td></tr>'.format(row['minimum_change_score'], row['score_candidate_count'], row['score_only_recall'] or 0.0, row['consistency_qualified_count'], row['combined_recall'] or 0.0) for row in result['threshold_sweep'])}</tbody></table>
<h2>Candidate gate diagnostics</h2>
<p>Every archived boundary is listed with its measured score, left/right within-shot change, consistency ratio, and failed gates. A value of “none” means all configured gates passed.</p>
<table><thead><tr><th>Timestamp</th><th>Change score</th><th>Left consistency</th><th>Right consistency</th><th>Ratio</th><th>Failed gates</th></tr></thead><tbody>{diagnostics_table}</tbody></table>
<h2>Unmatched accepted transitions to review</h2>
<table><thead><tr><th>Timestamp</th><th>Change score</th><th>Consistency ratio</th><th>Reason</th></tr></thead><tbody>{table_rows}</tbody></table>
<h2>Run details</h2><pre>{html.escape(json.dumps(result["config"], indent=2))}</pre>
</body></html>"""
    path.write_text(report, encoding="utf-8")


def calibrate_hard_cuts(
    archive_manifest_path: str | Path,
    reference_path: str | Path,
    output_path: str | Path,
    *,
    config: ShotDetectionConfig | None = None,
    tolerance_seconds: Decimal = Decimal("0.25"),
) -> Path:
    """Evaluate the detector against positive hard-cut labels and reviewed false positives."""
    if not tolerance_seconds.is_finite() or tolerance_seconds < 0:
        raise ValueError("tolerance_seconds must be finite and non-negative.")
    manifest, frames = load_archive_frames(archive_manifest_path)
    reference = _load_reference(reference_path, manifest)
    hard_cuts = _timestamps(reference["hard_cuts"], "hard_cuts")
    reviewed_false_positives = _timestamps(
        reference.get("reviewed_false_positives", []), "reviewed_false_positives"
    )
    scene = manifest.get("scene", {})
    scene_start = _decimal(scene.get("start_seconds"), "scene.start_seconds")
    scene_end = _decimal(scene.get("end_seconds"), "scene.end_seconds")
    for timestamp in hard_cuts + reviewed_false_positives:
        if not scene_start <= timestamp < scene_end:
            raise ShotCalibrationError(
                f"Reference timestamp {timestamp} is outside the scene range."
            )

    settings = config or ShotDetectionConfig()
    assessments = assess_shot_boundaries(frames, settings)
    accepted = sorted(
        item.transition_timestamp
        for item in assessments
        if item.status == ShotDetectionStatus.TRANSITION and item.transition_timestamp is not None
    )
    matches, missed, unmatched = _match_one_to_one(hard_cuts, accepted, tolerance_seconds)
    reviewed_fp_matches, _, _ = _match_one_to_one(
        reviewed_false_positives,
        unmatched,
        tolerance_seconds,
    )
    reviewed_fp_detections = {detection for _, detection in reviewed_fp_matches}
    reviewed_tp = len(matches)
    reviewed_fp = len(reviewed_fp_detections)
    recall = reviewed_tp / len(hard_cuts) if hard_cuts else None
    precision = reviewed_tp / (reviewed_tp + reviewed_fp) if reviewed_tp + reviewed_fp else None
    by_timestamp = {
        item.transition_timestamp: item
        for item in assessments
        if item.status == ShotDetectionStatus.TRANSITION and item.transition_timestamp is not None
    }
    thresholds = sorted(
        {round(value / 100, 2) for value in range(10, 51, 5)}
        | {settings.minimum_change_score}
    )
    threshold_sweep = []
    for threshold in thresholds:
        score_candidates = [
            item.candidate_timestamp
            for item in assessments
            if item.candidate_metrics is not None
            and item.candidate_metrics.change_score >= threshold
        ]
        consistency_candidates = [
            item.candidate_timestamp
            for item in assessments
            if item.candidate_metrics is not None
            and item.candidate_metrics.change_score >= threshold
            and item.left_consistency is not None
            and item.right_consistency is not None
            and item.consistency_ratio is not None
            and item.left_consistency <= settings.maximum_side_change_score
            and item.right_consistency <= settings.maximum_side_change_score
            and item.consistency_ratio >= settings.minimum_consistency_ratio
        ]
        score_matches, _, _ = _match_one_to_one(hard_cuts, score_candidates, tolerance_seconds)
        combined_matches, _, _ = _match_one_to_one(
            hard_cuts, consistency_candidates, tolerance_seconds
        )
        threshold_sweep.append(
            {
                "minimum_change_score": threshold,
                "score_candidate_count": len(score_candidates),
                "score_only_matched_count": len(score_matches),
                "score_only_recall": (
                    round(len(score_matches) / len(hard_cuts), 4) if hard_cuts else None
                ),
                "consistency_qualified_count": len(consistency_candidates),
                "combined_matched_count": len(combined_matches),
                "combined_recall": (
                    round(len(combined_matches) / len(hard_cuts), 4)
                    if hard_cuts
                    else None
                ),
            }
        )
    unmatched_payload = []
    for timestamp in unmatched:
        item = by_timestamp[timestamp]
        metrics = item.candidate_metrics
        unmatched_payload.append(
            {
                "timestamp": str(timestamp),
                "change_score": metrics.change_score if metrics else None,
                "consistency_ratio": item.consistency_ratio,
                "reason": item.reason,
                "reviewed_false_positive": timestamp in reviewed_fp_detections,
            }
        )

    result = {
        "schema_version": "1.0.0",
        "archive_id": manifest["archive_id"],
        "movie": manifest.get("movie", {}),
        "scene": manifest.get("scene", {}),
        "algorithm_version": settings.algorithm_version,
        "config": {
            "min_context_frames_per_side": settings.min_context_frames_per_side,
            "histogram_bins": settings.histogram_bins,
            "minimum_change_score": settings.minimum_change_score,
            "maximum_side_change_score": settings.maximum_side_change_score,
            "minimum_consistency_ratio": settings.minimum_consistency_ratio,
            "tolerance_seconds": str(tolerance_seconds),
        },
        "metrics": {
            "reference_count": len(hard_cuts),
            "accepted_detection_count": len(accepted),
            "matched_count": len(matches),
            "missed_count": len(missed),
            "unmatched_detection_count": len(unmatched),
            "reviewed_detection_count": len(matches) + reviewed_fp,
            "reviewed_false_positive_count": reviewed_fp,
            "recall": round(recall, 4) if recall is not None else None,
            "reviewed_precision": round(precision, 4) if precision is not None else None,
        },
        "matches": [
            {
                "reference_timestamp": str(reference_time),
                "detected_timestamp": str(detected_time),
            }
            for reference_time, detected_time in matches
        ],
        "missed_hard_cuts": [str(value) for value in missed],
        "threshold_sweep": threshold_sweep,
        "unmatched_detections": unmatched_payload,
        "assessments": [_assessment_payload(item, settings) for item in assessments],
    }
    destination = Path(output_path).expanduser().resolve()
    _atomic_json(destination, result)
    _write_html_report(destination.with_suffix(".html"), result)
    return destination
