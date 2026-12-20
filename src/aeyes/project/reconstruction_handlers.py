"""Trusted, deterministic handlers for reconstructable project artifacts."""
from __future__ import annotations

import fractions
import json
import sqlite3
from typing import Any

from .database import read_snapshot
from .editorial import validate_editorial_chain
from .reconstruction import RecipeHandlerSpec
from .semantics import pass2_result_hash

MAX_EXPORT_BYTES = 16 * 1024 * 1024
PASS2_CUT_INTERVAL_EXPORT_RECIPE_TYPE = "pass2.cut_intervals.json.v1"
PASS2_CUT_INTERVAL_EXPORT_HANDLER_SPEC = RecipeHandlerSpec(
    database_input_kinds=("pass2_run",),
)


def _rows(
    connection: sqlite3.Connection,
    query: str,
    parameters: tuple[Any, ...],
) -> list[sqlite3.Row]:
    cursor = connection.cursor()
    cursor.row_factory = sqlite3.Row
    return cursor.execute(query, parameters).fetchall()


def _validated_pass2_result(
    connection: sqlite3.Connection, pass2_run_id: str, expected_result_hash: str,
) -> tuple[sqlite3.Row, list[sqlite3.Row]]:
    """Verify the stored semantic result without generating or writing an export."""
    if not isinstance(pass2_run_id, str) or not pass2_run_id.strip():
        raise ValueError("pass2_run_id must be a non-empty string")
    if not isinstance(expected_result_hash, str) or not expected_result_hash:
        raise ValueError("expected_result_hash must be a non-empty semantic pin")

    cursor = connection.cursor()
    cursor.row_factory = sqlite3.Row
    run = cursor.execute(
        """SELECT pass2_run_id, project_id, source_revision_id,
                  handoff_hash, block_builder_hash, result_hash, status
           FROM pass2_run WHERE pass2_run_id=?""",
        (pass2_run_id,),
    ).fetchone()
    if run is None:
        raise ValueError(f"Pass 2 run {pass2_run_id!r} does not exist")
    if run["status"] != "completed":
        raise ValueError("Pass 2 cut interval export requires a completed run")
    if not isinstance(run["result_hash"], str) or not run["result_hash"]:
        raise ValueError("completed Pass 2 run has no result hash")
    if run["result_hash"] != expected_result_hash:
        raise ValueError("Pass 2 result hash does not match the recipe's pinned input hash")

    # Each canonical interval needs well over 200 bytes even with empty IDs.
    count, ids = connection.execute("""
        SELECT count(*), coalesce(sum(length(CAST(cut_interval_id AS BLOB)) +
          length(CAST(start_result_id AS BLOB)) + length(CAST(end_result_id AS BLOB))),0)
        FROM pass2_cut_interval WHERE pass2_run_id=?
    """, (pass2_run_id,)).fetchone()
    if count * 200 + ids > MAX_EXPORT_BYTES:
        raise ValueError("Pass 2 export exceeds the byte limit")
    validate_editorial_chain(connection, pass2_run_id)
    boundary_rows = _rows(
        connection,
        """SELECT t.ordinal, t.boundary_type, t.keep_frame_id, t.cut_frame_id,
                  r.selected_frame_id, f.pts AS selected_pts, r.method,
                  r.invocation_id, t.status, f.project_id, f.source_revision_id,
                  v.source_revision_id AS stream_source
           FROM pass2_boundary_task t
           LEFT JOIN pass2_boundary_result r ON r.boundary_task_id=t.boundary_task_id
           LEFT JOIN canonical_frame f ON f.frame_id=r.selected_frame_id
           LEFT JOIN video_stream v ON v.stream_id=f.stream_id
           WHERE t.pass2_run_id=?
           ORDER BY t.ordinal""",
        (pass2_run_id,),
    )
    if any(
        row["status"] != "resolved" or row["project_id"] != run["project_id"]
        or row["source_revision_id"] != run["source_revision_id"]
        or row["stream_source"] != run["source_revision_id"]
        for row in boundary_rows
    ):
        raise ValueError("Pass 2 boundary result or stream has invalid ownership")
    interval_rows = _rows(
        connection,
        """SELECT ci.ordinal, ci.cut_interval_id,
                  ci.start_result_id, ci.end_result_id,
                  ci.start_time_num AS start_pts, ci.end_time_num AS end_pts,
                  ci.time_base_num, ci.time_base_den,
                  st.pass2_run_id AS start_run_id,
                  et.pass2_run_id AS end_run_id,
                  st.boundary_type AS start_boundary_type,
                  et.boundary_type AS end_boundary_type,
                  sf.stream_id AS start_stream_id,
                  ef.stream_id AS end_stream_id,
                  sf.pts AS selected_start_pts,
                  ef.pts AS selected_end_pts,
                  vs.time_base_num AS stream_time_base_num,
                  vs.time_base_den AS stream_time_base_den
           FROM pass2_cut_interval ci
           JOIN pass2_boundary_result sr ON sr.boundary_result_id=ci.start_result_id
           JOIN pass2_boundary_task st ON st.boundary_task_id=sr.boundary_task_id
           JOIN canonical_frame sf ON sf.frame_id=sr.selected_frame_id
           JOIN video_stream vs ON vs.stream_id=sf.stream_id
           JOIN pass2_boundary_result er ON er.boundary_result_id=ci.end_result_id
           JOIN pass2_boundary_task et ON et.boundary_task_id=er.boundary_task_id
           JOIN canonical_frame ef ON ef.frame_id=er.selected_frame_id
           WHERE ci.pass2_run_id=?
           ORDER BY ci.ordinal""",
        (pass2_run_id,),
    )
    for row in interval_rows:
        if row["start_run_id"] != pass2_run_id or row["end_run_id"] != pass2_run_id:
            raise ValueError("Pass 2 cut interval references a boundary from another run")
        if row["start_boundary_type"] != "start" or row["end_boundary_type"] != "end":
            raise ValueError("Pass 2 cut interval boundary types are invalid")
        if row["start_stream_id"] != row["end_stream_id"]:
            raise ValueError("Pass 2 cut interval boundaries must belong to the same video stream")
        if row["start_pts"] != row["selected_start_pts"] or row["end_pts"] != row["selected_end_pts"]:
            raise ValueError("Pass 2 cut interval timestamps must match their selected boundary frames")
        if (
            row["time_base_num"] != row["stream_time_base_num"]
            or row["time_base_den"] != row["stream_time_base_den"]
        ):
            raise ValueError("Pass 2 cut interval time base must match its video stream")

    boundaries = [
        {
            "ordinal": row["ordinal"],
            "boundary_type": row["boundary_type"],
            "keep_frame_id": row["keep_frame_id"],
            "cut_frame_id": row["cut_frame_id"],
            "selected_frame_id": row["selected_frame_id"],
            "selected_pts": row["selected_pts"],
            "method": row["method"],
            "invocation_id": row["invocation_id"],
        }
        for row in boundary_rows
    ]
    semantic_intervals = [
        {
            "ordinal": row["ordinal"],
            "start_pts": row["start_pts"],
            "end_pts": row["end_pts"],
            "time_base_num": row["time_base_num"],
            "time_base_den": row["time_base_den"],
        }
        for row in interval_rows
    ]
    actual_hash = pass2_result_hash(
        run["handoff_hash"],
        run["block_builder_hash"],
        boundaries,
        semantic_intervals,
    )
    if actual_hash != run["result_hash"]:
        raise ValueError("Pass 2 result hash does not match its stored boundary and interval records")

    return run, interval_rows


@read_snapshot
def build_pass2_cut_interval_export(
    connection: sqlite3.Connection,
    pass2_run_id: str,
    expected_result_hash: str,
) -> bytes:
    """Build canonical JSON bytes from a completed, hash-verified Pass 2 run.

    No filesystem or database writes occur. PTS and time-base values remain
    integers, and exact seconds are represented as reduced rational numbers.
    """
    run, interval_rows = _validated_pass2_result(connection, pass2_run_id, expected_result_hash)
    intervals = []
    for row in interval_rows:
        time_base_num = row["time_base_num"]
        time_base_den = row["time_base_den"]
        start_seconds = fractions.Fraction(row["start_pts"] * time_base_num, time_base_den)
        end_seconds = fractions.Fraction(row["end_pts"] * time_base_num, time_base_den)
        intervals.append({
            "ordinal": row["ordinal"],
            "cut_interval_id": row["cut_interval_id"],
            "start_boundary_result_id": row["start_result_id"],
            "end_boundary_result_id": row["end_result_id"],
            "stream_id": row["start_stream_id"],
            "start_pts": row["start_pts"],
            "end_pts": row["end_pts"],
            "time_base": {
                "numerator": time_base_num,
                "denominator": time_base_den,
            },
            "start_time_seconds": {
                "numerator": start_seconds.numerator,
                "denominator": start_seconds.denominator,
            },
            "end_time_seconds": {
                "numerator": end_seconds.numerator,
                "denominator": end_seconds.denominator,
            },
        })

    payload = {
        "schema": "aeyes.pass2-cut-intervals",
        "schema_version": 1,
        "project_id": run["project_id"],
        "source_revision_id": run["source_revision_id"],
        "pass2_run_id": run["pass2_run_id"],
        "result_hash": run["result_hash"],
        "intervals": intervals,
    }
    encoder = json.JSONEncoder(ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":"))
    output = bytearray()
    for part in encoder.iterencode(payload):
        chunk = part.encode()
        if len(output) + len(chunk) + 1 > MAX_EXPORT_BYTES:
            raise ValueError("Pass 2 export exceeds the byte limit")
        output.extend(chunk)
    output.append(10)
    return bytes(output)
