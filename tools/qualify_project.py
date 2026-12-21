"""Run isolated project qualification tests and write a shareable JSON report."""

import argparse
import ctypes
import importlib.metadata
import json
import os
import platform
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import uuid
from datetime import UTC, datetime
from pathlib import Path
from xml.etree import ElementTree

ROOT = Path(__file__).resolve().parents[1]
SUITES = (
    "tests/test_project_cli.py",
    "tests/test_project_creation.py",
    "tests/test_project_database.py",
    "tests/test_project_fingerprint.py",
    "tests/test_project_operations.py",
    "tests/test_project_semantics.py",
    "tests/test_project_source.py",
    "tests/test_project_verification.py",
    "tests/test_project_qualification.py",
    "tests/analysis/test_project_workflow_compatibility.py",
    "tests/video/test_probe.py",
)


def checkout_commit():
    if shutil.which("git"):
        result = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        if result.returncode == 0:
            return result.stdout.strip()
    return None


def read_cases(xml):
    cases = []
    for case in ElementTree.parse(xml).iter("testcase"):
        status = next(
            (tag for tag in ("error", "failure", "skipped") if case.find(tag) is not None),
            "passed",
        )
        cases.append({"suite": case.get("classname"), "case": case.get("name"), "status": status})
    return cases


def qualify(args, report):
    is_windows = sys.platform == "win32"
    if not args.smoke and (
        not is_windows
        or sys.getwindowsversion().build < 22000
        or sys.getwindowsversion().product_type != 1
    ):
        return "windows_11_required"
    if is_windows:
        report["elevated"] = bool(ctypes.windll.shell32.IsUserAnAdmin())
        if report["elevated"] and not args.smoke:
            return "standard_user_required"
    if sys.version_info < (3, 12):  # noqa: UP036 -- report unsupported interpreters
        return "python_3_12_or_later_required"
    for package in ("aeyes-smart-filters", "pytest", "av", "numpy", "Pillow"):
        try:
            report["packages"][package] = importlib.metadata.version(package)
        except importlib.metadata.PackageNotFoundError:
            return f"missing_package_{package}"
    for executable in ("ffmpeg", "ffprobe"):
        if not shutil.which(executable):
            return f"missing_{executable}"
        proc = subprocess.run([executable, "-version"], capture_output=True, timeout=10, check=True)
        # Build configuration may contain private installation paths.
        report[executable] = proc.stdout.decode("utf-8", errors="replace").splitlines()[0]
    with tempfile.TemporaryDirectory(
        prefix="aeyes-qualification-", dir=args.scratch_parent
    ) as temp:
        scratch = Path(temp).resolve()
        if is_windows:
            from aeyes.project.windows_staging import require_local_ntfs

            require_local_ntfs(scratch)
            report["local_ntfs"] = True
        env = os.environ.copy()
        for key in ("PYTEST_ADDOPTS", "PYTEST_PLUGINS", "PYTHONPATH"):
            env.pop(key, None)
        env["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] = "1"
        junit = scratch / "cases.xml"
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "pytest",
                "-q",
                "-p",
                "no:cacheprovider",
                "--basetemp",
                str(scratch / "tests"),
                "--junitxml",
                str(junit),
                *SUITES,
            ],
            cwd=ROOT,
            env=env,
            timeout=1200,
            check=False,
        )
        report["pytest_exit"] = result.returncode
        cases = read_cases(junit) if junit.exists() else []
        report["counts"] = {
            status: sum(case["status"] == status for case in cases)
            for status in ("passed", "failure", "error", "skipped")
        }
        report["cases"] = cases
        if result.returncode or not cases:
            return "tests_failed"
        if args.smoke:
            return "smoke_passed"
        if report["counts"]["skipped"]:
            return "qualification_incomplete_skipped_tests"
        return "windows_suite_passed"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--smoke", action="store_true", help="Run without claiming Windows qualification"
    )
    parser.add_argument(
        "--scratch-parent", type=Path, help="Existing local directory for disposable tests"
    )
    parser.add_argument(
        "--report-dir", type=Path, default=Path.cwd(), help="Existing output directory"
    )
    args = parser.parse_args()
    report = {
        "format": 1,
        "mode": "smoke" if args.smoke else "windows",
        "utc": datetime.now(UTC).isoformat(),
        "platform": platform.system(),
        "platform_version": platform.version(),
        "machine": platform.machine(),
        "python": platform.python_version(),
        "sqlite": sqlite3.sqlite_version,
        "packages": {},
    }
    try:
        report["commit"] = checkout_commit()
        report["status"] = qualify(args, report)
    except (OSError, ValueError, ElementTree.ParseError, subprocess.SubprocessError) as exc:
        report["status"] = "qualification_error"
        report["exception_type"] = type(exc).__name__
        print(f"{type(exc).__name__}: {exc}", file=sys.stderr)
    path = args.report_dir / f"aeyes-qualification-{uuid.uuid4().hex[:12]}.json"
    with path.open("x", encoding="utf-8") as output:
        json.dump(report, output, indent=2)
        output.write("\n")
    print(f"{report['status']} | {path}")
    return 0 if report["status"] in {"windows_suite_passed", "smoke_passed"} else 1


if __name__ == "__main__":
    sys.exit(main())
