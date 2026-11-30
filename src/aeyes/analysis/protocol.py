from __future__ import annotations

from collections.abc import Iterable
from typing import Protocol

from aeyes.analysis.models import Finding
from aeyes.analysis.windows import AnalysisWindow


class Analyzer(Protocol):
    """Interface implemented by local or remote content analyzers."""

    def analyze(self, window: AnalysisWindow) -> Iterable[Finding]:
        """Analyze one window and return findings on the absolute movie timeline."""
        ...
