from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any, Protocol

from aeyes.analysis.iterative import FrameRequest
from aeyes.analysis.windows import AnalysisWindow
from aeyes.video.sampler import SampledFrame


class IterativeAnalyzer(Protocol):
    """Return one raw v2 response for the exact frames in the supplied window."""

    def analyze(self, window: AnalysisWindow) -> str | Mapping[str, Any]:
        ...


class AdditionalFrameProvider(Protocol):
    """Extract frames requested by the analyzer without exposing decoder control."""

    def extract(
        self,
        window: AnalysisWindow,
        request: FrameRequest,
    ) -> Iterable[SampledFrame]:
        ...
