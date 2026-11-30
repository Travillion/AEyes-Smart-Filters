from decimal import Decimal

import pytest

from aeyes.analysis.mock import MockAnalyzer
from aeyes.analysis.models import EvidenceFrame, Finding
from aeyes.analysis.pipeline import analyze_windows
from aeyes.analysis.windows import AnalysisWindow, iter_analysis_windows
from aeyes.video.timestamps import TimeRange


def make_finding(
    start: str = "13",
    end: str = "16",
    category: str = "nudity",
) -> Finding:
    return Finding(
        category=category,
        time_range=TimeRange(Decimal(start), Decimal(end)),
        confidence=Decimal("0.95"),
        description="Deterministic test finding",
        evidence_frames=(EvidenceFrame(4, Decimal("14")),),
    )


def make_windows():
    return iter_analysis_windows([], movie_duration=30)


def test_finding_keeps_absolute_timestamps_and_evidence_references():
    finding = make_finding()

    assert finding.time_range.start == Decimal("13")
    assert finding.time_range.end == Decimal("16")
    assert finding.evidence_frames == (EvidenceFrame(4, Decimal("14")),)


@pytest.mark.parametrize("confidence", [Decimal("-0.01"), Decimal("1.01"), Decimal("NaN")])
def test_finding_rejects_invalid_confidence(confidence):
    with pytest.raises(ValueError, match="confidence"):
        Finding(
            category="violence",
            time_range=TimeRange(Decimal(1), Decimal(2)),
            confidence=confidence,
            description="Invalid confidence",
        )


@pytest.mark.parametrize(
    ("category", "description"),
    [("", "description"), ("nudity", " ")],
)
def test_finding_rejects_empty_required_text(category, description):
    with pytest.raises(ValueError):
        Finding(
            category=category,
            time_range=TimeRange(Decimal(1), Decimal(2)),
            confidence=Decimal("0.5"),
            description=description,
        )


def test_evidence_frame_rejects_invalid_reference():
    with pytest.raises(ValueError):
        EvidenceFrame(-1, Decimal("2"))
    with pytest.raises(ValueError):
        EvidenceFrame(1, Decimal("-0.1"))


def test_mock_analyzer_returns_only_findings_overlapping_window():
    matching = make_finding("13", "16")
    before = make_finding("1", "2", "violence")
    after = make_finding("28", "29", "gore")
    analyzer = MockAnalyzer([before, matching, after])

    windows = list(make_windows())

    assert analyzer.analyze(windows[1]) == (matching,)
    assert analyzer.windows_seen == [1]


def test_pipeline_analyzes_windows_sequentially_and_collects_results():
    finding = make_finding()
    analyzer = MockAnalyzer([finding])

    results = analyze_windows(make_windows(), analyzer)

    assert results == (finding, finding)
    assert analyzer.windows_seen == [0, 1, 2]


def test_pipeline_accepts_a_lazy_window_iterator():
    observed: list[int] = []

    class RecordingAnalyzer:
        def analyze(self, window: AnalysisWindow):
            observed.append(window.index)
            return ()

    def windows():
        for window in make_windows():
            assert len(observed) == window.index
            yield window

    assert analyze_windows(windows(), RecordingAnalyzer()) == ()
    assert observed == [0, 1, 2]


def test_mock_analyzer_returns_empty_for_no_configured_findings():
    assert analyze_windows(make_windows(), MockAnalyzer()) == ()


@pytest.mark.parametrize(
    ("category", "subcategory"),
    [
        ("nudity", "female_breast"),
        ("nudity", "male_genitalia"),
        ("nudity", "female_genitalia"),
        ("nudity", "buttocks"),
        ("nudity", "pubic_hair"),
        ("sexual_activity", "same_sex_kissing"),
    ],
)
def test_finding_normalizes_valid_category_and_subcategory(category, subcategory):
    finding = Finding(
        category=category,
        subcategory=subcategory,
        time_range=TimeRange(Decimal(1), Decimal(2)),
        confidence=Decimal("0.8"),
        description="Validated taxonomy finding",
    )

    assert finding.category.value == category
    assert finding.subcategory.value == subcategory


@pytest.mark.parametrize("category", ["", "nudity-ish", "unknown", "Nudity"])
def test_finding_rejects_unknown_category(category):
    with pytest.raises(ValueError, match="category"):
        Finding(
            category=category,
            time_range=TimeRange(Decimal(1), Decimal(2)),
            confidence=Decimal("0.5"),
            description="Unknown category",
        )


@pytest.mark.parametrize("subcategory", ["", "implied_nudity", "lingerie", "unknown"])
def test_finding_rejects_unknown_subcategory(subcategory):
    with pytest.raises(ValueError, match="subcategory"):
        Finding(
            category="nudity",
            subcategory=subcategory,
            time_range=TimeRange(Decimal(1), Decimal(2)),
            confidence=Decimal("0.5"),
            description="Unknown subcategory",
        )


@pytest.mark.parametrize(
    ("category", "subcategory"),
    [
        ("nudity", "same_sex_kissing"),
        ("sexual_activity", "female_breast"),
        ("violence", "buttocks"),
        ("gore", "male_genitalia"),
    ],
)
def test_finding_rejects_subcategory_from_another_category(category, subcategory):
    with pytest.raises(ValueError, match="not valid"):
        Finding(
            category=category,
            subcategory=subcategory,
            time_range=TimeRange(Decimal(1), Decimal(2)),
            confidence=Decimal("0.5"),
            description="Mismatched taxonomy labels",
        )


@pytest.mark.parametrize("category", ["violence", "gore", "sexual_activity"])
def test_finding_allows_category_without_subcategory(category):
    finding = Finding(
        category=category,
        time_range=TimeRange(Decimal(1), Decimal(2)),
        confidence=Decimal("0.5"),
        description="Category-level finding",
    )

    assert finding.subcategory is None
