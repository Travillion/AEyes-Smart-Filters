from __future__ import annotations

from collections.abc import Iterable

from aeyes.analysis.models import Finding
from aeyes.analysis.windows import AnalysisWindow


class MockAnalyzer:
    """Return configured findings that overlap each requested window.

    This analyzer performs no image inference. It provides deterministic
    behavior for exercising orchestration and downstream result handling.
    A finding may be returned by more than one overlapping window; callers
    should reconcile duplicates in a later, explicit post-processing stage.
    """

    def __init__(self, findings: Iterable[Finding] = ()) -> None:
        self._findings = tuple(findings)
        self.windows_seen: list[int] = []

    def analyze(self, window: AnalysisWindow) -> tuple[Finding, ...]:
        self.windows_seen.append(window.index)
        return tuple(
            finding
            for finding in self._findings
            if finding.time_range.start < window.end
            and finding.time_range.end > window.start
        )
