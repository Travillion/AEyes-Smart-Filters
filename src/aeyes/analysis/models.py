from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import TypeAlias

from aeyes.analysis.taxonomy import (
    FindingCategory,
    FindingSubcategory,
    normalize_category,
    normalize_subcategory,
)
from aeyes.video.timestamps import TimeRange

Confidence: TypeAlias = Decimal


@dataclass(frozen=True)
class EvidenceFrame:
    """Reference a sampled frame without retaining another image copy."""

    sample_index: int
    timestamp: Decimal

    def __post_init__(self) -> None:
        if self.sample_index < 0:
            raise ValueError("Evidence frame index cannot be negative.")
        if not self.timestamp.is_finite() or self.timestamp < 0:
            raise ValueError("Evidence frame timestamp must be finite and non-negative.")


@dataclass(frozen=True)
class Finding:
    """A validated, categorized content finding on the original movie timeline."""

    category: FindingCategory
    time_range: TimeRange
    confidence: Confidence
    description: str
    evidence_frames: tuple[EvidenceFrame, ...] = ()
    subcategory: FindingSubcategory | None = None

    def __post_init__(self) -> None:
        category = normalize_category(self.category)
        subcategory = normalize_subcategory(category, self.subcategory)
        object.__setattr__(self, "category", category)
        object.__setattr__(self, "subcategory", subcategory)

        if not self.description.strip():
            raise ValueError("Finding description cannot be empty.")
        if not self.confidence.is_finite() or not Decimal(0) <= self.confidence <= Decimal(1):
            raise ValueError("Finding confidence must be between 0 and 1.")
        if not isinstance(self.evidence_frames, tuple):
            raise TypeError("Evidence frames must be provided as a tuple.")
