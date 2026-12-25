"""Independent expected values for the Kodi movie timeline contract."""

import json
from fractions import Fraction as F

import pytest

from aeyes.project import pass2_outputs
from aeyes.project.movie_edl import normalize, parse, render


@pytest.mark.parametrize(
    "line",
    [
        "1 2 2",
        "1 2",
        "1 2 3",
        "1 2 -1",
        "1 2 0 extra",
        "2 2 0",
        "3 2 1",
        "1 4.0001 1",
        "00:00:01.0001 2 0",
        "01:02 2 0",
        "00:60:00 2 0",
        "#20 #25 0",
        "-1 2 1",
        "NaN 2 0",
        "1e0 2 0",
        "1.2.3 2 1",
    ],
)
def test_invalid_line(line):
    with pytest.raises(ValueError, match="Line 2"):
        parse(("0 1 0\n" + line).encode(), F(4))


def test_precise_import():
    assert parse(b"\xef\xbb\xbf## Language\r\n00:00:00.5 1.000001 1\r\n", F(2)) == [
        ["1/2", "1000001/1000000", 1, 2]
    ]


def test_sweep():
    rows = [
        (1, 6, 1, "a"),
        (2, 5, 1, "b"),
        (3, 4, 0, "c"),
        (4, 5, 0, "d"),
        (3, 4, 0, "c"),
        (5, 7, 1, "e"),
        (F("7.0002"), 8, 1, "f"),
        (F("8.0005"), 9, 1, "g"),
        (3, 5, 1, "hidden"),
    ]
    preview = normalize(rows)
    assert preview == normalize(reversed(rows))
    assert preview["entries"] == [
        [1000, 3000, 1, ["a", "b"]],
        [3000, 5000, 0, ["c", "d"]],
        [5000, 8000, 1, ["a", "e", "f"]],
        [8001, 9000, 1, ["g"]],
    ]
    assert len(preview["warnings"]) == 2
    with pytest.raises(ValueError, match="millisecond"):
        normalize([(0, F("0.0004"), 0, "tiny")])


def test_nonzero_origin(monkeypatch):
    result = {
        "schema_version": 2,
        "time_base": [1, 6000],
        "workflow": {"manifest": {"database_editorial": {"pins": {"movie_timeline_origin": "2"}}}},
        "intervals": [{"start_pts": 12003, "end_pts": 14000}],
    }
    monkeypatch.setattr(
        pass2_outputs, "export_pass2_editorial_result", lambda *_: json.dumps(result)
    )
    _, _, cuts = pass2_outputs._load_intervals(None, "fixture")
    assert cuts == [(F(1, 2000), F(1, 3))]
    assert render(normalize([(*cuts[0], 0, "scene")])) == b"00:00:00.001 00:00:00.333 0\n"
