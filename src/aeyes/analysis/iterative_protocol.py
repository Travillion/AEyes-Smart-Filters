from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Protocol

from aeyes.analysis.iterative import FrameRequest
from aeyes.analysis.windows import AnalysisWindow
from aeyes.video.sampler import SampledFrame


@dataclass(frozen=True)
class IterativeAnalysisContext:
    """Pipeline-owned limits and window ownership supplied with each model turn."""

    primary_region_end: Decimal
    has_successor: bool
    remaining_image_budget: int
    request_round: int


class IterativeAnalyzer(Protocol):
    """Return one raw v2 response for the exact frames and context supplied."""

    def analyze(
        self,
        window: AnalysisWindow,
        context: IterativeAnalysisContext,
    ) -> str | Mapping[str, Any]:
        ...


class AdditionalFrameProvider(Protocol):
    """Extract frames requested by the analyzer without exposing decoder control."""

    def extract(
        self,
        window: AnalysisWindow,
        request: FrameRequest,
    ) -> Iterable[SampledFrame]:
        ...
