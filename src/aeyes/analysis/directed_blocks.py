from __future__ import annotations

import hashlib
import json
import os
import tempfile
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from itertools import pairwise
from pathlib import Path

from aeyes.analysis.directed_review import (
    DirectedFrame,
    DirectedReviewSession,
    HumanFrameDecision,
)

BLOCK_SCHEMA_VERSION = "1.1.0"


class DirectedBlockError(ValueError):
    """Raised when directed-scene block definitions are invalid."""


@dataclass(frozen=True)
class ClassifiedFrame:
    frame: DirectedFrame
    classification: str
    decision_source: str


@dataclass(frozen=True)
class DetectedSequence:
    sequence_id: str
    frame_keys: tuple[str, ...]
    start_timestamp: str
    end_timestamp: str
    model_only_count: int
    human_overridden_count: int


@dataclass(frozen=True)
class InterveningGap:
    left_sequence_id: str
    right_sequence_id: str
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


@dataclass(frozen=True)
class BlockDraft:
    archive_id: str
    source_run_id: str
    scene_id: str
    decision_fingerprint: str
    sequences: tuple[DetectedSequence, ...]
    gaps: tuple[InterveningGap, ...]
    blocks: tuple[ObjectionableBlock, ...]
    merged_sequence_pairs: tuple[tuple[str, str], ...]
    excluded_frame_keys: tuple[str, ...]
    unresolved_frame_keys: tuple[str, ...]


def _effective_frames(
    session: DirectedReviewSession,
    decisions: Mapping[str, HumanFrameDecision],
) -> tuple[ClassifiedFrame, ...]:
    result = []
    known = {frame.frame_key for frame in session.frames}
    unknown = set(decisions) - known
    if unknown:
        raise DirectedBlockError(f"Human decisions reference unknown frames: {sorted(unknown)!r}")
    for frame in session.frames:
        human = decisions.get(frame.frame_key)
        if human is not None:
            result.append(ClassifiedFrame(frame, human.classification, "human"))
        else:
            result.append(ClassifiedFrame(frame, frame.model_classification, "model"))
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
    merged_sequence_pairs: tuple[tuple[str, str], ...] = (),
    excluded_frame_keys: tuple[str, ...] = (),
) -> BlockDraft:
    """Build flagged sequences and editorial blocks without changing review decisions.

    Model-only decisions are valid. Unassessed frames are preserved as unresolved
    boundaries and are never implicitly treated as clear or bridged.
    """
    classified = _effective_frames(session, decisions)
    known_keys = {item.frame.frame_key for item in classified}
    unknown_exclusions = set(excluded_frame_keys) - known_keys
    if unknown_exclusions:
        raise DirectedBlockError(
            f"Editorial exclusions reference unknown frames: {sorted(unknown_exclusions)!r}"
        )
    effective_by_key = {item.frame.frame_key: item for item in classified}
    invalid_exclusions = [
        key for key in excluded_frame_keys if effective_by_key[key].classification != "flagged"
    ]
    if invalid_exclusions:
        raise DirectedBlockError(
            "Only effectively flagged frames can be excluded from the cut: "
            f"{sorted(invalid_exclusions)!r}"
        )
    excluded = set(excluded_frame_keys)
    sequences: list[DetectedSequence] = []
    unresolved: list[str] = []
    current: list[ClassifiedFrame] = []

    def finish_sequence() -> None:
        if not current:
            return
        keys = tuple(item.frame.frame_key for item in current)
        sequences.append(
            DetectedSequence(
                sequence_id=f"sequence-{len(sequences) + 1:04d}",
                frame_keys=keys,
                start_timestamp=str(current[0].frame.requested_timestamp),
                end_timestamp=str(current[-1].frame.requested_timestamp),
                model_only_count=sum(item.decision_source == "model" for item in current),
                human_overridden_count=sum(item.decision_source == "human" for item in current),
            )
        )
        current.clear()

    for item in classified:
        if item.classification == "flagged" and item.frame.frame_key not in excluded:
            current.append(item)
        else:
            finish_sequence()
            if item.classification == "unassessed":
                unresolved.append(item.frame.frame_key)
            elif item.classification == "flagged":
                # Editorially excluded flagged frames are kept in the movie.
                pass
            elif item.classification != "cleared":
                raise DirectedBlockError(
                    f"Unsupported effective classification {item.classification!r}"
                )
    finish_sequence()

    sequence_by_id = {sequence.sequence_id: sequence for sequence in sequences}
    frame_by_key = {item.frame.frame_key: item for item in classified}
    gaps: list[InterveningGap] = []
    frame_positions = {item.frame.frame_key: index for index, item in enumerate(classified)}
    for left, right in pairwise(sequences):
        left_index = frame_positions[left.frame_keys[-1]]
        right_index = frame_positions[right.frame_keys[0]]
        between = classified[left_index + 1 : right_index]
        if not between or any(
            item.classification not in {"cleared", "flagged"}
            or (item.classification == "flagged" and item.frame.frame_key not in excluded)
            for item in between
        ):
            # Unassessed frames split sequences and are not bridgeable.
            continue
        gap_classification = (
            "excluded" if any(item.frame.frame_key in excluded for item in between) else "cleared"
        )
        gaps.append(
            InterveningGap(
                left_sequence_id=left.sequence_id,
                right_sequence_id=right.sequence_id,
                frame_keys=tuple(item.frame.frame_key for item in between),
                start_timestamp=str(between[0].frame.requested_timestamp),
                end_timestamp=str(between[-1].frame.requested_timestamp),
                classification=gap_classification,
            )
        )

    valid_pairs = set()
    for pair in merged_sequence_pairs:
        if not isinstance(pair, tuple) or len(pair) != 2:
            raise DirectedBlockError("Each merge selection must be a pair of sequence IDs.")
        left_id, right_id = pair
        if left_id not in sequence_by_id or right_id not in sequence_by_id:
            raise DirectedBlockError(f"Merge selection references an unknown sequence: {pair!r}")
        left_pos = next(
            i for i, sequence in enumerate(sequences) if sequence.sequence_id == left_id
        )
        right_pos = next(
            i for i, sequence in enumerate(sequences) if sequence.sequence_id == right_id
        )
        if right_pos != left_pos + 1:
            raise DirectedBlockError("Only adjacent sequences can be merged.")
        if not any(
            g.left_sequence_id == left_id
            and g.right_sequence_id == right_id
            and g.classification == "cleared"
            for g in gaps
        ):
            raise DirectedBlockError(
                "Sequences separated by cleared or excluded frames cannot be merged."
            )
        valid_pairs.add((left_id, right_id))

    blocks: list[ObjectionableBlock] = []
    block_sequences: list[DetectedSequence] = []
    for sequence in sequences:
        previous_pair = (
            (block_sequences[-1].sequence_id, sequence.sequence_id) if block_sequences else None
        )
        if previous_pair is not None and previous_pair not in valid_pairs:
            blocks.append(_make_block(block_sequences, frame_by_key))
            block_sequences = []
        block_sequences.append(sequence)
    if block_sequences:
        blocks.append(_make_block(block_sequences, frame_by_key))

    return BlockDraft(
        archive_id=session.archive_id,
        source_run_id=session.run_id,
        scene_id=session.scene_id,
        decision_fingerprint=_fingerprint(session, decisions),
        sequences=tuple(sequences),
        gaps=tuple(gaps),
        blocks=tuple(blocks),
        merged_sequence_pairs=tuple(sorted(valid_pairs)),
        excluded_frame_keys=tuple(
            item.frame.frame_key for item in classified if item.frame.frame_key in excluded
        ),
        unresolved_frame_keys=tuple(unresolved),
    )


def _make_block(
    sequences: list[DetectedSequence],
    frame_by_key: Mapping[str, ClassifiedFrame],
) -> ObjectionableBlock:
    keys = tuple(key for sequence in sequences for key in sequence.frame_keys)
    members = [frame_by_key[key] for key in keys]
    return ObjectionableBlock(
        block_id=f"block-{len(sequences):04d}-{sequences[0].sequence_id}",
        sequence_ids=tuple(sequence.sequence_id for sequence in sequences),
        frame_keys=keys,
        start_timestamp=sequences[0].start_timestamp,
        end_timestamp=sequences[-1].end_timestamp,
        model_only_count=sum(item.decision_source == "model" for item in members),
        human_overridden_count=sum(item.decision_source == "human" for item in members),
    )


def block_draft_payload(draft: BlockDraft) -> dict:
    return {
        "schema_version": BLOCK_SCHEMA_VERSION,
        "archive_id": draft.archive_id,
        "source_run_id": draft.source_run_id,
        "scene_id": draft.scene_id,
        "decision_fingerprint": draft.decision_fingerprint,
        "created_at": datetime.now(UTC).isoformat(),
        "sequences": [asdict(item) for item in draft.sequences],
        "gaps": [asdict(item) for item in draft.gaps],
        "blocks": [asdict(item) for item in draft.blocks],
        "merged_sequence_pairs": [list(pair) for pair in draft.merged_sequence_pairs],
        "excluded_frame_keys": list(draft.excluded_frame_keys),
        "unresolved_frame_keys": list(draft.unresolved_frame_keys),
    }


def save_block_draft(session: DirectedReviewSession, draft: BlockDraft) -> Path:
    """Persist a new immutable revision under the canonical archive's review folder."""
    if draft.archive_id != session.archive_id or draft.source_run_id != session.run_id:
        raise DirectedBlockError("Block draft does not belong to the active archive and model run.")
    root = session.archive_directory or session.run_directory
    directory = root / "review" / "block-configurations"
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
    descriptor, temporary_name = tempfile.mkstemp(prefix=".blocks.", suffix=".tmp", dir=directory)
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
