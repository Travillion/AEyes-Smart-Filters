from decimal import Decimal

import pytest

from aeyes.analysis.scdet_calibration import compare_timestamps_one_to_one


def test_comparison_matches_one_to_one_within_tolerance() -> None:
    result = compare_timestamps_one_to_one(
        [Decimal("10.000"), Decimal("10.200")],
        [Decimal("10.100"), Decimal("10.300")],
        tolerance=Decimal("0.150"),
    )

    assert len(result.matches) == 2
    assert result.missed_reference_timestamps == ()
    assert result.unmatched_detection_timestamps == ()


def test_comparison_does_not_reuse_one_detection_for_two_references() -> None:
    result = compare_timestamps_one_to_one(
        [Decimal("10.000"), Decimal("10.200")],
        [Decimal("10.100")],
        tolerance=Decimal("0.150"),
    )

    assert len(result.matches) == 1
    assert result.missed_reference_timestamps == (Decimal("10.200"),)
    assert result.unmatched_detection_timestamps == ()


def test_comparison_prefers_more_matches_before_smaller_error() -> None:
    result = compare_timestamps_one_to_one(
        [Decimal("1.000"), Decimal("1.300")],
        [Decimal("1.100"), Decimal("1.200")],
        tolerance=Decimal("0.200"),
    )

    assert len(result.matches) == 2
    assert result.missed_reference_timestamps == ()


def test_comparison_rejects_invalid_tolerance() -> None:
    with pytest.raises(ValueError, match="tolerance"):
        compare_timestamps_one_to_one([], [], tolerance=Decimal("-0.1"))
