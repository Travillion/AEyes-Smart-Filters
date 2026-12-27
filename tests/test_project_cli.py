from __future__ import annotations

import json
import sqlite3

from aeyes.main import main
from aeyes.project import initialize_path


def test_project_verify_cli_emits_json_for_clean_database(tmp_path, capsys):
    database = tmp_path / "Movie project.aeyes"
    initialize_path(database)

    exit_code = main(["project", "verify", str(database), "--json"])

    output = json.loads(capsys.readouterr().out)
    assert exit_code == 0
    assert output["ok"] is True
    assert output["profile"] == "standard"
    assert output["database"] == str(database.resolve())


def test_project_verify_cli_returns_nonzero_for_invalid_database(tmp_path, capsys):
    database = tmp_path / "broken.aeyes"
    initialize_path(database)
    connection = sqlite3.connect(database)
    connection.execute("DROP TABLE schema_migration")
    connection.commit()
    connection.close()

    exit_code = main(["project", "verify", str(database), "--json"])

    output = json.loads(capsys.readouterr().out)
    assert exit_code == 1
    assert output["ok"] is False
    assert any(item["code"] == "SCHEMA_TABLE_MISSING" for item in output["findings"])


def test_project_verify_cli_does_not_create_missing_database(tmp_path, capsys):
    database = tmp_path / "missing.aeyes"

    exit_code = main(["project", "verify", str(database)])

    assert exit_code == 2
    assert not database.exists()
    assert "does not exist" in capsys.readouterr().err


def test_project_report_cli_emits_json_inventory(tmp_path, capsys):
    database = tmp_path / "Report Project.aeyes"
    initialize_path(database)
    connection = sqlite3.connect(database)
    connection.execute(
        "INSERT INTO project(project_id,format_version,name) VALUES ('p',1,'Alien')"
    )
    connection.commit()
    connection.close()

    exit_code = main(["project", "report", str(database), "--json"])

    output = json.loads(capsys.readouterr().out)
    assert exit_code == 0
    assert output["projects"][0]["name"] == "Alien"
    assert output["frames"]["canonical_frames"] == 0
    assert output["workflows"]["dsa_requests"] == {}


def test_project_report_cli_emits_human_summary(tmp_path, capsys):
    database = tmp_path / "report.aeyes"
    initialize_path(database)
    connection = sqlite3.connect(database)
    connection.execute(
        "INSERT INTO project(project_id,format_version,name) VALUES ('p',1,'Alien')"
    )
    connection.commit()
    connection.close()

    exit_code = main(["project", "report", str(database)])

    output = capsys.readouterr().out
    assert exit_code == 0
    assert "Project: Alien (p)" in output
    assert "Frames: 0 canonical frame(s)" in output
    assert "Artifacts: 0 total" in output


def test_project_create_cli_registers_source_and_reports_ids(tmp_path, monkeypatch, capsys):
    from decimal import Decimal
    from fractions import Fraction

    from aeyes.video.probe import MediaInfo, VideoStreamInfo

    media = tmp_path / "Alien.mkv"
    media.write_bytes(b"synthetic movie source")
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
        path=media,
        duration=Decimal("120.5"),
        format_name="matroska",
        size_bytes=media.stat().st_size,
        bit_rate=None,
        video_streams=(stream,),
        audio_streams=(),
    )
    monkeypatch.setattr("aeyes.project.creation.probe_media", lambda path, ffprobe_path=None: info)
    database = tmp_path / "Alien.aeyes"

    exit_code = main([
        "project", "create", str(database), "--source", str(media), "--name", "Alien"
    ])

    output = capsys.readouterr().out
    assert exit_code == 0
    assert database.is_file()
    assert "Created project database" in output
    assert "Video streams registered: 1" in output
    assert "Source fingerprint: sampled-sha256-v1" in output


def test_project_relocate_cli_preserves_source_revision(tmp_path, monkeypatch, capsys):
    from decimal import Decimal
    from fractions import Fraction

    from aeyes.video.probe import MediaInfo, VideoStreamInfo

    original = tmp_path / "Original.mkv"
    original.write_bytes(b"unchanged movie source" * 100)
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
        path=original,
        duration=Decimal(60),
        format_name="matroska",
        size_bytes=original.stat().st_size,
        bit_rate=None,
        video_streams=(stream,),
        audio_streams=(),
    )
    monkeypatch.setattr("aeyes.project.creation.probe_media", lambda path, ffprobe_path=None: info)
    database = tmp_path / "Original.aeyes"
    assert main(["project", "create", str(database), "--source", str(original)]) == 0
    capsys.readouterr()

    relocated = tmp_path / "new-drive" / "Original.mkv"
    relocated.parent.mkdir()
    original.rename(relocated)
    exit_code = main(["project", "relocate", str(database), "--source", str(relocated)])

    output = capsys.readouterr().out
    assert exit_code == 0
    assert "Source revision preserved" in output
    assert str(relocated.resolve()) in output
    assert "Previous location retained in history" in output


def test_project_add_source_cli_creates_revision_for_new_encode(tmp_path, monkeypatch, capsys):
    from decimal import Decimal
    from fractions import Fraction

    from aeyes.video.probe import MediaInfo, VideoStreamInfo

    media = tmp_path / "Alien.mkv"
    media.write_bytes(b"original encode" * 100)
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

    def probe_current_file(path, ffprobe_path=None):
        return MediaInfo(
            path=media,
            duration=Decimal(60),
            format_name="matroska",
            size_bytes=media.stat().st_size,
            bit_rate=None,
            video_streams=(stream,),
            audio_streams=(),
        )

    monkeypatch.setattr("aeyes.project.creation.probe_media", probe_current_file)
    database = tmp_path / "Alien.aeyes"
    assert main(["project", "create", str(database), "--source", str(media)]) == 0
    capsys.readouterr()

    media.write_bytes(b"new encode with different frames" * 100)
    exit_code = main(["project", "add-source", str(database), "--source", str(media)])

    output = capsys.readouterr().out
    assert exit_code == 0
    assert "Created source revision 2" in output
    assert "Supersedes source revision" in output
    connection = sqlite3.connect(database)
    try:
        assert connection.execute(
            "SELECT count(*) FROM source_media_revision"
        ).fetchone()[0] == 2
        assert connection.execute(
            "SELECT revision_number FROM source_media_revision ORDER BY revision_number DESC LIMIT 1"
        ).fetchone()[0] == 2
    finally:
        connection.close()
