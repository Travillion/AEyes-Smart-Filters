"""Create a new .aeyes project and register its initial source media."""
from __future__ import annotations

import json
import os
import sqlite3
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from fractions import Fraction
from pathlib import Path
from typing import Any

from aeyes.project.database import connect_database, initialize_database
from aeyes.project.fingerprint import SourceChangedError, SourceFingerprint, fingerprint_file
from aeyes.project.source import _write_scope, relocate_source_location
from aeyes.video.probe import MediaInfo, VideoStreamInfo, probe_media


class ProjectCreationError(ValueError):
    """Raised when a source cannot form a valid initial project."""


@dataclass(frozen=True, slots=True)
class ProjectCreationResult:
    database_path: Path
    media_path: Path
    project_id: str
    source_revision_id: str
    video_stream_ids: tuple[str, ...]
    fingerprint: SourceFingerprint


def _file_snapshot(path: Path) -> os.stat_result:
    return path.stat()


def _same_file_snapshot(before: os.stat_result, after: os.stat_result) -> bool:
    return (
        before.st_size == after.st_size
        and before.st_mtime_ns == after.st_mtime_ns
        and before.st_dev == after.st_dev
        and before.st_ino == after.st_ino
    )


def _fraction_pair(value: Fraction | None, field: str) -> tuple[int | None, int | None]:
    if value is None:
        return None, None
    if value.numerator <= 0 or value.denominator <= 0:
        raise ProjectCreationError(f"{field} must be a positive rational value")
    return value.numerator, value.denominator


def _stream_metadata(stream: VideoStreamInfo) -> str:
    metadata: dict[str, Any] = {
        "pixel_format": stream.pixel_format,
        "color_transfer": stream.color_transfer,
        "color_primaries": stream.color_primaries,
        "color_space": stream.color_space,
        "bits_per_raw_sample": stream.bits_per_raw_sample,
        "nominal_frame_rate": (
            str(stream.nominal_frame_rate) if stream.nominal_frame_rate is not None else None
        ),
        "duration_ts": stream.duration_ts,
        "start_pts": stream.start_pts,
        "is_hdr": stream.is_hdr,
    }
    return json.dumps(
        metadata,
        ensure_ascii=False,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    )


def create_project_database(
    database_path: str | Path,
    media_path: str | Path,
    *,
    name: str | None = None,
    include_full_sha256: bool = False,
    ffprobe_path: str | None = None,
) -> ProjectCreationResult:
    """Create a new project atomically and pin its initial verified source revision."""
    database = Path(database_path).expanduser().resolve()
    media = Path(media_path).expanduser().resolve()

    if database.suffix.lower() != ".aeyes":
        raise ProjectCreationError("project database path must use the .aeyes extension")
    if database == media:
        raise ProjectCreationError("project database path cannot overwrite the source media")
    if name is not None and (not name.strip() or name.strip() != name):
        raise ProjectCreationError("project name must be a non-empty trimmed string")
    project_name = name or media.stem
    if not project_name.strip():
        raise ProjectCreationError("project name must be non-empty")
    if not media.is_file():
        raise FileNotFoundError(f"Source media file does not exist: {media}")
    if database.exists() and database.stat().st_size > 0:
        raise FileExistsError(f"Refusing to overwrite an existing project database: {database}")

    before = _file_snapshot(media)
    media_info: MediaInfo = probe_media(media, ffprobe_path=ffprobe_path)
    if not media_info.video_streams:
        raise ProjectCreationError("source media does not contain a video stream")
    for stream in media_info.video_streams:
        if stream.index < 0 or stream.time_base is None:
            raise ProjectCreationError(
                f"video stream {stream.index} must have a non-negative index and valid time base"
            )
        _fraction_pair(stream.time_base, f"video stream {stream.index} time base")

    fingerprint = fingerprint_file(media, include_full_sha256=include_full_sha256)
    after = _file_snapshot(media)
    if not _same_file_snapshot(before, after):
        raise SourceChangedError("Source media changed while it was being probed and fingerprinted")
    if media_info.size_bytes is not None and media_info.size_bytes != fingerprint.file_size:
        raise SourceChangedError("FFprobe size differs from the fingerprinted source file size")

    duration_num: int | None = None
    duration_den: int | None = None
    if media_info.duration is not None and media_info.duration > 0:
        duration = Fraction(media_info.duration)
        duration_num, duration_den = duration.numerator, duration.denominator

    project_id = str(uuid.uuid4())
    source_revision_id = str(uuid.uuid4())
    location_id = str(uuid.uuid4())
    stream_ids = tuple(str(uuid.uuid4()) for _ in media_info.video_streams)
    verified_at = datetime.now(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")

    database.parent.mkdir(parents=True, exist_ok=True)
    connection = connect_database(database)
    try:
        initialize_database(connection)
        connection.execute("BEGIN IMMEDIATE")
        try:
            connection.execute(
                "INSERT INTO project(project_id,format_version,name) VALUES (?,?,?)",
                (project_id, 1, project_name),
            )
            connection.execute(
                """INSERT INTO source_media_revision(
                       source_revision_id,project_id,revision_number,original_path,file_size,
                       sampled_fingerprint,fingerprint_algorithm,full_sha256,
                       duration_num,duration_den,verification_status
                   ) VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    source_revision_id,
                    project_id,
                    1,
                    str(media),
                    fingerprint.file_size,
                    fingerprint.sampled_sha256,
                    fingerprint.algorithm,
                    fingerprint.full_sha256,
                    duration_num,
                    duration_den,
                    "verified",
                ),
            )
            connection.execute(
                """INSERT INTO source_media_location(
                       location_id,source_revision_id,path,is_current,verified_at
                   ) VALUES (?,?,?,?,?)""",
                (location_id, source_revision_id, str(media), 1, verified_at),
            )
            for stream_id, stream in zip(stream_ids, media_info.video_streams, strict=True):
                time_base_num, time_base_den = _fraction_pair(
                    stream.time_base, f"video stream {stream.index} time base"
                )
                frame_rate = (
                    stream.frame_rate
                    if stream.frame_rate is not None and stream.frame_rate.numerator > 0
                    else None
                )
                rate_num, rate_den = _fraction_pair(frame_rate, "average frame rate")
                connection.execute(
                    """INSERT INTO video_stream(
                           stream_id,source_revision_id,stream_index,codec_name,width,height,
                           time_base_num,time_base_den,avg_rate_num,avg_rate_den,color_metadata_json
                       ) VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                    (
                        stream_id,
                        source_revision_id,
                        stream.index,
                        stream.codec,
                        stream.width,
                        stream.height,
                        time_base_num,
                        time_base_den,
                        rate_num,
                        rate_den,
                        _stream_metadata(stream),
                    ),
                )
            connection.execute(
                """UPDATE project SET active_source_revision_id=?
                   WHERE project_id=?""",
                (source_revision_id, project_id),
            )
            if not _same_file_snapshot(before, _file_snapshot(media)):
                raise SourceChangedError("Source media changed before project creation committed")
            connection.commit()
        except BaseException:
            connection.rollback()
            raise
    finally:
        connection.close()

    return ProjectCreationResult(
        database_path=database,
        media_path=media,
        project_id=project_id,
        source_revision_id=source_revision_id,
        video_stream_ids=stream_ids,
        fingerprint=fingerprint,
    )



@dataclass(frozen=True, slots=True)
class SourceRegistrationResult:
    project_id: str
    source_revision_id: str
    revision_number: int
    is_new_revision: bool
    supersedes_revision_id: str | None
    path: Path
    fingerprint: SourceFingerprint
    video_stream_ids: tuple[str, ...]
    previous_current_path: str | None = None


def register_source_media(
    connection: sqlite3.Connection,
    media_path: str | Path,
    *,
    project_id: str | None = None,
    include_full_sha256: bool = False,
    ffprobe_path: str | None = None,
) -> SourceRegistrationResult:
    """Relocate the active source when identical, otherwise append a new revision."""
    media = Path(media_path).expanduser().resolve(strict=True)
    if not media.is_file():
        raise FileNotFoundError(f"Source media path is not a regular file: {media}")

    if project_id is None:
        projects = connection.execute(
            "SELECT project_id,active_source_revision_id FROM project ORDER BY created_at,project_id"
        ).fetchall()
        if len(projects) != 1:
            raise ProjectCreationError("project database must contain exactly one project")
        project = projects[0]
    else:
        project = connection.execute(
            "SELECT project_id,active_source_revision_id FROM project WHERE project_id=?",
            (project_id,),
        ).fetchone()
        if project is None:
            raise ProjectCreationError(f"unknown project: {project_id}")
    project_id = project[0]
    active_revision_id = project[1]

    active = None
    if active_revision_id is not None:
        active = connection.execute(
            """SELECT project_id,revision_number,file_size,sampled_fingerprint,
                      fingerprint_algorithm,full_sha256,verification_status
               FROM source_media_revision WHERE source_revision_id=?""",
            (active_revision_id,),
        ).fetchone()
        if active is None or active[0] != project_id:
            raise ProjectCreationError("project active source revision is missing or belongs to another project")
        if active[6] != "verified":
            raise ProjectCreationError("active source revision must be verified before adding source media")
        if active[4] != "sampled-sha256-v1" or not active[3]:
            raise ProjectCreationError("active source revision has no supported sampled fingerprint")
    elif connection.execute(
        "SELECT 1 FROM source_media_revision WHERE project_id=? LIMIT 1",
        (project_id,),
    ).fetchone():
        raise ProjectCreationError("project has source history but no active source revision")

    before = _file_snapshot(media)
    media_info: MediaInfo = probe_media(media, ffprobe_path=ffprobe_path)
    if not media_info.video_streams:
        raise ProjectCreationError("source media does not contain a video stream")
    for stream in media_info.video_streams:
        if stream.index < 0 or stream.time_base is None:
            raise ProjectCreationError(
                f"video stream {stream.index} must have a non-negative index and valid time base"
            )
        _fraction_pair(stream.time_base, f"video stream {stream.index} time base")

    fingerprint = fingerprint_file(
        media,
        include_full_sha256=bool(active and active[5]) or (active is None and include_full_sha256),
    )
    if not _same_file_snapshot(before, _file_snapshot(media)):
        raise SourceChangedError("Source media changed while it was being probed and fingerprinted")
    if media_info.size_bytes is not None and media_info.size_bytes != fingerprint.file_size:
        raise SourceChangedError("FFprobe size differs from the fingerprinted source file size")

    matches_active = bool(
        active
        and fingerprint.file_size == active[2]
        and fingerprint.sampled_sha256 == active[3]
        and fingerprint.algorithm == active[4]
        and (not active[5] or fingerprint.full_sha256 == active[5])
    )
    if matches_active:
        relocated = relocate_source_location(
            connection,
            media,
            source_revision_id=active_revision_id,
            _fingerprint=fingerprint,
            _snapshot_before=before,
        )
        stream_ids = tuple(
            row[0]
            for row in connection.execute(
                """SELECT stream_id FROM video_stream
                   WHERE source_revision_id=? ORDER BY stream_index""",
                (active_revision_id,),
            )
        )
        return SourceRegistrationResult(
            project_id=project_id,
            source_revision_id=active_revision_id,
            revision_number=active[1],
            is_new_revision=False,
            supersedes_revision_id=None,
            path=media,
            fingerprint=relocated.fingerprint,
            video_stream_ids=stream_ids,
            previous_current_path=relocated.previous_current_path,
        )

    if include_full_sha256 and fingerprint.full_sha256 is None:
        fingerprint = fingerprint_file(media, include_full_sha256=True)
        if not _same_file_snapshot(before, _file_snapshot(media)):
            raise SourceChangedError("Source media changed while computing full SHA-256")

    duration_num: int | None = None
    duration_den: int | None = None
    if media_info.duration is not None and media_info.duration > 0:
        duration = Fraction(media_info.duration)
        duration_num, duration_den = duration.numerator, duration.denominator

    source_revision_id = str(uuid.uuid4())
    location_id = str(uuid.uuid4())
    stream_ids = tuple(str(uuid.uuid4()) for _ in media_info.video_streams)
    verified_at = datetime.now(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")

    with _write_scope(connection):
        current_project = connection.execute(
            "SELECT active_source_revision_id FROM project WHERE project_id=?",
            (project_id,),
        ).fetchone()
        if current_project is None or current_project[0] != active_revision_id:
            raise ProjectCreationError("active source revision changed while registering new media")
        max_revision = connection.execute(
            "SELECT COALESCE(MAX(revision_number),0) FROM source_media_revision WHERE project_id=?",
            (project_id,),
        ).fetchone()[0]
        revision_number = max_revision + 1

        if active_revision_id is not None:
            connection.execute(
                """UPDATE source_media_location SET is_current=0
                   WHERE source_revision_id=? AND path=? AND is_current=1""",
                (active_revision_id, str(media)),
            )

        connection.execute(
            """INSERT INTO source_media_revision(
                   source_revision_id,project_id,revision_number,original_path,file_size,
                   sampled_fingerprint,fingerprint_algorithm,full_sha256,
                   duration_num,duration_den,verification_status,supersedes_revision_id
               ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                source_revision_id,
                project_id,
                revision_number,
                str(media),
                fingerprint.file_size,
                fingerprint.sampled_sha256,
                fingerprint.algorithm,
                fingerprint.full_sha256,
                duration_num,
                duration_den,
                "verified",
                active_revision_id,
            ),
        )
        connection.execute(
            """INSERT INTO source_media_location(
                   location_id,source_revision_id,path,is_current,verified_at
               ) VALUES (?,?,?,?,?)""",
            (location_id, source_revision_id, str(media), 1, verified_at),
        )
        for stream_id, stream in zip(stream_ids, media_info.video_streams, strict=True):
            time_base_num, time_base_den = _fraction_pair(
                stream.time_base, f"video stream {stream.index} time base"
            )
            frame_rate = (
                stream.frame_rate
                if stream.frame_rate is not None and stream.frame_rate.numerator > 0
                else None
            )
            rate_num, rate_den = _fraction_pair(frame_rate, "average frame rate")
            connection.execute(
                """INSERT INTO video_stream(
                       stream_id,source_revision_id,stream_index,codec_name,width,height,
                       time_base_num,time_base_den,avg_rate_num,avg_rate_den,color_metadata_json
                   ) VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    stream_id,
                    source_revision_id,
                    stream.index,
                    stream.codec,
                    stream.width,
                    stream.height,
                    time_base_num,
                    time_base_den,
                    rate_num,
                    rate_den,
                    _stream_metadata(stream),
                ),
            )
        connection.execute(
            """UPDATE project SET active_source_revision_id=?
               WHERE project_id=?""",
            (source_revision_id, project_id),
        )
        if not _same_file_snapshot(before, _file_snapshot(media)):
            raise SourceChangedError("Source media changed before new revision committed")

    return SourceRegistrationResult(
        project_id=project_id,
        source_revision_id=source_revision_id,
        revision_number=revision_number,
        is_new_revision=True,
        supersedes_revision_id=active_revision_id,
        path=media,
        fingerprint=fingerprint,
        video_stream_ids=stream_ids,
    )
