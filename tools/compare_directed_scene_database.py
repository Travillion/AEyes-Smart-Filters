"""Report parity for one explicitly selected DSA archive and run."""

from __future__ import annotations

import argparse
import json
import sqlite3
from contextlib import closing
from hashlib import sha256
from pathlib import Path

from aeyes.project.database import read_snapshot
from aeyes.project.dsa_parity import _evidence_file, _object, compare_dsa_run


@read_snapshot
def _report(db, archive, run_directory, report):
    legacy = _object(_evidence_file(run_directory, "run-manifest.json"))
    report["legacy_status"] = legacy["status"]
    report["legacy_run_id"] = legacy["run_id"]
    digest = sha256(_evidence_file(archive, "archive-manifest.json")).hexdigest()
    rows = db.execute(
        """
        SELECT model_run_id,status,configuration_json FROM model_run
        WHERE workflow_type='dsa' AND json_extract(configuration_json,'$.writer_version')=1
          AND json_extract(configuration_json,'$.legacy_run_id')=?
          AND json_extract(configuration_json,'$.archive_sha256')=?
        """, (legacy["run_id"], digest),
    ).fetchall()
    if len(rows) != 1:
        raise ValueError("No unique database projection for this archive and legacy run")
    [(run_id, status, config)] = rows
    config = json.loads(config)
    report.update({
        "model_run_id": run_id,
        "database_status": status,
        "sqlite_integrity": [row[0] for row in db.execute("PRAGMA integrity_check")],
        "foreign_key_violations": len(db.execute("PRAGMA foreign_key_check").fetchall()),
        "invocations": dict(db.execute(
            "SELECT status,count(*) FROM model_invocation WHERE model_run_id=? GROUP BY status",
            (run_id,),
        )),
        "coverage": dict(db.execute(
            "SELECT status,count(*) FROM run_frame_coverage WHERE model_run_id=? GROUP BY status",
            (run_id,),
        )),
        "uncommitted_attempts": [row[0] for row in db.execute(
            """
            SELECT name FROM dsa_original_evidence
            WHERE owner_id=? AND kind='uncommitted' ORDER BY name
            """, (run_id,),
        )],
    })
    if report["sqlite_integrity"] != ["ok"] or report["foreign_key_violations"]:
        raise ValueError("SQLite integrity or foreign key check failed")
    if status != "completed" or legacy["status"] != "completed":
        report["status"] = "incomplete"
        report["diagnostic"] = "The comparison requires completed legacy and database runs"
        return
    parity = compare_dsa_run(
        db, archive, run_directory, model_run_id=run_id,
        stream_id=config["stream_id"], decode_id=config["decode_id"],
    )
    report.update({
        "status": "matched",
        "source_revision_id": parity.source_revision_id,
        "target_revision_id": parity.target_revision_id,
        "review_scope_id": parity.review_scope_id,
        "frames": [
            {
                "legacy_key": frame.legacy_key, "frame_id": frame.frame_id,
                "model": frame.model_classification, "effective": frame.effective_classification,
                "review_event_id": frame.review_event_id, "review_decision": frame.review_decision,
            }
            for frame in parity.frames
        ],
    })


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project-database", required=True, type=Path)
    parser.add_argument("--archive", required=True, type=Path)
    parser.add_argument("--run", required=True, type=Path)
    args = parser.parse_args(argv)
    report = {}
    try:
        # An absent database is an incomplete projection and must never be created here.
        uri = args.project_database.resolve(strict=True).as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True)) as db:
            _report(db, args.archive.resolve(strict=True), args.run.resolve(strict=True), report)
    except (OSError, sqlite3.Error, ValueError, TypeError, KeyError) as exc:
        report["status"] = "incomplete" if "database_status" not in report else "divergent"
        report["diagnostic"] = f"{type(exc).__name__}: {exc}"
    print(json.dumps(report, indent=2, ensure_ascii=True))
    return 0 if report["status"] == "matched" else 1


if __name__ == "__main__":
    raise SystemExit(main())
