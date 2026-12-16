from __future__ import annotations

import hashlib
import json
import os
import tempfile
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path

from aeyes.analysis.directed_review import (
    DirectedFrame,
    DirectedReviewSession,
    HumanFrameDecision,
)

BLOCK_SCHEMA_VERSION = "1.2.0"


class DirectedBlockError(ValueError):
    """Raised when directed-scene editorial decisions are invalid."""


@dataclass(frozen=True)
class EditorialFrame:
    frame_key: str
    requested_timestamp: str
    end_timestamp: str
    content_classification: str
    decision_source: str
    editorial_status: str
    editorial_override: bool


@dataclass(frozen=True)
class DetectedSequence:
    sequence_id: str
    frame_keys: tuple[str, ...]
    start_timestamp: str
    end_timestamp: str
    model_only_count: int
    human_overridden_count: int
    editorial_override_count: int


@dataclass(frozen=True)
class InterveningGap:
    frame_keys: tuple[str, ...]
    start_timestamp: str
    end_timestamp: str
    classification: str


@dataclass(frozen=True)
class ObjectionableBlock:
    block_id: str
    sequence_ids: tuple[str, ...]
    frame_keys: tuple[str, ...]
    start_timestamp: str
    end_timestamp: str
    model_only_count: int
    human_overridden_count: int
    editorial_override_count: int


@dataclass(frozen=True)
class BlockDraft:
    archive_id: str
    source_run_id: str
    scene_id: str
    decision_fingerprint: str
    frames: tuple[EditorialFrame, ...]
    sequences: tuple[DetectedSequence, ...]
    gaps: tuple[InterveningGap, ...]
    blocks: tuple[ObjectionableBlock, ...]
    editorial_overrides: tuple[tuple[str, str], ...]
    cut_frame_keys: tuple[str, ...]
    keep_frame_keys: tuple[str, ...]


def _effective_frames(
    session: DirectedReviewSession,
    decisions: Mapping[str, HumanFrameDecision],
) -> tuple[tuple[DirectedFrame, str, str], ...]:
    known = {frame.frame_key for frame in session.frames}
    unknown = set(decisions) - known
    if unknown:
        raise DirectedBlockError(
            f"Human decisions reference unknown frames: {sorted(unknown)!r}"
        )
    result = []
    for frame in session.frames:
        human = decisions.get(frame.frame_key)
        if human is not None:
            result.append((frame, human.classification, "human"))
        else:
            result.append((frame, frame.model_classification, "model"))
    unresolved = [
        frame.frame_key
        for frame, classification, _ in result
        if classification == "unassessed"
    ]
    if unresolved:
        raise DirectedBlockError(
            "Complete directed scene review before building cuts; "
            f"{len(unresolved)} frame(s) remain unassessed."
        )
    return tuple(result)


def _fingerprint(
    session: DirectedReviewSession,
    decisions: Mapping[str, HumanFrameDecision],
) -> str:
    payload = {
        "run_id": session.run_id,
        "archive_id": session.archive_id,
        "decisions": {key: value.classification for key, value in sorted(decisions.items())},
        "model": [[frame.frame_key, frame.model_classification] for frame in session.frames],
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def build_block_draft(
    session: DirectedReviewSession,
    decisions: Mapping[str, HumanFrameDecision],
    editorial_overrides: Mapping[str, str] | None = None,
) -> BlockDraft:
    """Build chronological cut/keep runs without modifying content decisions.

    Flagged frames default to cut and cleared frames default to keep. Explicit
    editorial overrides can set either status for any assessed frame.
    """
    classified = _effective_frames(session, decisions)
    overrides = dict(editorial_overrides or {})
    known_keys = {frame.frame_key for frame, _, _ in classified}
    unknown = set(overrides) - known_keys
    if unknown:
        raise DirectedBlockError(
            f"Editorial overrides reference unknown frames: {sorted(unknown)!r}"
        )
    invalid = {
        key: value
        for key, value in overrides.items()
        if not isinstance(value, str) or value not in {"cut", "keep"}
    }
    if invalid:
        raise DirectedBlockError("Editorial override values must be 'cut' or 'keep'.")

    intervals = sorted(
        session.frames[index + 1].requested_timestamp - frame.requested_timestamp
        for index, frame in enumerate(session.frames[:-1])
    )
    frame_interval = (
        intervals[len(intervals) // 2]
        if intervals
        else session.scene_end - session.frames[-1].requested_timestamp
    )

    def timestamp_after(index: int) -> str:
        if index + 1 < len(classified):
            return str(classified[index + 1][0].requested_timestamp)
        return str(
            min(
                session.scene_end,
                classified[index][0].requested_timestamp + frame_interval,
            )
        )

    frame_statuses = []
    for index, (frame, classification, source) in enumerate(classified):
        default_status = "cut" if classification == "flagged" else "keep"
        override = frame.frame_key in overrides
        status = overrides.get(frame.frame_key, default_status)
        frame_statuses.append(
            EditorialFrame(
                frame_key=frame.frame_key,
                requested_timestamp=str(frame.requested_timestamp),
                end_timestamp=timestamp_after(index),
                content_classification=classification,
                decision_source=source,
                editorial_status=status,
                editorial_override=override,
            )
        )

    sequences: list[DetectedSequence] = []
    gaps: list[InterveningGap] = []
    current: list[int] = []
    current_status: str | None = None
    runs: list[tuple[str, list[int]]] = []
    for index, item in enumerate(frame_statuses):
        if current_status != item.editorial_status:
            if current:
                runs.append((current_status, current))
            current = []
            current_status = item.editorial_status
        current.append(index)
    if current:
        runs.append((current_status, current))

    for status, indices in runs:
        keys = tuple(frame_statuses[i].frame_key for i in indices)
        start = frame_statuses[indices[0]].requested_timestamp
        end = timestamp_after(indices[-1])
        if status == "cut":
            sequence_id = f"sequence-{len(sequences) + 1:04d}"
            members = [classified[i] for i in indices]
            sequences.append(
                DetectedSequence(
                    sequence_id=sequence_id,
                    frame_keys=keys,
                    start_timestamp=start,
                    end_timestamp=end,
                    model_only_count=sum(source == "model" for _, _, source in members),
                    human_overridden_count=sum(source == "human" for _, _, source in members),
                    editorial_override_count=sum(
                        frame_statuses[i].editorial_override for i in indices
                    ),
                )
            )
        else:
            gaps.append(
                InterveningGap(
                    frame_keys=keys,
                    start_timestamp=start,
                    end_timestamp=end,
                    classification="keep",
                )
            )

    # Cut runs are already maximal chronological runs; each becomes one Pass 2 block.
    blocks = []
    for sequence in sequences:
        blocks.append(
            ObjectionableBlock(
                block_id=f"block-{len(blocks) + 1:04d}",
                sequence_ids=(sequence.sequence_id,),
                frame_keys=sequence.frame_keys,
                start_timestamp=sequence.start_timestamp,
                end_timestamp=sequence.end_timestamp,
                model_only_count=sequence.model_only_count,
                human_overridden_count=sequence.human_overridden_count,
                editorial_override_count=sequence.editorial_override_count,
            )
        )

    return BlockDraft(
        archive_id=session.archive_id,
        source_run_id=session.run_id,
        scene_id=session.scene_id,
        decision_fingerprint=_fingerprint(session, decisions),
        frames=tuple(frame_statuses),
        sequences=tuple(sequences),
        gaps=tuple(gaps),
        blocks=tuple(blocks),
        editorial_overrides=tuple(sorted(overrides.items())),
        cut_frame_keys=tuple(
            item.frame_key for item in frame_statuses if item.editorial_status == "cut"
        ),
        keep_frame_keys=tuple(
            item.frame_key for item in frame_statuses if item.editorial_status == "keep"
        ),
    )


def block_draft_payload(draft: BlockDraft) -> dict:
    return {
        "schema_version": BLOCK_SCHEMA_VERSION,
        "archive_id": draft.archive_id,
        "source_run_id": draft.source_run_id,
        "scene_id": draft.scene_id,
        "decision_fingerprint": draft.decision_fingerprint,
        "created_at": datetime.now(UTC).isoformat(),
        "frames": [asdict(item) for item in draft.frames],
        "sequences": [asdict(item) for item in draft.sequences],
        "gaps": [asdict(item) for item in draft.gaps],
        "blocks": [asdict(item) for item in draft.blocks],
        "editorial_overrides": dict(draft.editorial_overrides),
        "cut_frame_keys": list(draft.cut_frame_keys),
        "keep_frame_keys": list(draft.keep_frame_keys),
    }


def save_block_draft(session: DirectedReviewSession, draft: BlockDraft) -> Path:
    """Persist a new immutable revision under the canonical archive's review folder."""
    if draft.archive_id != session.archive_id or draft.source_run_id != session.run_id:
        raise DirectedBlockError("Block draft does not belong to the active archive and model run.")
    directory = (
        (session.archive_directory or session.run_directory)
        / "review"
        / "block-configurations"
    )
    directory.mkdir(parents=True, exist_ok=True)
    existing = [
        int(path.stem.removeprefix("revision-"))
        for path in directory.glob("revision-*.json")
        if path.stem.removeprefix("revision-").isdigit()
    ]
    revision = max(existing, default=0) + 1
    path = directory / f"revision-{revision:03d}.json"
    payload = block_draft_payload(draft)
    payload["revision"] = revision
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=".blocks.", suffix=".tmp", dir=directory
    )
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as stream:
            json.dump(payload, stream, indent=2, ensure_ascii=False, allow_nan=False)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary_name, path)
    finally:
        if os.path.exists(temporary_name):
            os.unlink(temporary_name)
    return path
