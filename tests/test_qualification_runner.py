"""Contract tests for the standalone runner."""

import importlib.util
import json
import shutil
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "tools/qualify_project.py"
spec = importlib.util.spec_from_file_location("qualification", SCRIPT)
runner = importlib.util.module_from_spec(spec)
spec.loader.exec_module(runner)


@pytest.mark.parametrize(
    ("status", "exit_code", "expected"),
    [
        ("passed", 0, ("passed", 0)),
        ("failed", 1, ("failed", 1)),
        ("skipped", 0, ("inconclusive", 2)),
        ("unsupported", 0, ("unsupported", 2)),
        ("passed", None, ("inconclusive", 2)),
        ("passed", 5, ("inconclusive", 2)),
    ],
)
def test_full_verdict(status, exit_code, expected):
    report = {
        "mode": "full",
        "smoke": False,
        "cases": [{"status": status}],
        "checks": [],
        "pytest_exit": exit_code,
    }
    assert runner.verdict(report) == expected
    assert report["counts"][status] == 1


def test_junit_diagnostics(tmp_path):
    xml = tmp_path / "results.xml"
    xml.write_text("""<testsuite>
    <testcase name="one" time="2.5"><failure message="PermissionError [WinError 32] private"/></testcase>
    <testcase name="two"><skipped message="Windows runner lacks symlink privilege"/></testcase>
    <testcase name="three"><error/></testcase>
    </testsuite>""")
    one, two, three = runner.read_cases(xml)
    assert one["seconds"] == 2.5 and one["diagnostic"] == ["PermissionError", "WinError 32"]
    assert two["status"] == "unsupported" and three["status"] == "failed"


def test_prerequisite_failure_preserves_reports_and_blocks_suite(tmp_path, monkeypatch):
    def blocked(args, report, root):
        return runner.check(report, "guard", lambda: ({}, False))

    monkeypatch.setattr(runner, "prerequisites", blocked)
    monkeypatch.setattr(runner, "run_tests", lambda *_: pytest.fail("ran without prerequisites"))
    monkeypatch.setattr(sys, "argv", [str(SCRIPT), "--scratch-parent", str(tmp_path)])
    assert runner.main() == runner.main() == 2
    assert len(list(tmp_path.glob("*/*.txt"))) == 2
    assert [json.loads(p.read_text())["status"] for p in tmp_path.glob("*/*.json")] == [
        "unsupported"
    ] * 2


def test_optional_movie_read_only(tmp_path):
    if not (shutil.which("ffmpeg") and shutil.which("ffprobe")):
        pytest.skip("media tools")
    movie = tmp_path / "private name.mkv"
    runner.generate(movie)
    before = movie.stat(), movie.read_bytes()
    detail, ok = runner.movie_check(movie)
    assert ok and "private" not in json.dumps(detail)
    assert movie.stat().st_mtime_ns == before[0].st_mtime_ns and movie.read_bytes() == before[1]
    assert list(tmp_path.iterdir()) == [movie]
