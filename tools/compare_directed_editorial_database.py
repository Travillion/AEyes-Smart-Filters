"""Compare a DSA editorial revision or reopen its saved database snapshot."""

from __future__ import annotations

import argparse
import json
import sqlite3
from contextlib import closing
from pathlib import Path

from aeyes.project.dsa_editorial import (
    compare_dsa_editorial,
    find_dsa_editorial,
    reopen_dsa_editorial,
)
from aeyes.project.dsa_parity import _object


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project-database", required=True, type=Path)
    parser.add_argument("--reopen", metavar="DATABASE_REVISION_ID")
    parser.add_argument("--review-scope", help="Resolve a saved revision by archive-local scope.")
    parser.add_argument("--revision-number", type=int)
    parser.add_argument("--archive", type=Path)
    parser.add_argument("--run", type=Path)
    parser.add_argument("--legacy-revision", type=Path)
    args = parser.parse_args(argv)
    if bool(args.review_scope) != (args.revision_number is not None):
        parser.error("--review-scope and --revision-number must be supplied together")
    if args.reopen and args.review_scope:
        parser.error("choose one saved revision selector")
    if not (args.reopen or args.review_scope or (args.archive and args.run and args.legacy_revision)):
        parser.error("supply --archive, --run and --legacy-revision for current parity")

    try:
        uri = args.project_database.resolve(strict=True).as_uri() + "?mode=ro"
        legacy = _object(args.legacy_revision.read_bytes()) if args.legacy_revision else None
        with closing(sqlite3.connect(uri, uri=True)) as db:
            revision_id = args.reopen
            if args.review_scope:
                revision_id = find_dsa_editorial(db, args.review_scope, args.revision_number)
            if revision_id:
                result = reopen_dsa_editorial(db, revision_id)
                if legacy is not None and result["legacy_block"] != legacy:
                    raise ValueError("Saved database revision differs from the legacy revision")
            else:
                result = compare_dsa_editorial(db, args.archive, args.run, legacy)
        report = {"status": "matched" if legacy is not None else "reopened", "editorial": result}
        report["database_revision_id"] = revision_id
    except (OSError, sqlite3.Error, ValueError, KeyError, TypeError) as exc:
        report = {"status": "divergent", "diagnostic": f"{type(exc).__name__}: {exc}"}
    print(json.dumps(report, indent=2, ensure_ascii=True))
    return 1 if report["status"] == "divergent" else 0


if __name__ == "__main__":
    raise SystemExit(main())
