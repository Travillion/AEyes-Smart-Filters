from __future__ import annotations

from collections.abc import Iterable

from aeyes.analysis.models import Finding
from aeyes.analysis.protocol import Analyzer
from aeyes.analysis.windows import AnalysisWindow


def analyze_windows(
    windows: Iterable[AnalysisWindow],
    analyzer: Analyzer,
) -> tuple[Finding, ...]:
    """Analyze windows sequentially and collect findings in returned order.

    Windows are not materialized up front, so a streaming window iterator can
    release frames as soon as each analyzer call completes. Findings from
    overlapping windows are intentionally preserved, including duplicates;
    deduplication requires category-specific policy and belongs in a later
    stage.
    """
    findings: list[Finding] = []
    for window in windows:
        findings.extend(analyzer.analyze(window))
    return tuple(findings)
