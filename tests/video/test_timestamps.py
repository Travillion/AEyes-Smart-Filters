from decimal import Decimal

import pytest

from aeyes.video.timestamps import (
    TimeRange,
    add_context,
    centered_window,
    format_timestamp,
    parse_timestamp,
)


def test_parse_seconds():
    assert parse_timestamp(125.5) == Decimal("125.5")


def test_parse_hms_timestamp():
    assert parse_timestamp("01:02:03.500") == Decimal("3723.500")


def test_parse_mmss_timestamp():
    assert parse_timestamp("02:30.250") == Decimal("150.250")


def test_format_timestamp():
    assert format_timestamp(3723.5) == "01:02:03.500"


def test_centered_window():
    result = centered_window("00:10:00", 3600)

    assert result.start == Decimal(595)
    assert result.end == Decimal(605)
    assert result.duration == Decimal(10)


def test_centered_window_clamps_at_movie_start():
    result = centered_window(2, 100)

    assert result.start == Decimal(0)
    assert result.end == Decimal(7)


def test_centered_window_clamps_at_movie_end():
    result = centered_window(98, 100)

    assert result.start == Decimal(93)
    assert result.end == Decimal(100)


def test_add_context():
    result = add_context(100, 110, 1000, margin_seconds=3)

    assert result == TimeRange(Decimal(97), Decimal(113))


def test_add_context_clamps_to_movie_boundaries():
    result = add_context(1, 5, 100, margin_seconds=3)

    assert result == TimeRange(Decimal(0), Decimal(8))


@pytest.mark.parametrize(
    "value",
    ["not-a-time", "-5", "01:75:00", "00:00:60", float("nan"), float("inf")],
)
def test_invalid_timestamps_are_rejected(value):
    with pytest.raises(ValueError):
        parse_timestamp(value)


def test_invalid_ranges_are_rejected():
    with pytest.raises(ValueError):
        TimeRange(Decimal(10), Decimal(10))
