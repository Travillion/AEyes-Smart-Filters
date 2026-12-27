from __future__ import annotations

import json
from decimal import Decimal
from fractions import Fraction
from pathlib import Path

import pytest

from aeyes.project import SourceChangedError, create_project_database, verify_database
from aeyes.project.creation import ProjectCreationError
from aeyes.project.database import connect_database
from aeyes.project.paths import asset_root_for_project
from aeyes.video.probe import MediaInfo, VideoStreamInfo


def _media_info(path: Path, *, video_streams=None, size_bytes=None):
    if video_streams is None:
        video_streams = (
            VideoStreamInfo(
                index=0,
                codec="hevc",
                width=3840,
                height=2160,
                frame_rate=Fraction(24000, 1001),
                nominal_frame_rate=Fraction(24000, 1001),
                pixel_format="yuv420p10le",
                color_transfer="smpte2084",
                color_primaries="bt2020",
                color_space="bt2020nc",
                bits_per_raw_sample=10,
                time_base=Fraction(1, 90_000),
                duration_ts=10_800_000,
                start_pts=0,
            ),
        )
    return MediaInfo(
        path=path,
        duration=Decimal("120.5"),
        format_name="matroska,webm",
        size_bytes=size_bytes if size_bytes is not None else path.stat().st_size,
        bit_rate=15_000_000,
        video_streams=tuple(video_streams),
        audio_streams=(),
    )


def test_create_project_registers_verified_source_and_video_stream(tmp_path, monkeypatch):
    media = tmp_path / "Alien.mkv"
    media.write_bytes(b"synthetic movie source" * 100)
    monkeypatch.setattr(
        "aeyes.project.creation.probe_media",
        lambda path, ffprobe_path=None: _media_info(Path(path)),
    )
    database = tmp_path / "Alien.aeyes"

    result = create_project_database(
        database, media, name="Alien", include_full_sha256=True
    )

    assert asset_root_for_project(database).is_dir()
    connection = connect_database(database)
    try:
        project = connection.execute(
            "SELECT name,active_source_revision_id FROM project WHERE project_id=?",
            (result.project_id,),
        ).fetchone()
        assert project["name"] == "Alien"
        assert project["active_source_revision_id"] == result.source_revision_id

        source = connection.execute(
            """SELECT original_path,file_size,sampled_fingerprint,full_sha256,
                      duration_num,duration_den,verification_status
               FROM source_media_revision WHERE source_revision_id=?""",
            (result.source_revision_id,),
        ).fetchone()
        assert source["original_path"] == str(media.resolve())
        assert source["file_size"] == media.stat().st_size
        assert source["sampled_fingerprint"] == result.fingerprint.sampled_sha256
        assert source["full_sha256"] == result.fingerprint.full_sha256
        assert (source["duration_num"], source["duration_den"]) == (241, 2)
        assert source["verification_status"] == "verified"

        location = connection.execute(
            "SELECT path,is_current,verified_at FROM source_media_location"
        ).fetchone()
        assert location["path"] == str(media.resolve())
        assert location["is_current"] == 1
        assert location["verified_at"]

        stream = connection.execute(
            "SELECT * FROM video_stream WHERE source_revision_id=?",
            (result.source_revision_id,),
        ).fetchone()
        assert stream["time_base_num"] == 1
        assert stream["time_base_den"] == 90_000
        assert stream["avg_rate_num"] == 24_000
        assert stream["avg_rate_den"] == 1001
        metadata = json.loads(stream["color_metadata_json"])
        assert metadata["is_hdr"] is True
        assert metadata["pixel_format"] == "yuv420p10le"

        report = verify_database(connection)
        assert report.ok
    finally:
        connection.close()


def test_project_creation_rejects_media_without_video_stream(tmp_path, monkeypatch):
    media = tmp_path / "audio-only.mkv"
    media.write_bytes(b"audio source")
    monkeypatch.setattr(
        "aeyes.project.creation.probe_media",
        lambda path, ffprobe_path=None: _media_info(
            Path(path), video_streams=()
        ),
    )
    database = tmp_path / "audio-only.aeyes"

    with pytest.raises(ProjectCreationError, match="does not contain a video stream"):
        create_project_database(database, media)
    assert not database.exists()


def test_project_creation_requires_stream_time_base(tmp_path, monkeypatch):
    media = tmp_path / "no-timebase.mkv"
    media.write_bytes(b"movie source")
    stream = VideoStreamInfo(
        index=0,
        codec="h264",
        width=1920,
        height=1080,
        frame_rate=None,
        nominal_frame_rate=None,
        pixel_format="yuv420p",
        color_transfer=None,
        color_primaries=None,
        color_space=None,
        bits_per_raw_sample=8,
        time_base=None,
    )
    monkeypatch.setattr(
        "aeyes.project.creation.probe_media",
        lambda path, ffprobe_path=None: _media_info(
            Path(path), video_streams=(stream,)
        ),
    )
    database = tmp_path / "no-timebase.aeyes"

    with pytest.raises(ProjectCreationError, match="valid time base"):
        create_project_database(database, media)
    assert not database.exists()


def test_project_creation_detects_source_changes_during_probe(tmp_path, monkeypatch):
    media = tmp_path / "changing.mkv"
    media.write_bytes(b"before")
    info = _media_info(media)

    def changing_probe(path, ffprobe_path=None):
        media.write_bytes(b"after source changed during probe")
        return info

    monkeypatch.setattr("aeyes.project.creation.probe_media", changing_probe)
    database = tmp_path / "changing.aeyes"

    with pytest.raises(SourceChangedError, match="changed while"):
        create_project_database(database, media)
    assert not database.exists()


def test_project_creation_refuses_to_overwrite_existing_database(tmp_path, monkeypatch):
    media = tmp_path / "movie.mkv"
    media.write_bytes(b"movie source")
    database = tmp_path / "existing.aeyes"
    database.write_bytes(b"keep this")
    monkeypatch.setattr(
        "aeyes.project.creation.probe_media",
        lambda path, ffprobe_path=None: pytest.fail("probe should not run"),
    )

    with pytest.raises(FileExistsError, match="Refusing to overwrite"):
        create_project_database(database, media)
    assert database.read_bytes() == b"keep this"



def test_project_asset_root_is_a_sibling_of_the_database(tmp_path):
    database = tmp_path / "Movie.aeyes"
    assert asset_root_for_project(database) == tmp_path / "Movie.assets"


def test_creation_failure_rolls_back_schema_and_can_retry(tmp_path, monkeypatch):
    from aeyes.project import creation

    media = tmp_path / "synthetic.mkv"
    media.write_bytes(b"test")
    path = tmp_path / "movie.aeyes"
    monkeypatch.setattr(creation, "probe_media", lambda *a, **kw: _media_info(media))
    original = creation._insert_revision

    def fail(*args):
        original(*args)
        raise RuntimeError("before commit")

    monkeypatch.setattr(creation, "_insert_revision", fail)
    with pytest.raises(RuntimeError, match="before commit"):
        create_project_database(path, media)
    db = connect_database(path)
    assert not db.execute("SELECT name FROM sqlite_master").fetchall()
    db.close()
    monkeypatch.setattr(creation, "_insert_revision", original)
    create_project_database(path, media)


def test_duplicate_and_unreported_indices_rejected_before_creation(tmp_path, monkeypatch):
    from dataclasses import replace

    media = tmp_path / "synthetic.mkv"
    media.write_bytes(b"test")
    path = tmp_path / "movie.aeyes"
    stream = _media_info(media).video_streams[0]
    for streams in ((stream, stream), (replace(stream, index_reported=False),)):
        info = _media_info(media, video_streams=streams)
        monkeypatch.setattr("aeyes.project.creation.probe_media", lambda *a, info=info, **kw: info)
        with pytest.raises(ProjectCreationError, match="explicit and unique"):
            create_project_database(path, media)
        assert not path.exists()


def _terminate_creation(database, media, after_commit):
    import os
    import sqlite3

    from aeyes.project import creation

    class Interrupted(sqlite3.Connection):
        def commit(self):
            if after_commit:
                super().commit()
            os._exit(79)

    def open_test_db(path):
        db = sqlite3.connect(path, factory=Interrupted)
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA recursive_triggers=ON")
        return db

    creation.connect_database = open_test_db
    creation.probe_media = lambda *args, **kw: _media_info(media)
    creation.create_project_database(database, media)


@pytest.mark.parametrize("after_commit", [False, True])
def test_creation_process_restart_has_no_partial_movie(tmp_path, after_commit):
    from multiprocessing import get_context

    database = tmp_path / "created.aeyes"
    media = tmp_path / "local.mkv"
    media.write_bytes(b"disposable")
    child = get_context("spawn").Process(target=_terminate_creation, args=(database, media, after_commit))
    child.start()
    child.join(timeout=30)
    assert child.exitcode == 79
    db = connect_database(database)
    try:
        assert db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        if after_commit:
            assert verify_database(db, profile="deep").movie_ready
        else:
            assert not db.execute("SELECT * FROM sqlite_master").fetchall()
    finally:
        db.close()
