from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum

PASS2_SCHEMA_VERSION = "pass2-1.0.0"
PASS2_ALGORITHM_VERSION = "pass2-boundary-planner-1.0.0"


class Pass2Error(ValueError):
    """Raised when Pass 2 input or planning invariants are violated."""


class BoundarySide(StrEnum):
    START = "start"
    END = "end"


class BoundaryMethod(StrEnum):
    SHOT_ALIGNED = "shot_aligned"
    CONTENT_REFINED = "content_refined"
    DEFAULTED_TO_KEEP = "defaulted_to_keep"
    DEFAULTED_TO_RANGE_LIMIT = "defaulted_to_range_limit"


@dataclass(frozen=True)
class MovieSourceIdentity:
    source_path: str
    file_size_bytes: int
    modified_time_ns: int
    fingerprint: str
    duration_seconds: Decimal | None = None


@dataclass(frozen=True)
class SearchEnvelope:
    """Inclusive/exclusive temporal bounds for one independent boundary search."""

    start: Decimal
    end: Decimal
    include_start: bool
    include_end: bool
    lower_keep_frame_key: str | None = None
    upper_keep_frame_key: str | None = None

    def __post_init__(self) -> None:
        if not self.start.is_finite() or not self.end.is_finite() or self.end < self.start:
            raise Pass2Error("Boundary search envelope must have finite, ordered bounds.")
        if self.start == self.end and not (self.include_start and self.include_end):
            raise Pass2Error("Boundary search envelope is empty.")

    def contains(self, timestamp: Decimal) -> bool:
        if timestamp < self.start or timestamp > self.end:
            return False
        if timestamp == self.start and not self.include_start:
            return False
        return timestamp != self.end or self.include_end


@dataclass(frozen=True)
class BoundaryTask:
    task_id: str
    block_id: str
    side: BoundarySide
    anchor_timestamp: Decimal
    envelope: SearchEnvelope
    barrier_frame_key: str | None
    keep_reference_frame_key: str | None = None
    cut_reference_frame_key: str | None = None
    keep_reference_timestamp: Decimal | None = None
    cut_reference_timestamp: Decimal | None = None


@dataclass(frozen=True)
class Pass2BlockPlan:
    block_id: str
    frame_keys: tuple[str, ...]
    source_start: Decimal
    source_end: Decimal
    preceding_keep_frame_key: str | None
    following_keep_frame_key: str | None
    start_task: BoundaryTask
    end_task: BoundaryTask


@dataclass(frozen=True)
class Pass2Plan:
    archive_id: str
    source_run_id: str
    scene_id: str
    revision: int
    revision_sha256: str
    decision_fingerprint: str
    blocks: tuple[Pass2BlockPlan, ...]

    @property
    def boundary_task_count(self) -> int:
        return len(self.blocks) * 2
