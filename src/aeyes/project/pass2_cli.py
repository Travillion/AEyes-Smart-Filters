"""Compare, seal and recover explicitly opted-in Pass 2 runs."""

import argparse
import json
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

from .database import connect_database
from .pass2_editorial import export_pass2_editorial_result
from .pass2_outputs import reconstruct_pass2_edl, reconstruct_pass2_preview
from .pass2_workflow import compare_pass2_workflow, open_pass2_readonly, persist_pass2_workflow


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project-database", required=True, type=Path)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("compare").add_argument("run_directory", type=Path)
    persist = commands.add_parser("persist")
    persist.add_argument("run_directory", type=Path)
    persist.add_argument("--comparison-id", required=True)
    commands.add_parser("export").add_argument("result_id")
    commands.add_parser("edl").add_argument("result_id")
    preview = commands.add_parser("preview")
    preview.add_argument("result_id")
    preview.add_argument("--source", type=Path, required=True)
    preview.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        path = args.project_database.resolve(strict=True)
        if args.command == "persist":
            with closing(connect_database(path)) as db:
                print(persist_pass2_workflow(db, args.run_directory, args.comparison_id))
            return 0
        with closing(open_pass2_readonly(path)) as db:
            if args.command == "compare":
                identity, result = compare_pass2_workflow(db, args.run_directory)
                print(json.dumps({
                    "comparison_id": identity,
                    "status": "compatible",
                    "parity": result["parity"],
                    "pins": result["workflow"]["manifest"]["database_editorial"]["pins"],
                }, indent=2))
            elif args.command == "export":
                sys.stdout.buffer.write(export_pass2_editorial_result(db, args.result_id))
            elif args.command == "edl":
                sys.stdout.write(reconstruct_pass2_edl(db, args.result_id))
            else:
                print(reconstruct_pass2_preview(db, args.result_id, args.source, args.output).path)
    except (OSError, ValueError, sqlite3.Error, KeyError, TypeError, IndexError, OverflowError) as exc:
        print(f"Pass 2: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
