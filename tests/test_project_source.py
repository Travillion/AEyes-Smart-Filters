from __future__ import annotations

from decimal import Decimal
from fractions import Fraction

import pytest

from aeyes.project import (
    create_project_database,
    register_source_media,
    relocate_source_location,
    verify_database,
)
from aeyes.project.database import connect_database
from aeyes.project.source import SourceIdentityMismatchError
from aeyes.video.probe import MediaInfo, VideoStreamInfo


def _create_initial_project(tmp_path, monkeypatch, *, full_hash=False):
    media = tmp_path / "Original.mkv"
    media.write_bytes(b"same source bytes" * 100)
    stream = VideoStreamInfo(
        index=0,
        codec="h264",
        width=1920,
        height=1080,
        frame_rate=Fraction(24, 1),
        nominal_frame_rate=Fraction(24, 1),
        pixel_format="yuv420p",
        color_transfer="bt709",
        color_primaries="bt709",
        color_space="bt709",
        bits_per_raw_sample=8,
        time_base=Fraction(1, 1000),
    )
    info = MediaInfo(
        path=media,
        duration=Decimal(60),
        format_name="matroska",
        size_bytes=media.stat().st_size,
        bit_rate=None,
        video_streams=(stream,),
        audio_streams=(),
    )
    monkeypatch.setattr(
        "aeyes.project.creation.probe_media",
        lambda path, ffprobe_path=None: info,
    )
    database = tmp_path / "Original.aeyes"
    result = create_project_database(
        database, media, include_full_sha256=full_hash
    )
    return database, media, result


def test_relocation_preserves_source_revision_and_keeps_location_history(tmp_path, monkeypatch):
    database, original, created = _create_initial_project(tmp_path, monkeypatch)
    relocated = tmp_path / "new-drive" / "Original.mkv"
    relocated.parent.mkdir()
    original.rename(relocated)

    connection = connect_database(database)
    try:
        result = relocate_source_location(connection, relocated)
        assert result.source_revision_id == created.source_revision_id
        assert result.previous_current_path == str(original.resolve())
        assert result.path == relocated.resolve()

        locations = connection.execute(
            """SELECT path,is_current,verified_at FROM source_media_location
               WHERE source_revision_id=? ORDER BY path""",
            (created.source_revision_id,),
        ).fetchall()
        assert len(locations) == 2
        by_path = {row["path"]: row for row in locations}
        assert by_path[str(original.resolve())]["is_current"] == 0
        assert by_path[str(relocated.resolve())]["is_current"] == 1
        assert by_path[str(relocated.resolve())]["verified_at"]
        assert verify_database(connection).ok
    finally:
        connection.close()


def test_relocation_rejects_different_media_without_changing_current_location(tmp_path, monkeypatch):
    database, original, created = _create_initial_project(tmp_path, monkeypatch)
    different = tmp_path / "different.mkv"
    different.write_bytes(b"different source bytes" * 100)

    connection = connect_database(database)
    try:
        with pytest.raises(SourceIdentityMismatchError, match="does not match"):
            relocate_source_location(connection, different)
        current = connection.execute(
            """SELECT path FROM source_media_location
               WHERE source_revision_id=? AND is_current=1""",
            (created.source_revision_id,),
        ).fetchone()[0]
        assert current == str(original.resolve())
        assert connection.execute(
            "SELECT count(*) FROM source_media_location WHERE source_revision_id=?",
            (created.source_revision_id,),
        ).fetchone()[0] == 1
    finally:
        connection.close()


def test_relocation_preserves_caller_transaction(tmp_path, monkeypatch):
    database, original, created = _create_initial_project(tmp_path, monkeypatch)
    relocated = tmp_path / "relocated.mkv"
    original.rename(relocated)

    connection = connect_database(database)
    try:
        connection.execute("BEGIN")
        result = relocate_source_location(connection, relocated)
        assert result.source_revision_id == created.source_revision_id
        assert connection.in_transaction
        connection.rollback()
        assert connection.execute(
            "SELECT count(*) FROM source_media_location WHERE source_revision_id=?",
            (created.source_revision_id,),
        ).fetchone()[0] == 1
    finally:
        connection.close()


def test_relocation_rechecks_stored_full_sha256(tmp_path, monkeypatch):
    database, original, _created = _create_initial_project(
        tmp_path, monkeypatch, full_hash=True
    )
    candidate = tmp_path / "candidate.mkv"
    candidate.write_bytes(original.read_bytes())

    import aeyes.project.source as source_module

    real_fingerprint = source_module.fingerprint_file

    def altered_full_digest(path, *, include_full_sha256=False):
        fingerprint = real_fingerprint(path, include_full_sha256=include_full_sha256)
        if include_full_sha256:
            return type(fingerprint)(
                file_size=fingerprint.file_size,
                sampled_sha256=fingerprint.sampled_sha256,
                algorithm=fingerprint.algorithm,
                sample_offsets=fingerprint.sample_offsets,
                sample_block_size=fingerprint.sample_block_size,
                full_sha256="0" * 64,
            )
        return fingerprint

    monkeypatch.setattr(source_module, "fingerprint_file", altered_full_digest)
    connection = connect_database(database)
    try:
        with pytest.raises(SourceIdentityMismatchError, match="full SHA-256"):
            relocate_source_location(connection, candidate)
    finally:
        connection.close()


def test_source_registration_relocates_when_active_fingerprint_matches(tmp_path, monkeypatch):
    database, original, created = _create_initial_project(tmp_path, monkeypatch)
    relocated = tmp_path / "external" / "Original.mkv"
    relocated.parent.mkdir()
    original.rename(relocated)

    connection = connect_database(database)
    try:
        result = register_source_media(connection, relocated)
        assert not result.is_new_revision
        assert result.source_revision_id == created.source_revision_id
        assert result.revision_number == 1
        assert result.previous_current_path == str(original.resolve())
        assert connection.execute(
            "SELECT count(*) FROM source_media_revision"
        ).fetchone()[0] == 1
        assert verify_database(connection).ok
    finally:
        connection.close()


def test_source_registration_creates_new_revision_for_changed_encode(tmp_path, monkeypatch):
    database, original, created = _create_initial_project(
        tmp_path, monkeypatch, full_hash=True
    )
    original.write_bytes(b"a different encode with new content" * 100)
    stream = VideoStreamInfo(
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
    )
    info = MediaInfo(
        path=original,
        duration=Decimal(65),
        format_name="matroska",
        size_bytes=original.stat().st_size,
        bit_rate=None,
        video_streams=(stream,),
        audio_streams=(),
    )
    monkeypatch.setattr(
        "aeyes.project.creation.probe_media",
        lambda path, ffprobe_path=None: info,
    )

    connection = connect_database(database)
    try:
        result = register_source_media(connection, original)
        assert result.is_new_revision
        assert result.revision_number == 2
        assert result.supersedes_revision_id == created.source_revision_id
        assert result.source_revision_id != created.source_revision_id

        project = connection.execute(
            "SELECT active_source_revision_id FROM project WHERE project_id=?",
            (result.project_id,),
        ).fetchone()
        assert project[0] == result.source_revision_id

        old_location = connection.execute(
            """SELECT is_current FROM source_media_location
               WHERE source_revision_id=?""",
            (created.source_revision_id,),
        ).fetchone()
        assert old_location[0] == 0

        new_source = connection.execute(
            """SELECT revision_number,supersedes_revision_id,full_sha256
               FROM source_media_revision WHERE source_revision_id=?""",
            (result.source_revision_id,),
        ).fetchone()
        assert new_source["revision_number"] == 2
        assert new_source["supersedes_revision_id"] == created.source_revision_id
        assert new_source["full_sha256"] == result.fingerprint.full_sha256
        assert verify_database(connection).ok
    finally:
        connection.close()


def test_relocation_rejects_unbound_fingerprint_and_changed_selection(tmp_path, monkeypatch):
    from aeyes.project import source

    database, media, initial = _create_initial_project(tmp_path, monkeypatch, full_hash=True)
    db = connect_database(database)
    candidate = tmp_path / "new.mkv"
    candidate.write_bytes(b"x" * media.stat().st_size)
    with pytest.raises(TypeError):
        relocate_source_location(db, candidate, _fingerprint=initial.fingerprint)
    with pytest.raises(SourceIdentityMismatchError):
        relocate_source_location(db, candidate)
    candidate.write_bytes(media.read_bytes())
    observe = source.fingerprint_file

    def change(*args, **kwargs):
        result = observe(*args, **kwargs)
        db.execute("UPDATE project SET active_source_revision_id=NULL")
        return result

    monkeypatch.setattr(source, "fingerprint_file", change)
    with pytest.raises(SourceIdentityMismatchError, match="Active source changed"):
        relocate_source_location(db, candidate)
    db.rollback()
    assert db.execute("SELECT path FROM source_media_location WHERE is_current=1").fetchone()[0] == str(media)
    db.close()
