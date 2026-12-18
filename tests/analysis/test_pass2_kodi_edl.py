from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import pytest

from aeyes.analysis.pass2_kodi_edl import (
    format_kodi_timestamp,
    merge_cut_intervals,
    render_kodi_edl,
    write_kodi_edl,
)
from aeyes.analysis.pass2_models import Pass2Error


def test_format_kodi_timestamp_uses_readable_hours_and_milliseconds() -> None:
    assert format_kodi_timestamp(Decimal("4920.04")) == "01:22:00.040"
    assert format_kodi_timestamp(Decimal("3661.9996")) == "01:01:02.000"
    assert format_kodi_timestamp(Decimal(90000)) == "25:00:00.000"


def test_merge_cut_intervals_sorts_and_merges_overlapping_and_adjacent_ranges() -> None:
    assert merge_cut_intervals(
        [
            ("20", "25"),
            ("10", "12"),
            ("12", "14"),
            ("13", "21"),
        ]
    ) == ((Decimal(10), Decimal(25)),)


def test_render_kodi_edl_contains_only_timestamps_and_cut_action() -> None:
    rendered = render_kodi_edl(
        [
            ("4925.379", "4930.884"),
            ("4920.040", "4924.044"),
        ]
    )
    assert rendered == ("01:22:00.040 01:22:04.044 0\n01:22:05.379 01:22:10.884 0\n")
    assert all(line.count(" ") == 2 for line in rendered.splitlines())
    assert "##" not in rendered
    assert "#" not in rendered


def test_render_kodi_edl_merges_ranges_that_touch_at_millisecond_precision() -> None:
    assert (
        render_kodi_edl(
            [
                ("1.0004", "1.0006"),
                ("1.0011", "1.002"),
            ]
        )
        == "00:00:01.000 00:00:01.002 0\n"
    )


def test_render_kodi_edl_rejects_ranges_collapsed_by_millisecond_rounding() -> None:
    with pytest.raises(Pass2Error, match="start before end"):
        render_kodi_edl([("1.0001", "1.0004")])


@pytest.mark.parametrize(
    "intervals",
    [
        [],
        [("-1", "1")],
        [("2", "2")],
        [("3", "2")],
        [("NaN", "2")],
    ],
)
def test_render_kodi_edl_rejects_invalid_intervals(intervals: list[tuple[str, str]]) -> None:
    with pytest.raises(Pass2Error):
        render_kodi_edl(intervals)


def test_write_kodi_edl_uses_movie_basename_and_protects_existing_file(tmp_path: Path) -> None:
    movie = tmp_path / "Alien.mkv"
    movie.touch()
    output = write_kodi_edl(movie, [("4920.040", "4924.044")])
    assert output == tmp_path / "Alien.edl"
    assert output.read_text(encoding="utf-8") == "01:22:00.040 01:22:04.044 0\n"

    # Repeating the same export is idempotent; different content never silently
    # replaces a pre-existing EDL supplied by the user.
    assert write_kodi_edl(movie, [("4920.040", "4924.044")]) == output
    with pytest.raises(Pass2Error, match="already exists"):
        write_kodi_edl(movie, [("4920.040", "4925.044")])


def test_write_kodi_edl_requires_explicit_overwrite(tmp_path: Path) -> None:
    movie = tmp_path / "Alien.mkv"
    movie.touch()
    output = write_kodi_edl(movie, [("1", "2")])
    replaced = write_kodi_edl(movie, [("3", "4")], overwrite=True)
    assert replaced == output
    assert output.read_text(encoding="utf-8") == "00:00:03.000 00:00:04.000 0\n"
