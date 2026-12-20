"""Read-only project database summary reporting."""
from __future__ import annotations

import sqlite3
from typing import Any

from .database import read_snapshot

_REPORT_TABLES = {
    "project",
    "source_media_revision",
    "source_media_location",
    "video_stream",
    "canonical_frame",
    "frame_acquisition",
    "frame_set",
    "dsa_request",
    "pass1_scan",
    "model_run",
    "model_invocation",
    "run_frame_coverage",
    "review_scope",
    "human_assessment",
    "range_selection",
    "range_selection_revision",
    "handoff",
    "block_builder_revision",
    "pass2_run",
    "artifact",
    "reconstruction_recipe",
    "artifact_dependency",
    "project_operation",
    "taxonomy",
    "taxonomy_revision",
    "dsa_target",
    "dsa_target_revision",
    "pass1_scan_profile",
    "pass1_scan_profile_revision",
    "model_assessment",
    "pass2_boundary_task",
    "pass2_boundary_result",
    "pass2_cut_interval",
    "block_builder_decision",
}


def _table_names(connection: sqlite3.Connection) -> set[str]:
    return {
        row[0]
        for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        )
    }


def _count(connection: sqlite3.Connection, table: str) -> int:
    return connection.execute(f"SELECT count(*) FROM {table}").fetchone()[0]


def _grouped_counts(connection: sqlite3.Connection, table: str, column: str) -> dict[str, int]:
    return {
        str(row[0]): row[1]
        for row in connection.execute(
            f"SELECT {column}, count(*) FROM {table} GROUP BY {column} ORDER BY {column}"
        )
    }


@read_snapshot
def report_database(connection: sqlite3.Connection) -> dict[str, Any]:
    """Return a compact read-only inventory of the project's persisted work."""
    missing = sorted(_REPORT_TABLES - _table_names(connection))
    if missing:
        raise sqlite3.DatabaseError(f"project schema is missing required tables: {', '.join(missing)}")

    projects = [
        {
            "project_id": row[0],
            "name": row[1],
            "format_version": row[2],
            "status": row[3],
            "active_source_revision_id": row[4],
        }
        for row in connection.execute(
            """SELECT project_id,name,format_version,status,active_source_revision_id
               FROM project ORDER BY created_at,project_id"""
        )
    ]

    sources = {
        "revisions": _count(connection, "source_media_revision"),
        "verification_status": _grouped_counts(
            connection, "source_media_revision", "verification_status"
        ),
        "current_locations": connection.execute(
            "SELECT count(*) FROM source_media_location WHERE is_current=1"
        ).fetchone()[0],
    }
    frames = {
        "streams": _count(connection, "video_stream"),
        "canonical_frames": _count(connection, "canonical_frame"),
        "frame_acquisitions": _grouped_counts(
            connection, "frame_acquisition", "status"
        ),
        "frame_sets": _count(connection, "frame_set"),
        "frame_sets_by_status": _grouped_counts(connection, "frame_set", "status"),
    }
    workflows = {
        "dsa_requests": _grouped_counts(connection, "dsa_request", "status"),
        "pass1_scans": _grouped_counts(connection, "pass1_scan", "status"),
        "model_runs": {
            workflow: statuses
            for workflow, statuses in (
                (row[0], _grouped_counts_for_workflow(connection, row[0]))
                for row in connection.execute(
                    "SELECT DISTINCT workflow_type FROM model_run ORDER BY workflow_type"
                )
            )
        },
        "model_invocations": _grouped_counts(connection, "model_invocation", "status"),
        "model_assessments": _count(connection, "model_assessment"),
        "frame_coverage": _grouped_counts(connection, "run_frame_coverage", "status"),
        "pass2_runs": _grouped_counts(connection, "pass2_run", "status"),
        "operations": _grouped_counts(connection, "project_operation", "status"),
    }
    review = {
        "scopes": _count(connection, "review_scope"),
        "human_assessments": _count(connection, "human_assessment"),
    }
    editorial = {
        "range_selections": _count(connection, "range_selection"),
        "range_revisions": _count(connection, "range_selection_revision"),
        "block_builder_decisions": _count(connection, "block_builder_decision"),
        "pass2_boundary_tasks": _grouped_counts(connection, "pass2_boundary_task", "status"),
        "pass2_boundary_results": _count(connection, "pass2_boundary_result"),
        "cut_intervals": _count(connection, "pass2_cut_interval"),
        "handoffs": _grouped_counts(connection, "handoff", "status"),
        "block_builder_revisions": _grouped_counts(
            connection, "block_builder_revision", "status"
        ),
    }
    artifacts = {
        "total": _count(connection, "artifact"),
        "by_role": _grouped_counts(connection, "artifact", "role"),
        "by_availability": _grouped_counts(connection, "artifact", "availability_status"),
    }
    reconstruction = {
        "recipes": _count(connection, "reconstruction_recipe"),
        "dependencies": _count(connection, "artifact_dependency"),
    }
    return {
        "projects": projects,
        "sources": sources,
        "frames": frames,
        "workflows": workflows,
        "review": review,
        "editorial": editorial,
        "artifacts": artifacts,
        "reconstruction": reconstruction,
    }


def _grouped_counts_for_workflow(
    connection: sqlite3.Connection,
    workflow_type: str,
) -> dict[str, int]:
    return {
        str(row[0]): row[1]
        for row in connection.execute(
            """SELECT status,count(*) FROM model_run
               WHERE workflow_type=? GROUP BY status ORDER BY status""",
            (workflow_type,),
        )
    }

