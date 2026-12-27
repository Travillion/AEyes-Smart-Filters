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


def test_never_reuse_pytest_workspace(tmp_path):
    occupied = tmp_path / "tests"
    occupied.mkdir()
    marker = occupied / "retain.txt"
    marker.write_text("retain")
    with pytest.raises(FileExistsError):
        runner.run_tests({}, tmp_path)
    assert marker.read_text() == "retain"


def test_preflight_skips_suite_and_movie(tmp_path, monkeypatch):
    monkeypatch.setattr(runner, "prerequisites", lambda *_: True)
    monkeypatch.setattr(runner, "run_tests", lambda *_: pytest.fail("suite ran"))
    monkeypatch.setattr(runner, "movie_check", lambda *_: pytest.fail("movie read"))
    monkeypatch.setattr(
        sys,
        "argv",
        [str(SCRIPT), "--preflight", "--movie", "unused", "--scratch-parent", str(tmp_path)],
    )
    assert runner.main() == 0
    report = json.loads(next(tmp_path.glob("*/*.json")).read_text())
    assert report["mode"] == "preflight" and not report["cases"]


def test_partial_smoke_cannot_pass():
    report = {
        "mode": "full",
        "smoke": True,
        "cases": [{"status": "passed"}],
        "checks": [],
        "pytest_exit": 0,
        "missing_suites": ["test_project_creation"],
    }
    assert runner.verdict(report) == ("inconclusive", 2)
    report["missing_suites"] = []
    report["cases"].append({"status": "skipped"})
    assert runner.verdict(report) == ("inconclusive", 2)
    report["cases"][-1]["required"] = False
    assert runner.verdict(report) == ("passed", 0)
