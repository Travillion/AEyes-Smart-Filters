"""Run isolated project qualification tests and write a shareable JSON report."""

import argparse
import ctypes
import importlib.metadata
import json
import os
import platform
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from contextlib import closing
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


def checkout_info():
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
            dirty = subprocess.run(
                ["git", "--no-optional-locks", "status", "--porcelain", "--untracked-files=no"],
                cwd=ROOT,
                capture_output=True,
                timeout=10,
                check=True,
            )
            return {"commit": result.stdout.strip(), "tracked_changes": bool(dirty.stdout)}, True
    return {}, False


def diagnostic(exc):
    return {
        key: value
        for key, value in {
            "exception": type(exc).__name__,
            "errno": getattr(exc, "errno", None),
            "winerror": getattr(exc, "winerror", None),
            "exit": getattr(exc, "returncode", None),
        }.items()
        if value is not None
    }


def check(report, name, probe, *, required=True):
    row = {"case": name, "required": required}
    start = time.monotonic()
    try:
        detail, supported = probe()
        row.update(detail=detail, status="passed" if supported else "unsupported")
    except Exception as exc:  # noqa: BLE001 - preserve diagnostics at runner boundary
        row.update(
            status="inconclusive"
            if isinstance(exc, subprocess.TimeoutExpired) or not required
            else "failed",
            detail=diagnostic(exc),
        )
        print(name, type(exc).__name__, exc, file=sys.stderr)
    row["seconds"] = round(time.monotonic() - start, 4)
    report["checks"].append(row)
    print(name, row["status"], flush=True)
    return row["status"] == "passed"


def windows_volume(root):
    from ctypes import wintypes as wt

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    mount = ctypes.create_unicode_buffer(32768)
    filesystem = ctypes.create_unicode_buffer(64)
    flags = wt.DWORD()
    if not kernel.GetVolumePathNameW(str(root), mount, len(mount)):
        raise ctypes.WinError(ctypes.get_last_error())
    if not kernel.GetVolumeInformationW(
        mount, None, 0, None, None, ctypes.byref(flags), filesystem, len(filesystem)
    ):
        raise ctypes.WinError(ctypes.get_last_error())
    details = {
        "filesystem": filesystem.value,
        "fixed": kernel.GetDriveTypeW(mount) == 3,
        "drive_root": mount.value.casefold() == root.anchor.casefold(),
        "persistent_acl": bool(flags.value & 8),
        "reparse": bool(flags.value & 128),
        "streams": bool(flags.value & 0x40000),
        "hard_links": bool(flags.value & 0x400000),
        "flags": hex(flags.value),
    }
    return details, filesystem.value == "NTFS" and all(details.values())


def path_info(root):
    folder = root / "Média space"
    folder.mkdir()
    sample = folder / "Case.txt"
    sample.write_bytes(b"abc")
    alias = folder / "case.txt"
    normalized = (folder / ".." / folder.name / sample.name).samefile(sample)
    return {
        "case_sensitive": not alias.exists(),
        "normalized": normalized,
        "file_id": bool(sample.stat().st_ino),
        "directory_id": bool(folder.stat().st_ino),
        "root_length": len(str(root)),
    }, normalized and sample.read_bytes() == b"abc"


def long_path(root):
    folder = root
    while len(str(folder)) < 265:
        folder /= "segment-" + "x" * 30
        folder.mkdir()
    probe = folder / "test.txt"
    with probe.open("xb") as stream:
        stream.write(b"long")
    return {"characters": len(str(probe))}, probe.read_bytes() == b"long"


def sqlite_probe():
    from aeyes.project.database import initialize_database

    with closing(sqlite3.connect(":memory:")) as db:
        initialize_database(db)
        capabilities = {
            "foreign_keys": db.execute("pragma foreign_keys").fetchone()[0],
            "recursive_triggers": db.execute("pragma recursive_triggers").fetchone()[0],
            "json": db.execute("select json_valid('{}')").fetchone()[0],
            "integrity": db.execute("pragma integrity_check").fetchone()[0] == "ok",
            "triggers": db.execute(
                "select count(*) from sqlite_master where type='trigger'"
            ).fetchone()[0],
        }
        return capabilities, all(capabilities.values())


def command(*args):
    return subprocess.run(
        args, capture_output=True, check=True, timeout=30, stdin=subprocess.DEVNULL
    ).stdout.decode(errors="replace")


def probe_media(movie, optional=False):
    streams = json.loads(
        command(
            "ffprobe",
            "-v",
            "error",
            "-protocol_whitelist",
            "file",
            "-probesize",
            "5000000",
            "-analyzeduration",
            "5000000",
            "-select_streams",
            "v",
            "-show_entries",
            "stream=index,codec_name,width,height,time_base",
            "-of",
            "json",
            str(movie),
        )
    )["streams"]
    return streams, bool(streams) and (optional or streams[0]["codec_name"] == "ffv1")


def movie_check(movie):
    from aeyes.project.fingerprint import fingerprint_file

    movie = movie.resolve(strict=True)
    if not movie.is_file():
        return {}, False
    before = fingerprint_file(movie)
    streams, ok = probe_media(movie, optional=True)
    stable = before == fingerprint_file(movie)
    return {"video": streams, "stable_sample": stable}, ok and stable


def generate(movie):
    command(
        "ffmpeg",
        "-nostdin",
        "-v",
        "error",
        "-n",
        "-f",
        "lavfi",
        "-i",
        "testsrc2=size=64x48:rate=24",
        "-frames:v",
        "2",
        "-c:v",
        "ffv1",
        str(movie),
    )
    return {"lavfi_testsrc2_ffv1_matroska": movie.stat().st_size}, movie.stat().st_size > 0


def prerequisites(args, report, root):
    def test(name, probe, **kwargs):
        return check(report, name, probe, **kwargs)

    if sys.platform == "win32":
        win = sys.getwindowsversion()
        elevated = bool(ctypes.windll.shell32.IsUserAnAdmin())
        test(
            "Windows 11 standard user",
            lambda: (
                {"build": win.build, "product": win.product_type, "elevated": elevated},
                win.build >= 22000 and win.product_type == 1 and not elevated,
            ),
            required=not args.smoke,
        )
        test("local NTFS", lambda: windows_volume(root))
    elif not args.smoke:
        test("Windows 11", lambda: (platform.system(), False))
    test("Python 3.12+", lambda: (platform.python_version(), sys.version_info[:2] >= (3, 12)))
    test(
        "virtual environment",
        lambda: (
            {
                "active": sys.prefix != sys.base_prefix,
                "VIRTUAL_ENV_matches": Path(os.environ.get("VIRTUAL_ENV", "")).resolve()
                == Path(sys.prefix).resolve(),
            },
            sys.prefix != sys.base_prefix,
        ),
        required=not args.smoke,
    )
    test("checkout", checkout_info)
    for package, module in (
        ("aeyes-smart-filters", "aeyes"),
        ("pytest", "pytest"),
        ("av", "av"),
        ("numpy", "numpy"),
        ("Pillow", "PIL"),
    ):

        def installed(package=package, module=module):
            version = importlib.metadata.version(package)
            loaded = importlib.import_module(module)
            valid = (
                module != "aeyes" or Path(loaded.__file__).resolve().parent == ROOT / "src/aeyes"
            )
            minimum = {"pytest": 8, "av": 18, "numpy": 2, "Pillow": 10}
            major = int(version.split(".")[0])
            return version, valid and major >= minimum.get(package, 0) and (
                package != "av" or major < 20
            )

        test(package, installed)
    with closing(sqlite3.connect(":memory:")) as db:
        report["sqlite_compile_options"] = [r[0] for r in db.execute("pragma compile_options")]
    test("SQLite schema", sqlite_probe)
    free = shutil.disk_usage(root).free
    test("free bytes", lambda: (free, free >= 512 * 1024**2))
    test("paths", lambda: path_info(root))
    test("long path", lambda: long_path(root), required=False)
    for exe in ("ffmpeg", "ffprobe"):
        test(exe, lambda exe=exe: (command(exe, "-version").splitlines()[0], True))
    if any(c["required"] and c["status"] != "passed" for c in report["checks"]):
        return False
    clip = root / "probe.mkv"
    return test("encode", lambda: generate(clip)) and test("probe", lambda: probe_media(clip))


def read_cases(xml):
    cases = []
    for case in ElementTree.parse(xml).iter("testcase"):
        row = {
            "suite": case.get("classname"),
            "case": case.get("name"),
            "seconds": float(case.get("time", "0")),
            "status": "passed",
        }
        for tag in ("error", "failure", "skipped"):
            element = case.find(tag)
            if element is None:
                continue
            message = element.get("message", "")
            if tag == "skipped":
                privilege = "symlink privilege" in message
                row.update(status="unsupported" if privilege else "skipped", reason=message[:250])
            else:
                row.update(
                    status="failed",
                    stage=tag,
                    locations=re.findall(r"(?:test_\w+|\w+)\.py:\d+", element.text or "")[-4:],
                    diagnostic=re.findall(
                        r"\b(?:WinError \d+|\w+Error|Errno \d+|assert)\b", message
                    )[:8],
                )
            break
        cases.append(row)
    return cases


def run_tests(report, root):
    env = os.environ.copy()
    for key in ("PYTEST_ADDOPTS", "PYTEST_PLUGINS", "PYTHONPATH", "PYTEST_DEBUG_TEMPROOT"):
        env.pop(key, None)
    env.update(
        PYTEST_DISABLE_PLUGIN_AUTOLOAD="1",
        TMP=str(root),
        TEMP=str(root),
        TMPDIR=str(root),
        PYTHONIOENCODING="utf-8",
        PYTHONDONTWRITEBYTECODE="1",
    )
    # pytest removes any existing basetemp. Never hand it a reused directory.
    if os.path.lexists(root / "tests"):
        raise FileExistsError("occupied test workspace")
    junit = root / "cases.xml"
    cmd = [
        sys.executable,
        "-u",
        "-m",
        "pytest",
        "-v",
        "-p",
        "no:cacheprovider",
        "--basetemp",
        str(root / "tests"),
        "--junitxml",
        str(junit),
        *SUITES,
    ]
    with (
        (root / "pytest.log").open("xb") as log,
        subprocess.Popen(
            cmd, cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT
        ) as child,
    ):

        def relay():
            for line in child.stdout:
                log.write(line)
                log.flush()
                print(line.decode(errors="replace").rstrip(), flush=True)

        thread = threading.Thread(target=relay, daemon=True)
        thread.start()
        try:
            report["pytest_exit"] = child.wait(timeout=1200)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait()
            report["pytest_exit"] = None
        thread.join(timeout=10)
    report["cases"] = read_cases(junit) if junit.exists() else []
    observed = {case["suite"].split(".")[-1] for case in report["cases"] if case["suite"]}
    report["missing_suites"] = sorted(
        Path(path).stem for path in SUITES if Path(path).stem not in observed
    )
    for case in report["cases"]:
        if case["status"] == "skipped":
            case["required"] = not (
                report["smoke"]
                and sys.platform != "win32"
                and case["reason"]
                in {
                    "NTFS disposition and stream checks",
                    "actual NTFS handle deletion",
                    "Win32 path normalization",
                    "Win32 DACL and junction checks",
                    "Windows handle sharing",
                }
            )


def verdict(report):
    cases = report["cases"]
    rows = report["checks"] + cases
    report["counts"] = {
        s: sum(r["status"] == s for r in rows)
        for s in ("passed", "failed", "skipped", "unsupported", "inconclusive")
    }
    required = {r["status"] for r in rows if r.get("required", True)}
    if "failed" in required or report.get("pytest_exit") == 1:
        return "failed", 1
    if "exception" in report or "inconclusive" in required:
        return "inconclusive", 2
    if "unsupported" in required:
        return "unsupported", 2
    if report["mode"] == "full" and (
        report.get("pytest_exit") != 0
        or not cases
        or "skipped" in required
        or report.get("missing_suites")
    ):
        return "inconclusive", 2
    return "passed", 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--smoke", action="store_true")
    parser.add_argument("--preflight", action="store_true")
    parser.add_argument("--movie", type=Path)
    parser.add_argument("--scratch-parent", type=Path, default=Path(tempfile.gettempdir()))
    parser.add_argument("--report-dir", type=Path)
    args = parser.parse_args()
    start = time.monotonic()
    root = Path(tempfile.mkdtemp(prefix="AEyes-", dir=args.scratch_parent)).resolve()
    print("Evidence", root, flush=True)
    report = {
        "format": 2,
        "run": root.name,
        "mode": "preflight" if args.preflight else "full",
        "smoke": args.smoke,
        "utc": datetime.now(UTC).isoformat(),
        "platform": platform.system(),
        "platform_version": platform.version(),
        "machine": platform.machine(),
        "sqlite": sqlite3.sqlite_version,
        "checks": [],
        "cases": [],
    }
    os.environ.pop("FFREPORT", None)
    try:
        if prerequisites(args, report, root) and not args.preflight:
            if args.movie:
                check(report, "optional movie", lambda: movie_check(args.movie))
            run_tests(report, root)
    except Exception as exc:  # noqa: BLE001 - preserve diagnostics at runner boundary
        report["exception"] = diagnostic(exc)
        traceback.print_exc()
    report["seconds"] = round(time.monotonic() - start, 3)
    report["status"], code = verdict(report)
    base = (args.report_dir or root) / root.name
    summary = [
        f"{root.name} {report['mode']} smoke={args.smoke} {report['status']} ({report['seconds']}s)",
        str(report["counts"]),
    ]
    for key in ("exception", "pytest_exit", "missing_suites"):
        if key in report:
            summary.append(f"{key} {report[key]}")
    for row in report["checks"] + report["cases"]:
        if "required" in row or row["status"] != "passed":
            detail = row.get("detail", row.get("reason", row.get("diagnostic", "")))
            scope = "required" if row.get("required", True) else "info"
            summary.append(f"{scope} {row['status']} {row['case']} {row['seconds']}s {detail}")
    for ext, body in ((".json", json.dumps(report, indent=2)), (".txt", "\n".join(summary))):
        path = base.with_suffix(ext)
        with path.open("x", encoding="utf-8") as output:
            output.write(body + "\n")
        print(path)
    print(summary[0])
    return code


if __name__ == "__main__":
    sys.exit(main())
