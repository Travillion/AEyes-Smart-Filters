from __future__ import annotations

import json
from dataclasses import dataclass, field
from decimal import Decimal
from enum import StrEnum
from fractions import Fraction

from aeyes.analysis.windows import AnalysisWindow
from aeyes.video.sampler import SampledFrame


class ManifestFrameRole(StrEnum):
    """Whether an attached image is assessed or supplied only as context."""

    TARGET = "target"
    CONTEXT = "context"


@dataclass(frozen=True)
class SampledFrameIdentity:
    """Stable source-frame identity, independent of batch position and image order."""

    timestamp: Decimal
    pts: int
    time_base: Fraction

    @classmethod
    def from_frame(cls, frame: SampledFrame) -> SampledFrameIdentity:
        timestamp = frame.timestamp
        if (
            not isinstance(timestamp, Decimal)
            or not timestamp.is_finite()
            or timestamp < 0
        ):
            raise ValueError(
                "Sampled frame timestamp must be a finite, non-negative Decimal."
            )
        if isinstance(frame.pts, bool) or not isinstance(frame.pts, int):
            raise ValueError("Sampled frame PTS must be an integer.")
        time_base = Fraction(frame.time_base)
        if time_base <= 0:
            raise ValueError("Sampled frame time base must be positive.")
        return cls(timestamp=timestamp, pts=frame.pts, time_base=time_base)


class FrameIdRegistry:
    """Assign stable opaque IDs to sampled source frames for one movie run.

    Keep one registry for the lifetime of a movie-level Pass 1 run. Reindexed
    copies and frames shared between overlapping windows resolve to the same ID
    because identity is based on source timing metadata, not SampledFrame.index.
    """

    def __init__(self) -> None:
        self._ids_by_identity: dict[SampledFrameIdentity, str] = {}

    def assign(self, frame: SampledFrame) -> str:
        """Return the existing ID for this source frame or assign a new one."""
        identity = SampledFrameIdentity.from_frame(frame)
        frame_id = self._ids_by_identity.get(identity)
        if frame_id is None:
            frame_id = f"F{len(self._ids_by_identity) + 1:03d}"
            self._ids_by_identity[identity] = frame_id
        return frame_id

    def __len__(self) -> int:
        return len(self._ids_by_identity)


@dataclass(frozen=True)
class Pass1ManifestEntry:
    """One attached image and its model-visible assessment role."""

    role: ManifestFrameRole
    frame_id: str | None
    frame: SampledFrame = field(repr=False, compare=False)

    def __post_init__(self) -> None:
        if not isinstance(self.role, ManifestFrameRole):
            raise TypeError("Manifest entry role must be a ManifestFrameRole.")
        if self.role is ManifestFrameRole.TARGET:
            if not isinstance(self.frame_id, str) or not self.frame_id:
                raise ValueError(
                    "Assessment-target manifest entries require a frame ID."
                )
        elif self.frame_id is not None:
            raise ValueError(
                "Context-only manifest entries must not expose a frame ID."
            )

    def to_dict(self) -> dict[str, str]:
        """Return the model-visible entry; attachment order supplies image mapping."""
        entry = {"role": self.role.value}
        if self.frame_id is not None:
            entry["frame_id"] = self.frame_id
        return entry


@dataclass(frozen=True)
class Pass1InputManifest:
    """Ordered manifest whose entries align one-to-one with attached images."""

    entries: tuple[Pass1ManifestEntry, ...]

    def __post_init__(self) -> None:
        if not self.entries:
            raise ValueError("A Pass 1 input manifest must contain at least one image.")
        if any(not isinstance(entry, Pass1ManifestEntry) for entry in self.entries):
            raise TypeError("Manifest entries must be Pass1ManifestEntry instances.")
        target_ids = self.target_frame_ids
        if not target_ids:
            raise ValueError(
                "A Pass 1 input manifest must contain at least one target image."
            )
        if len(set(target_ids)) != len(target_ids):
            raise ValueError("Target frame IDs must be unique within a manifest.")

    @property
    def target_frame_ids(self) -> tuple[str, ...]:
        """Opaque IDs in the exact order expected from the model response."""
        return tuple(
            entry.frame_id
            for entry in self.entries
            if entry.role is ManifestFrameRole.TARGET and entry.frame_id is not None
        )

    @property
    def frames(self) -> tuple[SampledFrame, ...]:
        """Images in the exact attachment order represented by the manifest."""
        return tuple(entry.frame for entry in self.entries)

    @property
    def target_frames(self) -> tuple[SampledFrame, ...]:
        """Assessment-target frames in submitted-target order."""
        return tuple(
            entry.frame
            for entry in self.entries
            if entry.role is ManifestFrameRole.TARGET
        )

    @property
    def context_frames(self) -> tuple[SampledFrame, ...]:
        """Context-only frames in attachment order."""
        return tuple(
            entry.frame
            for entry in self.entries
            if entry.role is ManifestFrameRole.CONTEXT
        )

    def frame_for_id(self, frame_id: str) -> SampledFrame:
        """Resolve a model-returned target ID to its exact Python-owned image."""
        for entry in self.entries:
            if entry.role is ManifestFrameRole.TARGET and entry.frame_id == frame_id:
                return entry.frame
        raise KeyError(f"Unknown assessment-target frame ID: {frame_id!r}")

    def to_dict(self) -> dict[str, list[dict[str, str]]]:
        """Serialize roles and target IDs in the same order as attached images."""
        return {"images": [entry.to_dict() for entry in self.entries]}

    def to_json(self) -> str:
        """Serialize the manifest for insertion into the v3 user prompt."""
        return json.dumps(self.to_dict(), separators=(",", ":"), ensure_ascii=False)


def build_pass1_input_manifest(
    window: AnalysisWindow[SampledFrame],
    *,
    primary_region_end: Decimal,
    frame_ids: FrameIdRegistry,
) -> Pass1InputManifest:
    """Build an ordered target/context manifest using Python-owned window ownership.

    Frames before primary_region_end are targets owned by this window. Frames
    at or after the boundary are successor-owned context. The input frame order
    is preserved exactly; callers must provide timestamp-ordered window frames.
    """
    if (
        not isinstance(primary_region_end, Decimal)
        or not primary_region_end.is_finite()
        or not window.start < primary_region_end <= window.end
    ):
        raise ValueError(
            "Primary-region end must be finite and inside the window after its start."
        )
    if not window.frames:
        raise ValueError(
            f"Analysis window {window.index} has no sampled frames to manifest."
        )

    validated_frames: list[tuple[SampledFrame, SampledFrameIdentity]] = []
    previous_timestamp: Decimal | None = None
    seen_identities: set[SampledFrameIdentity] = set()

    for frame in window.frames:
        identity = SampledFrameIdentity.from_frame(frame)
        if previous_timestamp is not None and identity.timestamp < previous_timestamp:
            raise ValueError(
                "Manifest frames must be ordered by actual movie timestamp."
            )
        previous_timestamp = identity.timestamp
        if not window.start <= identity.timestamp < window.end:
            raise ValueError(
                "Manifest frame timestamp must be inside the analysis window."
            )
        if identity in seen_identities:
            raise ValueError(
                "The same sampled source frame cannot be attached more than once."
            )
        seen_identities.add(identity)
        validated_frames.append((frame, identity))

    entries: list[Pass1ManifestEntry] = []
    for frame, identity in validated_frames:
        frame_id = frame_ids.assign(frame)
        if identity.timestamp < primary_region_end:
            entries.append(
                Pass1ManifestEntry(
                    role=ManifestFrameRole.TARGET,
                    frame_id=frame_id,
                    frame=frame,
                )
            )
        else:
            entries.append(
                Pass1ManifestEntry(
                    role=ManifestFrameRole.CONTEXT,
                    frame_id=None,
                    frame=frame,
                )
            )

    return Pass1InputManifest(tuple(entries))
