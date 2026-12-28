"""Command-line entry point for AEyes Smart Filters."""
from __future__ import annotations

import argparse
import json
import logging
import sqlite3
import sys
from collections.abc import Sequence
from pathlib import Path
from subprocess import SubprocessError

from aeyes.config import AppConfig
from aeyes.logging_config import configure_logging
from aeyes.project.backup import copy_project_database
from aeyes.project.creation import create_project_database, register_source_media
from aeyes.project.database import connect_database
from aeyes.project.paths import asset_root_for_project
from aeyes.project.report import report_database
from aeyes.project.source import relocate_source_location
from aeyes.project.verification import verify_database

logger = logging.getLogger(__name__)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="aeyes")
    commands = parser.add_subparsers(dest="command")
    project = commands.add_parser("project", help="inspect and manage .aeyes project databases")
    project_commands = project.add_subparsers(dest="project_command", required=True)

    verify = project_commands.add_parser("verify", help="verify a project database without modifying it")
    verify.add_argument("database", type=Path, help="path to the .aeyes SQLite database")
    verify.add_argument("--assets-root", type=Path, help="root directory containing managed project assets")
    verify.add_argument("--deep", action="store_true", help="verify full SHA-256 digests where available")
    verify.add_argument("--json", action="store_true", help="emit machine-readable JSON findings")

    report = project_commands.add_parser("report", help="summarize project contents without modifying them")
    report.add_argument("database", type=Path, help="path to the .aeyes SQLite database")
    report.add_argument("--json", action="store_true", help="emit machine-readable JSON summary")

    dashboard = project_commands.add_parser("open", help="open the local project dashboard")
    listing = project_commands.add_parser("list", help="list project records and navigation IDs as JSON")
    for command in (dashboard, listing):
        command.add_argument("database", type=Path)
        command.add_argument("--assets-root", type=Path)
    dashboard.add_argument("--no-browser", action="store_true")
    index = project_commands.add_parser("index-movie", help="build or reuse a full-movie occurrence index")
    index.add_argument("database", type=Path)
    index.add_argument("--source-revision", help="defaults to the active source revision")
    index.add_argument("--stream-index", type=int, help="defaults to the primary video stream")
    index.add_argument("--decoder", required=True, choices=("software", "d3d11va"))
    handoff = project_commands.add_parser("pass1-handoff", help="plan a single Pass 1 editorial window")
    handoff.add_argument("database", type=Path)
    handoff.add_argument("model_run_id")
    handoff.add_argument("--cut", action="append", default=[], metavar="FRAME_ID")
    handoff.add_argument("--keep", action="append", default=[], metavar="FRAME_ID")
    assets = project_commands.add_parser("init-assets", help="provision a project's default asset root")
    assets.add_argument("database", type=Path)

    restore = project_commands.add_parser("restore", help="verify a backup and restore it to a new project file")
    restore.add_argument("backup", type=Path)
    restore.add_argument("destination", type=Path)
    restore.add_argument("--project-id", help="optionally require the backup to match this project ID")

    create = project_commands.add_parser("create", help="create a project and register its initial source")
    create.add_argument("database", type=Path, help="destination .aeyes database path")
    create.add_argument("--source", required=True, type=Path, help="source movie file")
    create.add_argument("--name", help="project name (defaults to the source filename)")
    create.add_argument("--full-source-hash", action="store_true", help="also compute full-file SHA-256")
    create.add_argument("--ffprobe", dest="ffprobe_path", help="path to the FFprobe executable")

    relocate = project_commands.add_parser("relocate", help="verify and register a new source-media location")
    relocate.add_argument("database", type=Path, help="path to the .aeyes database")
    relocate.add_argument("--source", required=True, type=Path, help="new source media file location")
    relocate.add_argument("--source-revision", help="specific source revision (defaults to the active revision)")

    add_source = project_commands.add_parser(
        "add-source", help="register a new encode or relocate the unchanged active source"
    )
    add_source.add_argument("database", type=Path, help="path to the .aeyes database")
    add_source.add_argument("--source", required=True, type=Path, help="source movie file")
    add_source.add_argument("--project-id", help="project ID (defaults to the only project in the database)")
    add_source.add_argument("--full-source-hash", action="store_true", help="store full SHA-256 for a new revision")
    add_source.add_argument("--ffprobe", dest="ffprobe_path", help="path to the FFprobe executable")
    native = project_commands.add_parser(
        "dsa-native", help="create and run database-native directed scene analysis"
    )
    actions = native.add_subparsers(dest="dsa_action", required=True)
    scene = actions.add_parser("scene", help="seal a scene definition and selected frames")
    prepare = actions.add_parser("prepare", help="prepare a saved native scene definition")
    run = actions.add_parser("run", help="create a model run for a sealed scene")
    resume = actions.add_parser("resume", help="start or resume an existing native run")
    for action in (scene, prepare, run, resume):
        action.add_argument("database", type=Path)
        action.add_argument("project_id")
    scene.add_argument("specification", type=Path)
    scene.add_argument("--fps", type=int, default=4)
    scene.add_argument("--decoder", choices=("software", "d3d11va"), default="software")
    scene.add_argument("--occurrence-decoder", choices=("software", "d3d11va"),
                       help="indexing route (defaults to a compatible saved index when available)")
    scene.add_argument("--stream-index", type=int)
    scene.add_argument("--define-only", action="store_true", help="save the definition without decoding")
    prepare.add_argument("preparation_id")
    run.add_argument("scene_id")
    run.add_argument("--model", required=True)
    run.add_argument("--batch-size", type=int, required=True)
    run.add_argument("--ollama-url", default="http://127.0.0.1:11434")
    resume.add_argument("run_id")
    resume.add_argument("--timeout", type=float, default=900)

    parity = project_commands.add_parser(
        "pass1-parity", help="compare a Pass 1 v3 run with its project projection read-only"
    )
    parity.add_argument("database", type=Path)
    parity.add_argument("run_directory", type=Path)
    return parser


def _dsa_native(args: argparse.Namespace) -> int:
    from contextlib import closing

    from aeyes.analysis.directed_scene import load_scene_specification
    from aeyes.analysis.ollama import LocalOllamaError
    from aeyes.project.dsa_native import (
        create_native_run,
        create_native_scene,
        define_native_scene,
        execute_native_run,
        prepare_native_scene,
    )
    from aeyes.project.operations import OperationConflictError
    from aeyes.project.progress import NativeOperationCancelled
    from aeyes.video.sampler import MediaSamplingError

    try:
        with closing(connect_database(args.database.resolve(strict=True))) as db:
            if args.dsa_action == "scene":
                create = define_native_scene if args.define_only else create_native_scene
                print(create(
                    db, args.project_id, load_scene_specification(args.specification),
                    fps=args.fps, decoder=args.decoder, video_stream_index=args.stream_index,
                    occurrence_decoder=args.occurrence_decoder,
                ))
            elif args.dsa_action == "prepare":
                print(prepare_native_scene(db, args.project_id, args.preparation_id))
            elif args.dsa_action == "run":
                print(create_native_run(
                    db, args.project_id, args.scene_id, model=args.model,
                    batch_size=args.batch_size, ollama_url=args.ollama_url,
                ))
            else:
                status = execute_native_run(
                    db, args.project_id, args.run_id, timeout_seconds=args.timeout,
                )
                print(status)
                return int(status != "completed")
    except (OSError, ValueError, sqlite3.Error, LocalOllamaError, MediaSamplingError, SubprocessError,
            OperationConflictError, NativeOperationCancelled) as exc:
        print(f"Unable to run database-native DSA: {exc}", file=sys.stderr)
        return 1
    return 0


def _index_movie(args: argparse.Namespace) -> int:
    from contextlib import closing
    from uuid import uuid4

    from aeyes.project.occurrence_index import build_occurrence_index
    from aeyes.project.operations import OperationConflictError
    from aeyes.project.progress import NativeOperationCancelled
    from aeyes.video.sampler import MediaSamplingError

    try:
        with closing(connect_database(args.database.resolve(strict=True))) as db:
            revision = args.source_revision
            if revision is None:
                rows = db.execute("SELECT active_source_revision_id FROM project").fetchall()
                if len(rows) != 1 or not rows[0][0]:
                    raise ValueError("Specify a registered source revision")
                revision = rows[0][0]
            result = build_occurrence_index(
                db, revision, args.stream_index, args.decoder, operation_id=f"index-movie:{uuid4()}",
            )
            print(json.dumps(result))
    except (KeyboardInterrupt, NativeOperationCancelled):
        print("Occurrence indexing cancelled", file=sys.stderr)
        return 130
    except (OSError, ValueError, sqlite3.Error, OperationConflictError, SubprocessError, MediaSamplingError) as exc:
        print(f"Unable to index movie: {exc}", file=sys.stderr)
        return 1
    return 0


def _navigate_project(args: argparse.Namespace) -> int:
    from contextlib import closing

    from aeyes.project.navigation import list_project
    from aeyes.project.pass2_workflow import open_pass2_readonly

    try:
        database = args.database.resolve(strict=True)
        if args.project_command == "init-assets":
            from aeyes.project.paths import ensure_project_asset_root

            with closing(open_pass2_readonly(database)) as db:
                report_database(db)
            print(ensure_project_asset_root(database))
            return 0
        if args.project_command == "pass1-handoff":
            from aeyes.project.pass1_handoff import plan_pass1_handoff

            if set(args.cut) & set(args.keep):
                raise ValueError("A frame cannot be selected for both CUT and KEEP")
            choices = {frame: "cut" for frame in args.cut} | {frame: "keep" for frame in args.keep}
            with closing(open_pass2_readonly(database)) as db:
                print(json.dumps(plan_pass1_handoff(db, args.model_run_id, choices), indent=2, default=str))
            return 0
        if args.project_command == "list":
            from aeyes.project.paths import managed_asset_root

            with closing(open_pass2_readonly(database)) as db:
                root = args.assets_root or managed_asset_root(db)
                print(json.dumps(list_project(db, root), indent=2))
        else:
            from aeyes.project.dashboard import serve_project

            serve_project(database, asset_root=args.assets_root, open_browser=not args.no_browser)
    except (OSError, sqlite3.Error, ValueError, KeyError, TypeError) as exc:
        print(f"Unable to open project: {exc}", file=sys.stderr)
        return 2
    return 0


def _verify_project(args: argparse.Namespace) -> int:
    database = args.database
    if not database.is_file():
        print(f"Project database does not exist or is not a file: {database}", file=sys.stderr)
        return 2

    try:
        database_uri = database.resolve(strict=True).as_uri() + "?mode=ro"
        connection = sqlite3.connect(database_uri, uri=True, timeout=30.0)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("PRAGMA busy_timeout=30000")
        try:
            report = verify_database(
                connection,
                profile="deep" if args.deep else "standard",
                asset_root=args.assets_root or asset_root_for_project(database),
            )
        finally:
            connection.close()
    except (OSError, sqlite3.DatabaseError, ValueError, KeyError, TypeError) as exc:
        print(f"Unable to verify project database: {exc}", file=sys.stderr)
        return 2

    if args.json:
        payload = {"database": str(database.resolve()), **report.to_dict()}
        print(json.dumps(payload, indent=2, sort_keys=True))
    else:
        errors = sum(item.severity == "error" for item in report.findings)
        warnings = sum(item.severity == "warning" for item in report.findings)
        infos = sum(item.severity == "info" for item in report.findings)
        status = "OK" if report.ok else "FAILED"
        print(f"Project verification: {status}")
        print("Movie structure ready" if report.movie_ready else "Movie structure incomplete or invalid")
        print(f"Database: {database.resolve()}")
        print(f"Profile: {report.profile}")
        print(f"Findings: {errors} error(s), {warnings} warning(s), {infos} info")
        for finding in report.findings:
            print(
                f"[{finding.severity.upper()}] {finding.code} "
                f"{finding.subject_type}:{finding.subject_id} — {finding.message}"
            )
        if not report.findings:
            print("No findings.")
    return 0 if report.ok else 1


def _add_source(args: argparse.Namespace) -> int:
    if not args.database.is_file():
        print(f"Project database does not exist or is not a file: {args.database}", file=sys.stderr)
        return 2
    connection = None
    try:
        connection = connect_database(args.database)
        result = register_source_media(
            connection,
            args.source,
            project_id=args.project_id,
            include_full_sha256=args.full_source_hash,
            ffprobe_path=args.ffprobe_path,
        )
    except (OSError, sqlite3.DatabaseError, ValueError, RuntimeError) as exc:
        print(f"Unable to register project source: {exc}", file=sys.stderr)
        return 2
    finally:
        if connection is not None:
            connection.close()

    if result.is_new_revision:
        print(f"Created source revision {result.revision_number}: {result.source_revision_id}")
        if result.supersedes_revision_id:
            print(f"Supersedes source revision: {result.supersedes_revision_id}")
    else:
        print(f"Existing source revision preserved: {result.source_revision_id}")
        if result.previous_current_path and result.previous_current_path != str(result.path):
            print(f"Previous location retained in history: {result.previous_current_path}")
    print(f"Current source location: {result.path}")
    print(f"Video streams registered: {len(result.video_stream_ids)}")
    print(f"Source fingerprint: {result.fingerprint.algorithm}")
    if not result.fingerprint.full_sha256:
        print("Sampled evidence only. Full byte identity has not been verified.")
    if result.fingerprint.full_sha256:
        print(f"Full SHA-256: {result.fingerprint.full_sha256}")
    return 0



def _relocate_project(args: argparse.Namespace) -> int:
    if not args.database.is_file():
        print(f"Project database does not exist or is not a file: {args.database}", file=sys.stderr)
        return 2
    connection = None
    try:
        connection = connect_database(args.database)
        result = relocate_source_location(
            connection,
            args.source,
            source_revision_id=args.source_revision,
        )
    except (OSError, sqlite3.DatabaseError, ValueError) as exc:
        print(f"Unable to relocate project source: {exc}", file=sys.stderr)
        return 2
    finally:
        if connection is not None:
            connection.close()

    print(f"Source revision preserved: {result.source_revision_id}")
    print(f"Current source location: {result.path}")
    if result.previous_current_path and result.previous_current_path != str(result.path):
        print(f"Previous location retained in history: {result.previous_current_path}")
    print(f"Fingerprint verified: {result.fingerprint.algorithm}")
    if not result.fingerprint.full_sha256:
        print("Sampled evidence only. Full byte identity has not been verified.")
    if result.fingerprint.full_sha256:
        print("Stored full SHA-256 verified.")
    return 0



def _create_project(args: argparse.Namespace) -> int:
    try:
        result = create_project_database(
            args.database,
            args.source,
            name=args.name,
            include_full_sha256=args.full_source_hash,
            ffprobe_path=args.ffprobe_path,
        )
    except (OSError, sqlite3.DatabaseError, ValueError, RuntimeError) as exc:
        print(f"Unable to create project database: {exc}", file=sys.stderr)
        return 2

    print(f"Created project database: {result.database_path}")
    print(f"Project ID: {result.project_id}")
    print(f"Asset root: {asset_root_for_project(result.database_path)}")
    print(f"Source revision: {result.source_revision_id}")
    print(f"Video streams registered: {len(result.video_stream_ids)}")
    print(f"Source fingerprint: {result.fingerprint.algorithm}")
    if not result.fingerprint.full_sha256:
        print("Sampled evidence only. Full byte identity has not been verified.")
    if result.fingerprint.full_sha256:
        print(f"Full SHA-256: {result.fingerprint.full_sha256}")
    return 0


def _report_project(args: argparse.Namespace) -> int:
    database = args.database
    if not database.is_file():
        print(f"Project database does not exist or is not a file: {database}", file=sys.stderr)
        return 2
    try:
        database_uri = database.resolve(strict=True).as_uri() + "?mode=ro"
        connection = sqlite3.connect(database_uri, uri=True, timeout=30.0)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("PRAGMA busy_timeout=30000")
        try:
            report = report_database(connection)
        finally:
            connection.close()
    except (OSError, sqlite3.DatabaseError, ValueError, KeyError, TypeError) as exc:
        print(f"Unable to report project database: {exc}", file=sys.stderr)
        return 2

    if args.json:
        payload = {"database": str(database.resolve()), **report}
        print(json.dumps(payload, indent=2, sort_keys=True))
    else:
        projects = report["projects"]
        if not projects:
            print("Project database contains no project record.")
        for project in projects:
            print(f"Project: {project['name']} ({project['project_id']})")
            print(f"Format version: {project['format_version']}")
            print(f"Status: {project['status']}")
        print(
            f"Sources: {report['sources']['revisions']} revision(s), "
            f"{report['sources']['current_locations']} current location(s)"
        )
        print(
            f"Frames: {report['frames']['canonical_frames']} canonical frame(s), "
            f"{report['frames']['streams']} stream(s), "
            f"{report['frames']['frame_sets']} frame set(s)"
        )
        for key, label in (
            ("dsa_requests", "DSA requests"),
            ("pass1_scans", "Pass 1 scans"),
            ("model_invocations", "Model invocations"),
            ("pass2_runs", "Pass 2 runs"),
            ("operations", "Operations"),
        ):
            print(f"{label}: {_format_status_counts(report['workflows'][key])}")
        for workflow, counts in report["workflows"]["model_runs"].items():
            print(f"Model runs ({workflow}): {_format_status_counts(counts)}")
        print(
            f"Review: {report['review']['scopes']} scope(s), "
            f"{report['review']['human_assessments']} human assessment(s)"
        )
        print(f"Handoffs: {_format_status_counts(report['editorial']['handoffs'])}")
        print(
            "Block Builder revisions: "
            f"{_format_status_counts(report['editorial']['block_builder_revisions'])}"
        )
        print(
            f"Artifacts: {report['artifacts']['total']} total; "
            f"{report['reconstruction']['recipes']} reconstruction recipe(s), "
            f"{report['reconstruction']['dependencies']} dependency edge(s)"
        )
    return 0


def _pass1_parity(args: argparse.Namespace) -> int:
    from contextlib import closing

    from aeyes.project.pass1_v3 import compare_pass1_v3

    try:
        uri = args.database.resolve(strict=True).as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True)) as db:
            report = compare_pass1_v3(db, args.run_directory)
        print(json.dumps(report, indent=2))
        return 0 if report["status"] == "matched" else 1
    except (OSError, ValueError, sqlite3.Error, KeyError, TypeError) as exc:
        print(f"Pass 1 parity: {exc}", file=sys.stderr)
        return 2


def _format_status_counts(counts: dict[str, int]) -> str:
    if not counts:
        return "none"
    return ", ".join(f"{status}: {count}" for status, count in counts.items())



def main(argv: Sequence[str] | None = None) -> int:
    """Run a project command or initialize the default application shell."""
    parser = _build_parser()
    args = parser.parse_args(argv)
    if args.command == "project" and args.project_command in {"open", "create", "dsa-native", "index-movie"}:
        logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(message)s")
    if args.command == "project" and args.project_command in {"open", "list", "init-assets", "pass1-handoff"}:
        return _navigate_project(args)
    if args.command == "project" and args.project_command == "index-movie":
        return _index_movie(args)
    if args.command == "project" and args.project_command == "dsa-native":
        return _dsa_native(args)
    if args.command == "project" and args.project_command == "verify":
        return _verify_project(args)
    if args.command == "project" and args.project_command == "report":
        return _report_project(args)
    if args.command == "project" and args.project_command == "restore":
        try:
            result = copy_project_database(
                args.backup, args.destination.expanduser().absolute(), expected_project_id=args.project_id,
            )
        except (OSError, ValueError, sqlite3.Error) as exc:
            print(f"Restore project: {exc}", file=sys.stderr)
            return 2
        print(f"Restored project {result['project_id']} to {result['path']}")
        return 0
    if args.command == "project" and args.project_command == "create":
        return _create_project(args)
    if args.command == "project" and args.project_command == "relocate":
        return _relocate_project(args)
    if args.command == "project" and args.project_command == "add-source":
        return _add_source(args)
    if args.command == "project" and args.project_command == "pass1-parity":
        return _pass1_parity(args)
    if args.command is not None:
        parser.error("unsupported command")

    config = AppConfig()
    config.create_directories()
    configure_logging(config.logs_dir)

    logger.info("%s initialized.", config.app_name)
    print(f"{config.app_name} is ready.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
