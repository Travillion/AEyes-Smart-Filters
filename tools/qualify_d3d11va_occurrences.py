#!/usr/bin/env python
"""Check unselected D3D11VA PTS occurrences against compressed packet metadata."""

import argparse
import json
import subprocess
import sys
from pathlib import Path

from aeyes.video.d3d11va_occurrences import diagnose_d3d11va_occurrences


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--report", required=True, type=Path)
    parser.add_argument(
        "--short-software-reference", action="store_true",
        help="Compare presentation ordinals for generated fixtures up to 1000 packets",
    )
    parser.add_argument("--timeout", type=int, default=900, help="Per-process timeout in seconds")
    args = parser.parse_args()
    if args.timeout <= 0:
        parser.error("--timeout must be positive")
    try:
        report = diagnose_d3d11va_occurrences(
            args.source, timeout=args.timeout, short_software_reference=args.short_software_reference,
        )
    except (ValueError, OSError, KeyError, subprocess.SubprocessError) as exc:
        print(f"Occurrence qualification could not complete: {exc}", file=sys.stderr)
        return 2
    with args.report.open("x", encoding="utf-8", newline="\n") as output:
        json.dump(report, output, indent=2)
        output.write("\n")
    print(report["status"])
    return 0 if report["status"] == "compatible" else 1


if __name__ == "__main__":
    raise SystemExit(main())
