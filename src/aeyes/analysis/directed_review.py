from __future__ import annotations

import hashlib
import json
import logging
import os
import tempfile
import threading
from collections.abc import Mapping
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

DIRECTED_RUN_SCHEMA_VERSION = "1.0.0"
DIRECTED_REVIEW_SCHEMA_VERSION = "1.0.0"
MODEL_CLASSIFICATIONS = frozenset({"flagged", "cleared", "unassessed"})
HUMAN_CLASSIFICATIONS = frozenset({"flagged", "cleared"})
DEFAULT_REVIEW_GROUP_SIZE = 12
_DECISIONS_LOCK = threading.RLock()
_LOG = logging.getLogger(__name__)


class DirectedReviewError(ValueError):
    """Raised when a directed-scene run or its review state is invalid."""


class LegacyReviewConflict(DirectedReviewError):
    """The displayed legacy review state is no longer current."""


@dataclass(frozen=True)
class DirectedFrame:
    frame_id: str
    frame_key: str
    requested_timestamp: Decimal
    actual_timestamp: Decimal
    pts: int
    time_base_numerator: int
    time_base_denominator: int
    image_path: Path | None
    model_classification: str
    reason: str
    model_id: str
    batch_index: int
    width: int
    height: int


@dataclass(frozen=True)
class DirectedReviewSession:
    run_directory: Path | None
    run_id: str
    archive_id: str
    movie_path: str
    movie_fingerprint: str | None
    scene_id: str
    scene_title: str
    scene_start: Decimal
    scene_end: Decimal
    model_id: str
    sampling_rate: str
    batch_size: int
    frames: tuple[DirectedFrame, ...]
    archive_directory: Path | None = None
    manifest_path: Path | None = None
    project_database: Path | None = None
    persist_editorial: bool = False
    native_project_id: str | None = None


@dataclass(frozen=True)
class HumanFrameDecision:
    frame_key: str
    classification: str
    updated_at: str


def _decimal(value: Any, field: str) -> Decimal:
    try:
        result = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        raise DirectedReviewError(f"{field} must be a finite decimal value.") from None
    if not result.is_finite():
        raise DirectedReviewError(f"{field} must be a finite decimal value.")
    return result


def _safe_image_path(experiment_root: Path, value: Any) -> Path:
    if not isinstance(value, str) or not value.strip():
        raise DirectedReviewError("Every frame must have a non-empty image_path.")
    candidate = (experiment_root / value).resolve()
    try:
        candidate.relative_to(experiment_root.resolve())
    except ValueError:
        raise DirectedReviewError(
            "Frame image_path escapes the experiment archive directory."
        ) from None
    if candidate.suffix.lower() not in {".jpg", ".jpeg", ".png", ".webp"}:
        raise DirectedReviewError("Frame images must be JPEG, PNG, or WebP files.")
    return candidate


def frame_key_for(
    requested_timestamp: Decimal,
    pts: int,
    time_base_numerator: int,
    time_base_denominator: int,
) -> str:
    """Return a stable identity shared by all assessments of the same decoded frame."""
    identity = f"{requested_timestamp}|{pts}|{time_base_numerator}/{time_base_denominator}"
    return hashlib.sha256(identity.encode("ascii")).hexdigest()


def load_directed_review_session(run_directory: str | Path) -> DirectedReviewSession:
    root = Path(run_directory).expanduser().resolve()
    manifest_path = root / "run-manifest.json"
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise DirectedReviewError(f"Unable to read directed run manifest: {exc}") from exc
    if not isinstance(manifest, Mapping):
        raise DirectedReviewError("Directed run manifest root must be an object.")
    if manifest.get("schema_version") != DIRECTED_RUN_SCHEMA_VERSION:
        raise DirectedReviewError("Unsupported directed run manifest schema version.")
    run_id = manifest.get("run_id")
    archive_id = manifest.get("archive_id")
    movie = manifest.get("movie")
    scene = manifest.get("scene")
    analysis = manifest.get("analysis")
    raw_frames = manifest.get("frames")
    if not isinstance(run_id, str) or not run_id.strip():
        raise DirectedReviewError("Directed run manifest is missing run_id.")
    if not isinstance(archive_id, str) or not archive_id.strip():
        raise DirectedReviewError("Directed run manifest is missing archive_id.")
    if (
        not isinstance(movie, Mapping)
        or not isinstance(movie.get("source_path"), str)
        or not movie["source_path"].strip()
    ):
        raise DirectedReviewError("Directed run manifest is missing movie identity.")
    if not isinstance(scene, Mapping) or not isinstance(analysis, Mapping):
        raise DirectedReviewError("Directed run manifest is missing scene or analysis metadata.")
    if not isinstance(raw_frames, list) or not raw_frames:
        raise DirectedReviewError("Directed run manifest must contain a non-empty frames list.")
    experiment_root = root.parent.parent if root.parent.name == "runs" else root

    scene_id = scene.get("id")
    scene_title = scene.get("title", scene_id)
    if not isinstance(scene_id, str) or not scene_id.strip():
        raise DirectedReviewError("Scene metadata requires a non-empty id.")
    if not isinstance(scene_title, str):
        raise DirectedReviewError("Scene title must be text.")
    start = _decimal(scene.get("start_seconds"), "scene.start_seconds")
    end = _decimal(scene.get("end_seconds"), "scene.end_seconds")
    if start < 0 or end <= start:
        raise DirectedReviewError("Scene time range must be non-negative and non-empty.")

    model_id = analysis.get("model_id")
    sampling_rate = analysis.get("sampling_rate")
    batch_size = analysis.get("batch_size")
    if not isinstance(model_id, str) or not model_id.strip():
        raise DirectedReviewError("Analysis metadata requires model_id.")
    if not isinstance(sampling_rate, str) or not sampling_rate.strip():
        raise DirectedReviewError("Analysis metadata requires sampling_rate.")
    if isinstance(batch_size, bool) or not isinstance(batch_size, int) or batch_size < 1:
        raise DirectedReviewError("Analysis batch_size must be a positive integer.")

    frames: list[DirectedFrame] = []
    seen_ids: set[str] = set()
    seen_keys: set[str] = set()
    previous_timestamp: Decimal | None = None
    for index, raw in enumerate(raw_frames):
        if not isinstance(raw, Mapping):
            raise DirectedReviewError(f"Frame record {index} must be an object.")
        frame_id = raw.get("frame_id")
        frame_key = raw.get("frame_key")
        if not isinstance(frame_id, str) or not frame_id.strip() or frame_id in seen_ids:
            raise DirectedReviewError(f"Frame record {index} has a missing or duplicate frame_id.")
        if not isinstance(frame_key, str) or not frame_key.strip() or frame_key in seen_keys:
            raise DirectedReviewError(f"Frame record {index} has a missing or duplicate frame_key.")
        requested = _decimal(raw.get("requested_timestamp"), f"frames[{index}].requested_timestamp")
        actual = _decimal(raw.get("actual_timestamp"), f"frames[{index}].actual_timestamp")
        if not start <= requested < end:
            raise DirectedReviewError(
                f"Frame {frame_id!r} requested timestamp is outside the strict scene range."
            )
        if not requested <= actual < end:
            raise DirectedReviewError(
                f"Frame {frame_id!r} decoded timestamp is outside its requested scene range."
            )
        if previous_timestamp is not None and requested <= previous_timestamp:
            raise DirectedReviewError(
                "Frame records must be in strictly increasing timestamp order."
            )
        previous_timestamp = requested
        integer_fields = {
            field: raw.get(field)
            for field in (
                "pts",
                "time_base_numerator",
                "time_base_denominator",
                "batch_index",
                "width",
                "height",
            )
        }
        for field, value in integer_fields.items():
            minimum = (
                1
                if field in {"time_base_numerator", "time_base_denominator", "width", "height"}
                else 0
            )
            if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
                raise DirectedReviewError(f"Frame {frame_id!r} has invalid {field}.")
        expected_key = frame_key_for(
            requested,
            integer_fields["pts"],
            integer_fields["time_base_numerator"],
            integer_fields["time_base_denominator"],
        )
        if frame_key != expected_key:
            raise DirectedReviewError(f"Frame {frame_id!r} has an invalid frame_key.")
        classification = raw.get("model_classification")
        if not isinstance(classification, str) or classification not in MODEL_CLASSIFICATIONS:
            raise DirectedReviewError(f"Frame {frame_id!r} has an invalid model_classification.")
        reason = raw.get("reason", "")
        if not isinstance(reason, str):
            raise DirectedReviewError(f"Frame {frame_id!r} reason must be text.")
        frame_model = raw.get("model_id", model_id)
        if not isinstance(frame_model, str) or not frame_model:
            raise DirectedReviewError(f"Frame {frame_id!r} has an invalid model_id.")
        image_path = _safe_image_path(experiment_root, raw.get("image_path"))
        if not image_path.is_file():
            raise DirectedReviewError(f"Frame image is missing: {image_path}")
        frames.append(
            DirectedFrame(
                frame_id=frame_id,
                frame_key=frame_key,
                requested_timestamp=requested,
                actual_timestamp=actual,
                pts=integer_fields["pts"],
                time_base_numerator=integer_fields["time_base_numerator"],
                time_base_denominator=integer_fields["time_base_denominator"],
                image_path=image_path,
                model_classification=classification,
                reason=reason,
                model_id=frame_model,
                batch_index=integer_fields["batch_index"],
                width=integer_fields["width"],
                height=integer_fields["height"],
            )
        )
        seen_ids.add(frame_id)
        seen_keys.add(frame_key)

    if not frames:
        raise DirectedReviewError("Directed run contains no frame records.")
    return DirectedReviewSession(
        run_directory=root,
        run_id=run_id,
        archive_id=archive_id,
        movie_path=movie["source_path"],
        movie_fingerprint=movie.get("fingerprint"),
        scene_id=scene_id,
        scene_title=scene_title,
        scene_start=start,
        scene_end=end,
        model_id=model_id,
        sampling_rate=sampling_rate,
        batch_size=batch_size,
        frames=tuple(frames),
        archive_directory=experiment_root.resolve(),
        manifest_path=manifest_path.resolve(),
    )


def load_directed_review_session_from_archive(
    archive_directory: str | Path,
    manifest_path: str | Path | None = None,
) -> DirectedReviewSession:
    """Load canonical images and optionally overlay one validated model run."""
    archive_root = Path(archive_directory).expanduser().resolve()
    if archive_root.name == "frame-archive":
        archive_root = archive_root.parent
    archive_manifest_path = archive_root / "archive-manifest.json"
    try:
        archive = json.loads(archive_manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise DirectedReviewError(f"Unable to read canonical archive manifest: {exc}") from exc
    if (
        not isinstance(archive, Mapping)
        or archive.get("schema_version") != DIRECTED_RUN_SCHEMA_VERSION
    ):
        raise DirectedReviewError("Unsupported or invalid canonical archive manifest.")
    raw_frames = archive.get("frames")
    movie = archive.get("movie")
    scene = archive.get("scene")
    sampling = archive.get("sampling")
    if (
        not isinstance(raw_frames, list)
        or not raw_frames
        or not all(isinstance(x, Mapping) for x in raw_frames)
    ):
        raise DirectedReviewError("Canonical archive must contain frame records.")
    if not all(isinstance(x, Mapping) for x in (movie, scene, sampling)):
        raise DirectedReviewError(
            "Canonical archive is missing movie, scene, or sampling metadata."
        )
    archive_id = archive.get("archive_id")
    if not isinstance(archive_id, str) or not archive_id.strip():
        raise DirectedReviewError("Canonical archive is missing archive_id.")
    if not isinstance(movie.get("source_path"), str) or not movie["source_path"].strip():
        raise DirectedReviewError("Canonical archive is missing movie source_path.")
    if not isinstance(scene.get("id"), str) or not scene["id"].strip():
        raise DirectedReviewError("Canonical archive is missing scene id.")
    if not isinstance(sampling.get("sampling_rate"), str) or not sampling["sampling_rate"].strip():
        raise DirectedReviewError("Canonical archive is missing sampling_rate.")
    start = _decimal(scene.get("start_seconds"), "scene.start_seconds")
    end = _decimal(scene.get("end_seconds"), "scene.end_seconds")
    if start < 0 or end <= start:
        raise DirectedReviewError("Canonical archive scene range is invalid.")
    for index, raw in enumerate(raw_frames):
        image_path = _safe_image_path(archive_root, raw.get("image_path"))
        if not image_path.is_file():
            raise DirectedReviewError(f"Canonical frame image is missing: {image_path}")
        expected_hash = raw.get("image_sha256")
        if expected_hash is not None:
            if not isinstance(expected_hash, str) or len(expected_hash) != 64:
                raise DirectedReviewError(f"Canonical frame {index} has an invalid image_sha256.")
            actual_hash = hashlib.sha256(image_path.read_bytes()).hexdigest()
            if actual_hash != expected_hash.lower():
                raise DirectedReviewError(f"Canonical frame image hash mismatch: {image_path}")
    if manifest_path is not None:
        selected = Path(manifest_path).expanduser().resolve()
        if selected.is_dir():
            selected = selected / "run-manifest.json"
        model_session = load_directed_review_session(selected.parent)
        if model_session.archive_id != archive.get("archive_id"):
            raise DirectedReviewError(
                "Selected model manifest belongs to a different canonical archive."
            )
        if model_session.movie_fingerprint != movie.get("fingerprint"):
            raise DirectedReviewError("Selected model manifest has a different movie fingerprint.")
        if (
            model_session.scene_id != scene.get("id")
            or model_session.scene_start != start
            or model_session.scene_end != end
        ):
            raise DirectedReviewError(
                "Selected model manifest has a different scene identity or range."
            )
        if model_session.sampling_rate != sampling.get("sampling_rate"):
            raise DirectedReviewError("Selected model manifest has a different sampling rate.")
        if len(model_session.frames) != len(raw_frames):
            raise DirectedReviewError(
                "Selected model manifest does not contain the complete canonical frame set."
            )
        identity_fields = (
            "frame_id",
            "frame_key",
            "requested_timestamp",
            "actual_timestamp",
            "pts",
            "time_base_numerator",
            "time_base_denominator",
            "width",
            "height",
        )
        for model_frame, archive_frame in zip(model_session.frames, raw_frames, strict=True):
            for field in identity_fields:
                if str(getattr(model_frame, field)) != str(archive_frame.get(field)):
                    raise DirectedReviewError(
                        f"Selected model manifest frame identity differs at {field}."
                    )
            archive_image = _safe_image_path(archive_root, archive_frame.get("image_path"))
            if model_frame.image_path.resolve() != archive_image:
                raise DirectedReviewError(
                    "Selected model manifest references different canonical image files."
                )
        return replace(
            model_session,
            run_directory=archive_root,
            archive_directory=archive_root,
        )

    frames = []
    seen_ids: set[str] = set()
    seen_keys: set[str] = set()
    previous_timestamp = None
    for index, raw in enumerate(raw_frames):
        frame_id, frame_key = raw.get("frame_id"), raw.get("frame_key")
        if not isinstance(frame_id, str) or not frame_id.strip() or frame_id in seen_ids:
            raise DirectedReviewError(
                f"Canonical frame {index} has a missing or duplicate frame_id."
            )
        if not isinstance(frame_key, str) or not frame_key.strip() or frame_key in seen_keys:
            raise DirectedReviewError(
                f"Canonical frame {index} has a missing or duplicate frame_key."
            )
        requested = _decimal(raw.get("requested_timestamp"), f"frames[{index}].requested_timestamp")
        actual = _decimal(raw.get("actual_timestamp"), f"frames[{index}].actual_timestamp")
        if not start <= requested < end or not requested <= actual < end:
            raise DirectedReviewError(
                f"Canonical frame {frame_id!r} is outside the scene time range."
            )
        if previous_timestamp is not None and requested <= previous_timestamp:
            raise DirectedReviewError(
                "Canonical frames must be in strictly increasing timestamp order."
            )
        previous_timestamp = requested
        integer_fields = {}
        for field, minimum in (
            ("pts", 0),
            ("time_base_numerator", 1),
            ("time_base_denominator", 1),
            ("width", 1),
            ("height", 1),
        ):
            value = raw.get(field)
            if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
                raise DirectedReviewError(f"Canonical frame {frame_id!r} has invalid {field}.")
            integer_fields[field] = value
        expected_key = frame_key_for(
            requested,
            integer_fields["pts"],
            integer_fields["time_base_numerator"],
            integer_fields["time_base_denominator"],
        )
        if frame_key != expected_key:
            raise DirectedReviewError(f"Canonical frame {frame_id!r} has an invalid frame_key.")
        image_path = _safe_image_path(archive_root, raw.get("image_path"))
        if not image_path.is_file():
            raise DirectedReviewError(f"Canonical frame image is missing: {image_path}")
        frames.append(
            DirectedFrame(
                frame_id=frame_id,
                frame_key=frame_key,
                requested_timestamp=requested,
                actual_timestamp=actual,
                pts=integer_fields["pts"],
                time_base_numerator=integer_fields["time_base_numerator"],
                time_base_denominator=integer_fields["time_base_denominator"],
                image_path=image_path,
                model_classification="unassessed",
                reason="",
                model_id="No model loaded",
                batch_index=0,
                width=integer_fields["width"],
                height=integer_fields["height"],
            )
        )
        seen_ids.add(frame_id)
        seen_keys.add(frame_key)
    return DirectedReviewSession(
        run_directory=archive_root,
        run_id="archive-only",
        archive_id=str(archive.get("archive_id")),
        movie_path=str(movie.get("source_path", "")),
        movie_fingerprint=movie.get("fingerprint"),
        scene_id=str(scene.get("id", "")),
        scene_title=str(scene.get("title", scene.get("id", ""))),
        scene_start=start,
        scene_end=end,
        model_id="No model loaded",
        sampling_rate=str(sampling.get("sampling_rate", "")),
        batch_size=DEFAULT_REVIEW_GROUP_SIZE,
        frames=tuple(frames),
        archive_directory=archive_root,
    )


def directed_decisions_path(run_directory: str | Path) -> Path:
    return Path(run_directory).expanduser().resolve() / "review" / "decisions.json"


def archive_decisions_path(session: DirectedReviewSession) -> Path:
    root = session.archive_directory or (
        session.run_directory.parent.parent
        if session.run_directory.parent.name == "runs"
        else session.run_directory
    )
    return root / "review" / "decisions.json"


def _now() -> str:
    return datetime.now(UTC).isoformat()


def load_human_decisions(session: DirectedReviewSession) -> dict[str, HumanFrameDecision]:
    if session.native_project_id is not None:
        from aeyes.project.dsa_native_review import load_native_review_state

        return load_native_review_state(session).decisions
    return legacy_review_state(session)[0]


def legacy_review_state(session, *, locked=False):
    path = archive_decisions_path(session)
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        decisions = _migrate_legacy_run_decisions(session)
        if decisions:
            if not locked:
                with _lock_review_write(session):
                    return legacy_review_state(session, locked=True)
            _write_decisions(session, decisions)
            raw = path.read_bytes()
        else:
            raw = None
    except OSError as exc:
        raise DirectedReviewError(f"Unable to read human review decisions: {exc}") from exc
    try:
        decisions = parse_archive_human_decisions(session, json.loads(raw.decode("utf-8"))) if raw is not None else {}
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise DirectedReviewError(f"Unable to read human review decisions: {exc}") from exc
    version = hashlib.sha256(json.dumps([session.archive_id, session.run_id]).encode() + (raw or b"")).hexdigest()
    return decisions, version


def parse_archive_human_decisions(
    session: DirectedReviewSession, payload: object
) -> dict[str, HumanFrameDecision]:
    """Validate an archive snapshot already read by the caller."""
    if not isinstance(payload, Mapping):
        raise DirectedReviewError("Human review decisions root must be an object.")
    if payload.get("schema_version") != DIRECTED_REVIEW_SCHEMA_VERSION:
        raise DirectedReviewError("Unsupported directed review decisions schema version.")
    expected_identity = {
        "archive_id": session.archive_id,
        "movie_fingerprint": session.movie_fingerprint,
        "scene_id": session.scene_id,
        "scene_start_seconds": str(session.scene_start),
        "scene_end_seconds": str(session.scene_end),
        "sampling_rate": session.sampling_rate,
        "frame_count": len(session.frames),
    }
    if any(payload.get(field) != value for field, value in expected_identity.items()):
        raise DirectedReviewError(
            "Human review decisions belong to a different canonical archive or scene."
        )
    raw_decisions = payload.get("decisions")
    if not isinstance(raw_decisions, Mapping):
        raise DirectedReviewError("Human review decisions must contain a decisions object.")
    known_keys = {frame.frame_key for frame in session.frames}
    result: dict[str, HumanFrameDecision] = {}
    for frame_key, raw in raw_decisions.items():
        if frame_key not in known_keys or not isinstance(raw, Mapping):
            raise DirectedReviewError(f"Human decision references an unknown frame: {frame_key!r}.")
        classification = raw.get("classification")
        updated_at = raw.get("updated_at")
        if not isinstance(classification, str) or classification not in HUMAN_CLASSIFICATIONS:
            raise DirectedReviewError(f"Human decision for {frame_key!r} is invalid.")
        if not isinstance(updated_at, str) or not updated_at:
            raise DirectedReviewError(f"Human decision for {frame_key!r} has no updated_at.")
        result[frame_key] = HumanFrameDecision(frame_key, classification, updated_at)
    return result


def _migrate_legacy_run_decisions(session: DirectedReviewSession) -> dict[str, HumanFrameDecision]:
    """Import existing per-run decisions once, rejecting conflicting human labels."""
    root = session.archive_directory or (
        session.run_directory.parent.parent
        if session.run_directory.parent.name == "runs"
        else session.run_directory
    )
    runs = root / "runs"
    if not runs.is_dir():
        return {}
    merged: dict[str, HumanFrameDecision] = {}
    known_keys = {frame.frame_key for frame in session.frames}
    for legacy_path in sorted(runs.glob("*/review/decisions.json")):
        try:
            payload = json.loads(legacy_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise DirectedReviewError(
                f"Unable to migrate legacy decisions from {legacy_path}: {exc}"
            ) from exc
        if (
            not isinstance(payload, Mapping)
            or payload.get("schema_version") != DIRECTED_REVIEW_SCHEMA_VERSION
        ):
            raise DirectedReviewError(
                f"Legacy decisions file is invalid or unsupported: {legacy_path}"
            )
        expected = {
            "archive_id": session.archive_id,
            "movie_fingerprint": session.movie_fingerprint,
            "scene_id": session.scene_id,
            "sampling_rate": session.sampling_rate,
        }
        if any(payload.get(key) != value for key, value in expected.items()):
            continue
        # Older per-run review files stored the preview crop start rather than
        # the canonical scene start. That value is run-specific and must not be
        # used to reject decisions belonging to the same archived scene.
        optional_scene_identity = {
            "scene_start_seconds": str(session.scene_start),
            "scene_end_seconds": str(session.scene_end),
        }
        if any(
            key in payload and payload[key] != value
            for key, value in optional_scene_identity.items()
        ):
            continue
        raw = payload.get("decisions")
        if not isinstance(raw, Mapping):
            raise DirectedReviewError(
                f"Legacy decisions file has no decisions mapping: {legacy_path}"
            )
        for key, item in raw.items():
            if key not in known_keys or not isinstance(item, Mapping):
                raise DirectedReviewError(f"Legacy decision references an unknown frame: {key!r}")
            classification = item.get("classification")
            updated_at = item.get("updated_at")
            if classification not in HUMAN_CLASSIFICATIONS or not isinstance(updated_at, str):
                raise DirectedReviewError(f"Legacy decision for {key!r} is malformed.")
            previous = merged.get(key)
            if previous is not None and previous.classification != classification:
                raise DirectedReviewError(
                    f"Conflicting legacy human decisions exist for frame {key}. Resolve the old run review files before continuing."
                )
            if previous is None or updated_at > previous.updated_at:
                merged[key] = HumanFrameDecision(key, classification, updated_at)
    return merged


def _write_decisions(
    session: DirectedReviewSession,
    decisions: Mapping[str, HumanFrameDecision],
    changed_keys: set[str] | None = None,
) -> None:
    path = archive_decisions_path(session)
    before = None
    capture_failed = False
    if session.project_database is not None and changed_keys is not None:
        try:
            before = path.read_bytes() if path.exists() else None
        except OSError as exc:
            _LOG.warning("DSA database review projection incomplete: %s", exc)
            capture_failed = True
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "schema_version": DIRECTED_REVIEW_SCHEMA_VERSION,
        "archive_id": session.archive_id,
        "movie_fingerprint": session.movie_fingerprint,
        "scene_id": session.scene_id,
        "scene_start_seconds": str(session.scene_start),
        "scene_end_seconds": str(session.scene_end),
        "sampling_rate": session.sampling_rate,
        "frame_count": len(session.frames),
        "updated_at": _now(),
        "decisions": {
            key: {"classification": value.classification, "updated_at": value.updated_at}
            for key, value in sorted(decisions.items())
        },
    }
    text = json.dumps(payload, indent=2, ensure_ascii=False, allow_nan=False) + "\n"
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=".decisions.", suffix=".tmp", dir=path.parent
    )
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary_name, path)
    finally:
        if os.path.exists(temporary_name):
            os.unlink(temporary_name)
    if session.project_database is not None and changed_keys is not None and not capture_failed:
        from aeyes.project.dsa_writer import write_dsa_review

        try:
            write_dsa_review(session.project_database, session, before, text.encode(),
                             changed_keys)
        except Exception as exc:  # noqa: BLE001 - preserve the already-committed legacy review action.
            _LOG.warning("DSA database review projection incomplete or divergent: %s", exc)


@contextmanager
def _lock_review_write(session):
    from aeyes.project.native_worker import _exclusive
    from aeyes.project.staging_files import pinned_root

    parent = archive_decisions_path(session).parent
    parent.mkdir(parents=True, exist_ok=True)
    with _DECISIONS_LOCK, pinned_root(parent), _exclusive(parent / ".decisions.lock", create=True) as available:
        if not available:
            raise LegacyReviewConflict("Another editor is saving. Refresh the editor before saving.")
        yield


def _check_review_version(version, expected_version):
    if expected_version is not None and expected_version != version:
        raise LegacyReviewConflict("Review decisions changed. Refresh the editor before saving.")


def save_human_classification(
    session: DirectedReviewSession,
    frame_key: str,
    classification: str,
    *, expected_version=None,
) -> HumanFrameDecision:
    if not isinstance(classification, str) or classification not in HUMAN_CLASSIFICATIONS:
        raise DirectedReviewError("Human classification must be 'flagged' or 'cleared'.")
    frames_by_key = {frame.frame_key: frame for frame in session.frames}
    if frame_key not in frames_by_key:
        raise DirectedReviewError(f"Unknown directed frame key: {frame_key!r}.")
    with _lock_review_write(session):
        decisions, version = legacy_review_state(session, locked=True)
        _check_review_version(version, expected_version)
        decision = HumanFrameDecision(frame_key, classification, _now())
        decisions[frame_key] = decision
        _write_decisions(session, decisions, {frame_key})
        return decision


def clear_human_classification(session: DirectedReviewSession, frame_key: str, *, expected_version=None) -> None:
    with _lock_review_write(session):
        decisions, version = legacy_review_state(session, locked=True)
        _check_review_version(version, expected_version)
        if frame_key not in decisions:
            raise DirectedReviewError(f"Frame {frame_key!r} has no human classification to clear.")
        del decisions[frame_key]
        _write_decisions(session, decisions, {frame_key})


def effective_classification(
    frame: DirectedFrame,
    decisions: Mapping[str, HumanFrameDecision],
) -> str:
    human = decisions.get(frame.frame_key)
    return human.classification if human is not None else frame.model_classification


def review_groups(
    session: DirectedReviewSession,
    decisions: Mapping[str, HumanFrameDecision],
    *,
    model_filter: str,
    group_size: int = DEFAULT_REVIEW_GROUP_SIZE,
) -> list[dict[str, Any]]:
    """Chunk matching frames for convenient bulk review; chunks have no temporal meaning."""
    if model_filter not in {"flagged", "cleared", "unassessed"}:
        raise DirectedReviewError("Review filter must be 'flagged', 'cleared', or 'unassessed'.")
    if isinstance(group_size, bool) or not isinstance(group_size, int) or group_size < 1:
        raise DirectedReviewError("Review group size must be a positive integer.")
    matching = [frame for frame in session.frames if frame.model_classification == model_filter]
    groups = []
    for offset in range(0, len(matching), group_size):
        members = matching[offset : offset + group_size]
        groups.append(
            {
                "id": f"{model_filter}:{offset // group_size}",
                "model_classification": model_filter,
                "frame_keys": [frame.frame_key for frame in members],
                "frame_count": len(members),
                "reviewed_count": sum(frame.frame_key in decisions for frame in members),
            }
        )
    return groups


def export_human_reference(session: DirectedReviewSession) -> dict[str, Any]:
    """Export reviewed frame labels for reuse by other runs over the same image archive."""
    decisions = load_human_decisions(session)
    if len(decisions) != len(session.frames):
        raise DirectedReviewError(
            "Cannot export ground truth until every frame has a human classification."
        )
    frames = {frame.frame_key: frame for frame in session.frames}
    return {
        "schema_version": DIRECTED_REVIEW_SCHEMA_VERSION,
        "archive_id": session.archive_id,
        "movie_fingerprint": session.movie_fingerprint,
        "scene_id": session.scene_id,
        "scene_start_seconds": str(session.scene_start),
        "scene_end_seconds": str(session.scene_end),
        "sampling_rate": session.sampling_rate,
        "frame_count": len(session.frames),
        "labels": {
            key: {
                "requested_timestamp": str(frames[key].requested_timestamp),
                "actual_timestamp": str(frames[key].actual_timestamp),
                "pts": frames[key].pts,
                "time_base_numerator": frames[key].time_base_numerator,
                "time_base_denominator": frames[key].time_base_denominator,
                "classification": decisions[key].classification,
            }
            for key in sorted(decisions)
        },
    }


def save_human_classifications(
    session: DirectedReviewSession,
    classifications: Mapping[str, str | None],
    *,
    expected_version=None,
) -> dict[str, HumanFrameDecision | None]:
    """Persist classification changes and withdrawals with one atomic write."""
    if not classifications or not classifications.keys() <= {frame.frame_key for frame in session.frames}:
        raise DirectedReviewError("Bulk human decisions contain unknown or missing frame keys.")
    if any(value is not None and value not in HUMAN_CLASSIFICATIONS for value in classifications.values()):
        raise DirectedReviewError("Bulk human classifications must be 'flagged' or 'cleared'.")
    with _lock_review_write(session):
        decisions, version = legacy_review_state(session, locked=True)
        _check_review_version(version, expected_version)
        updated = {}
        for key, value in classifications.items():
            if value is None:
                if key in decisions:
                    del decisions[key]
                    updated[key] = None
            elif key not in decisions or decisions[key].classification != value:
                decisions[key] = updated[key] = HumanFrameDecision(key, value, _now())
        if updated:
            _write_decisions(session, decisions, set(updated))
        return updated


def human_reference_path(run_directory: str | Path) -> Path:
    return Path(run_directory).expanduser().resolve() / "review" / "human-reference.json"


def write_human_reference(session: DirectedReviewSession) -> Path:
    """Write a complete, reusable ground-truth mapping after every frame is reviewed."""
    reference = export_human_reference(session)
    path = human_reference_path(session.run_directory)
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=".human-reference.", suffix=".tmp", dir=path.parent
    )
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as stream:
            json.dump(reference, stream, indent=2, ensure_ascii=False, allow_nan=False)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary_name, path)
    finally:
        if os.path.exists(temporary_name):
            os.unlink(temporary_name)
    return path


def apply_human_reference(
    session: DirectedReviewSession,
    reference_path: str | Path,
) -> int:
    """Apply a reference mapping only when every canonical frame identity matches."""
    try:
        reference = json.loads(Path(reference_path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise DirectedReviewError(f"Unable to read human reference mapping: {exc}") from exc
    if not isinstance(reference, Mapping):
        raise DirectedReviewError("Human reference mapping root must be an object.")
    expected = {
        "archive_id": session.archive_id,
        "movie_fingerprint": session.movie_fingerprint,
        "scene_id": session.scene_id,
        "scene_start_seconds": str(session.scene_start),
        "scene_end_seconds": str(session.scene_end),
        "sampling_rate": session.sampling_rate,
        "frame_count": len(session.frames),
    }
    if reference.get("schema_version") != DIRECTED_REVIEW_SCHEMA_VERSION:
        raise DirectedReviewError("Unsupported human reference schema version.")
    for field, value in expected.items():
        if reference.get(field) != value:
            raise DirectedReviewError(f"Human reference does not match this run's {field}.")
    labels = reference.get("labels")
    if not isinstance(labels, Mapping) or set(labels) != {
        frame.frame_key for frame in session.frames
    }:
        raise DirectedReviewError("Human reference frame identities do not exactly match this run.")
    frames = {frame.frame_key: frame for frame in session.frames}
    classifications = {}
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
        if any(label.get(field) != value for field, value in identity.items()):
            raise DirectedReviewError(f"Human reference identity mismatch for frame {frame_key!r}.")
        classification = label.get("classification")
        if not isinstance(classification, str) or classification not in HUMAN_CLASSIFICATIONS:
            raise DirectedReviewError(
                f"Human reference classification for {frame_key!r} is invalid."
            )
        classifications[frame_key] = classification
    with _lock_review_write(session):
        decisions, _ = legacy_review_state(session, locked=True)
        updated_at = _now()
        decisions.update(
            {
                key: HumanFrameDecision(key, classification, updated_at)
                for key, classification in classifications.items()
            }
        )
        _write_decisions(session, decisions, set(classifications))
    return len(classifications)
