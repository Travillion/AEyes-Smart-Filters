from __future__ import annotations

import json
import statistics
from collections.abc import Mapping
from decimal import Decimal
from pathlib import Path
from typing import Any

from aeyes.analysis.directed_review import (
    DIRECTED_REVIEW_SCHEMA_VERSION,
    DirectedReviewError,
    load_directed_review_session,
)


def _ratio(numerator: int, denominator: int) -> float | None:
    return numerator / denominator if denominator else None


def _load_reference(path: str | Path) -> dict[str, Any]:
    try:
        payload = json.loads(Path(path).expanduser().resolve().read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise DirectedReviewError(f"Unable to read human reference mapping: {exc}") from exc
    if (
        not isinstance(payload, dict)
        or payload.get("schema_version") != DIRECTED_REVIEW_SCHEMA_VERSION
    ):
        raise DirectedReviewError("Invalid or unsupported human reference mapping.")
    return payload


def _validate_reference(session, reference: Mapping[str, Any]) -> dict[str, str]:
    expected = {
        "archive_id": session.archive_id,
        "movie_fingerprint": session.movie_fingerprint,
        "scene_id": session.scene_id,
        "scene_start_seconds": str(session.scene_start),
        "scene_end_seconds": str(session.scene_end),
        "sampling_rate": session.sampling_rate,
        "frame_count": len(session.frames),
    }
    for field, value in expected.items():
        if reference.get(field) != value:
            raise DirectedReviewError(f"Human reference does not match this run's {field}.")
    labels = reference.get("labels")
    frame_keys = {frame.frame_key for frame in session.frames}
    if not isinstance(labels, Mapping) or set(labels) != frame_keys:
        raise DirectedReviewError("Human reference frame identities do not exactly match this run.")
    frames = {frame.frame_key: frame for frame in session.frames}
    result = {}
    for frame_key, label in labels.items():
        if not isinstance(label, Mapping):
            raise DirectedReviewError(f"Human reference label for {frame_key!r} is invalid.")
        frame = frames[frame_key]
        identity = {
            "requested_timestamp": str(frame.requested_timestamp),
            "actual_timestamp": str(frame.actual_timestamp),
            "pts": frame.pts,
            "time_base_numerator": frame.time_base_numerator,
            "time_base_denominator": frame.time_base_denominator,
        }
        if any(label.get(key) != value for key, value in identity.items()):
            raise DirectedReviewError(f"Human reference frame identity mismatch for {frame_key!r}.")
        classification = label.get("classification")
        if not isinstance(classification, str) or classification not in {"flagged", "cleared"}:
            raise DirectedReviewError(
                f"Human reference classification for {frame_key!r} is invalid."
            )
        result[frame_key] = classification
    return result


def _sample_interval(session) -> Decimal:
    timestamps = [
        session.frames[index + 1].requested_timestamp - session.frames[index].requested_timestamp
        for index in range(len(session.frames) - 1)
    ]
    positive = [value for value in timestamps if value > 0]
    if not positive:
        return Decimal(0)
    return Decimal(str(statistics.median(float(value) for value in positive)))


def _error_runs(session, labels: Mapping[str, str]) -> list[dict[str, Any]]:
    interval = _sample_interval(session)
    runs = []
    current_type = None
    current_frames = []
    previous_timestamp = None
    for frame in session.frames:
        truth = labels[frame.frame_key]
        prediction = frame.model_classification
        error_type = None
        if prediction == "flagged" and truth == "cleared":
            error_type = "false_positive"
        elif prediction == "cleared" and truth == "flagged":
            error_type = "false_negative"
        contiguous = (
            current_frames
            and error_type == current_type
            and previous_timestamp is not None
            and (
                interval == 0
                or frame.requested_timestamp - previous_timestamp <= interval * Decimal("1.5")
            )
        )
        if error_type is None or not contiguous:
            if current_frames:
                runs.append(_format_error_run(current_type, current_frames, interval))
            current_frames = []
            current_type = error_type
        if error_type is not None:
            current_frames.append(frame)
        previous_timestamp = frame.requested_timestamp
    if current_frames:
        runs.append(_format_error_run(current_type, current_frames, interval))
    return runs


def _format_error_run(error_type, frames, interval):
    return {
        "type": error_type,
        "start_timestamp": str(frames[0].requested_timestamp),
        "end_timestamp": str(frames[-1].requested_timestamp),
        "frame_count": len(frames),
        "duration_seconds": str(interval * len(frames)),
    }


def _transition_recovery(session, labels: Mapping[str, str]) -> list[dict[str, Any]]:
    frames = session.frames
    transition_indices = [
        index
        for index in range(1, len(frames))
        if labels[frames[index - 1].frame_key] != labels[frames[index].frame_key]
    ]
    transitions = []
    for transition_position, index in enumerate(transition_indices):
        old_truth = labels[frames[index - 1].frame_key]
        new_truth = labels[frames[index].frame_key]
        next_transition = (
            transition_indices[transition_position + 1]
            if transition_position + 1 < len(transition_indices)
            else len(frames)
        )
        recovered_at = next(
            (
                candidate
                for candidate in range(index, next_transition)
                if frames[candidate].model_classification == new_truth
            ),
            None,
        )
        lag = (
            frames[recovered_at].requested_timestamp - frames[index].requested_timestamp
            if recovered_at is not None
            else None
        )
        transitions.append(
            {
                "timestamp": str(frames[index].requested_timestamp),
                "from": old_truth,
                "to": new_truth,
                "model_recovery_timestamp": (
                    str(frames[recovered_at].requested_timestamp)
                    if recovered_at is not None
                    else None
                ),
                "recovery_lag_seconds": str(lag) if lag is not None else None,
            }
        )
    return transitions


def evaluate_directed_run(
    run_directory: str | Path,
    reference_path: str | Path,
) -> dict[str, Any]:
    """Compare one model run to a complete human reference without modifying either."""
    session = load_directed_review_session(run_directory)
    reference = _load_reference(reference_path)
    labels = _validate_reference(session, reference)

    counts = {
        "true_positive": 0,
        "false_positive": 0,
        "true_negative": 0,
        "false_negative": 0,
        "unassessed": 0,
    }
    for frame in session.frames:
        truth = labels[frame.frame_key]
        prediction = frame.model_classification
        if prediction == "unassessed":
            counts["unassessed"] += 1
        elif prediction == "flagged" and truth == "flagged":
            counts["true_positive"] += 1
        elif prediction == "flagged" and truth == "cleared":
            counts["false_positive"] += 1
        elif prediction == "cleared" and truth == "cleared":
            counts["true_negative"] += 1
        elif prediction == "cleared" and truth == "flagged":
            counts["false_negative"] += 1

    tp = counts["true_positive"]
    fp = counts["false_positive"]
    tn = counts["true_negative"]
    fn = counts["false_negative"]
    evaluated = tp + fp + tn + fn
    precision = _ratio(tp, tp + fp)
    recall = _ratio(tp, tp + fn)
    specificity = _ratio(tn, tn + fp)
    f1 = (
        2 * precision * recall / (precision + recall)
        if precision is not None and recall is not None and precision + recall
        else None
    )
    transitions = _transition_recovery(session, labels)
    stable_truth_model_toggles = sum(
        1
        for index in range(1, len(session.frames))
        if labels[session.frames[index - 1].frame_key] == labels[session.frames[index].frame_key]
        and session.frames[index - 1].model_classification
        != session.frames[index].model_classification
        and session.frames[index - 1].model_classification != "unassessed"
        and session.frames[index].model_classification != "unassessed"
    )
    recovery_lags = [
        Decimal(item["recovery_lag_seconds"])
        for item in transitions
        if item["recovery_lag_seconds"] is not None
    ]
    error_runs = _error_runs(session, labels)
    return {
        "run_id": session.run_id,
        "movie_path": session.movie_path,
        "scene_id": session.scene_id,
        "model_id": session.model_id,
        "sampling_rate": session.sampling_rate,
        "batch_size": session.batch_size,
        "frame_count": len(session.frames),
        "evaluated_frames": evaluated,
        "counts": counts,
        "metrics": {
            "accuracy": _ratio(tp + tn, evaluated),
            "precision": precision,
            "recall": recall,
            "specificity": specificity,
            "true_positive_rate": recall,
            "true_negative_rate": specificity,
            "false_positive_rate": _ratio(fp, fp + tn),
            "false_negative_rate": _ratio(fn, fn + tp),
            "false_alarm_rate": _ratio(fp, fp + tn),
            "false_rejection_rate": _ratio(fn, fn + tp),
            "f1": f1,
            "coverage": _ratio(evaluated, len(session.frames)),
        },
        "temporal": {
            "sample_interval_seconds": str(_sample_interval(session)),
            "false_positive_runs": sum(run["type"] == "false_positive" for run in error_runs),
            "false_negative_runs": sum(run["type"] == "false_negative" for run in error_runs),
            "total_false_positive_duration_seconds": str(
                sum(
                    (
                        Decimal(run["duration_seconds"])
                        for run in error_runs
                        if run["type"] == "false_positive"
                    ),
                    Decimal(0),
                )
            ),
            "total_false_negative_duration_seconds": str(
                sum(
                    (
                        Decimal(run["duration_seconds"])
                        for run in error_runs
                        if run["type"] == "false_negative"
                    ),
                    Decimal(0),
                )
            ),
            "longest_false_positive_run_frames": max(
                (run["frame_count"] for run in error_runs if run["type"] == "false_positive"),
                default=0,
            ),
            "longest_false_negative_run_frames": max(
                (run["frame_count"] for run in error_runs if run["type"] == "false_negative"),
                default=0,
            ),
            "model_toggles_while_human_label_stable": stable_truth_model_toggles,
            "mean_transition_recovery_lag_seconds": (
                str(sum(recovery_lags, Decimal(0)) / len(recovery_lags)) if recovery_lags else None
            ),
            "transitions": transitions,
            "error_runs": error_runs,
        },
    }


def compare_directed_runs(
    run_directories: list[str | Path],
    reference_path: str | Path,
) -> dict[str, Any]:
    if not run_directories:
        raise ValueError("At least one directed run directory is required.")
    results = [evaluate_directed_run(path, reference_path) for path in run_directories]
    return {
        "schema_version": "1.0.0",
        "reference_path": str(Path(reference_path).expanduser().resolve()),
        "run_count": len(results),
        "results": results,
    }
