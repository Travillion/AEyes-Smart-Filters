"""Exercise the real probe and decoder together on generated local media."""

import os
import shutil
import sqlite3
import subprocess
from contextlib import closing
from decimal import Decimal
from fractions import Fraction

import pytest

from aeyes.project.creation import create_project_database
from aeyes.project.database import connect_database
from aeyes.project.source import relocate_source_location
from aeyes.project.verification import verify_database
from aeyes.video.sampler import iter_scheduled_frame_metadata
from aeyes.video.sampling import ExplicitTimestampPolicy
from aeyes.video.timestamps import TimeRange


def test_probe_relocate_and_reopen_exact_frame_on_special_paths(tmp_path):
    av = pytest.importorskip("av")
    if not (shutil.which("ffmpeg") and shutil.which("ffprobe")):
        pytest.skip("FFmpeg and FFprobe are required for the generated-media test")
    folder = tmp_path / "Média #100%"
    folder.mkdir()
    movie = folder / "generated.mkv"
    subprocess.run(
        [
            "ffmpeg",
            "-nostdin",
            "-v",
            "error",
            "-n",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=64x48:rate=24000/1001",
            "-frames:v",
            "4",
            "-c:v",
            "ffv1",
            str(movie),
        ],
        check=True,
        timeout=60,
    )
    database = folder / "project #100%.aeyes"
    result = create_project_database(database, movie, name="Fixture", include_full_sha256=True)
    moved = folder / "relocated.mkv"
    movie.rename(moved)
    with av.open(str(moved)) as container:
        frame = list(container.decode(video=0))[1]
        decoded_time = frame.pts * frame.time_base

    with closing(connect_database(database)) as db:
        relocate_source_location(db, moved)
        stream = db.execute("SELECT * FROM video_stream").fetchone()
        assert decoded_time == frame.pts * Fraction(
            stream["time_base_num"], stream["time_base_den"]
        )
        source = result.source_revision_id
        with db:
            db.execute(
                "INSERT INTO canonical_frame VALUES ('decoded',?,?,?,?)",
                (result.project_id, source, stream["stream_id"], frame.pts),
            )
            db.executemany(
                """INSERT INTO frame_acquisition(
                       acquisition_id,frame_id,source_revision_id,status,actual_pts,
                       requested_time_num,requested_time_den
                   ) VALUES (?,'decoded',?,'acquired',?,?,?)""",
                [
                    ("sample-24", source, frame.pts, 1001, 24000),
                    ("sample-30", source, frame.pts, 1, 30),
                ],
            )
        assert verify_database(db).ok
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []

    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as reader:
        assert reader.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        assert reader.execute("SELECT count(*) FROM source_media_revision").fetchone() == (1,)
        assert reader.execute(
            "SELECT path FROM source_media_location WHERE is_current=1"
        ).fetchone() == (str(moved.resolve()),)
        assert reader.execute("SELECT count(*) FROM frame_acquisition").fetchone() == (2,)
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            reader.execute("DELETE FROM project")


@pytest.mark.skipif(os.name != "nt", reason="Windows handle sharing")
def test_windows_exclusive_cleanup_handle_and_native_identity(tmp_path):

    from aeyes.project.windows_staging import open_cleanup_payload, open_payload

    payload = tmp_path / "payload.tmp"
    payload.write_bytes(b"retained")
    with open_cleanup_payload(tmp_path) as handle:
        identity = os.fstat(handle.fileno())
        assert identity.st_ino and tmp_path.stat().st_ino
        with pytest.raises(OSError) as denied:
            open_payload(payload, create=False)
        assert denied.value.winerror == 32
    assert os.path.samestat(identity, payload.stat())
    assert payload.read_bytes() == b"retained"


def test_multistream_irregular_pts_and_origin(tmp_path):
    av = pytest.importorskip("av")
    if not (shutil.which("ffmpeg") and shutil.which("ffprobe")):
        pytest.skip("requires media tools")
    movie = tmp_path / "two streams.mkv"
    subprocess.run(
        [
            "ffmpeg",
            "-nostdin",
            "-v",
            "error",
            "-n",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=64x48:rate=10:duration=0.4",
            "-map",
            "0:v",
            "-map",
            "0:v",
            "-filter:v:0",
            "setpts=PTS+10+gte(N\\,2)",
            "-fps_mode",
            "passthrough",
            "-c:v",
            "ffv1",
            str(movie),
        ],
        check=True,
        timeout=60,
    )
    database = tmp_path / "two.aeyes"
    create_project_database(database, movie, name="two")
    with closing(connect_database(database)) as db:
        rows = db.execute("SELECT * FROM video_stream ORDER BY stream_index").fetchall()
        assert len(rows) == 2 and rows[0]["stream_id"] != rows[1]["stream_id"]
        for index, row in enumerate(rows):
            with av.open(str(movie)) as container:
                frames = list(container.decode(video=index))
                base = Fraction(row["time_base_num"], row["time_base_den"])
                assert row["stream_index"] == index
                assert all(frame.time_base == base for frame in frames)
                ticks = [10, 11, 13, 14] if index == 0 else [0, 1, 2, 3]
                assert [frame.pts * base for frame in frames] == [Fraction(t, 10) for t in ticks]
        assert verify_database(db).ok


def test_distinct_decoded_images_at_repeated_pts_cannot_share_canonical_identity(tmp_path):
    av = pytest.importorskip("av")
    if not (shutil.which("ffmpeg") and shutil.which("ffprobe")):
        pytest.skip("requires media tools")
    movie = tmp_path / "repeated pts.mkv"
    subprocess.run(
        [
            "ffmpeg", "-nostdin", "-v", "error", "-n",
            "-f", "lavfi", "-i", "testsrc2=size=64x64:rate=10",
            "-frames:v", "4", "-vf", "setpts=floor(N/2)",
            "-fps_mode", "passthrough", "-c:v", "ffv1", str(movie),
        ],
        check=True,
        timeout=60,
    )
    with av.open(str(movie)) as container:
        decoded = list(container.decode(video=0))
    requested = [Decimal("0.01"), Decimal("0.02")]
    schedule = ExplicitTimestampPolicy(requested).build_schedule(TimeRange(Decimal(0), Decimal(1)))
    first, second = iter_scheduled_frame_metadata(movie, schedule, decoder="software")
    assert [first.requested_timestamp, second.requested_timestamp] == requested
    assert first.pts == second.pts == decoded[2].pts == decoded[3].pts
    assert first.time_base == second.time_base
    assert decoded[2].to_ndarray().tobytes() != decoded[3].to_ndarray().tobytes()

    database = tmp_path / "repeated.aeyes"
    create_project_database(database, movie, name="repeated")
    with closing(connect_database(database)) as db:
        stream = db.execute(
            "SELECT project_id, source_revision_id, stream_id FROM video_stream "
            "JOIN source_media_revision USING(source_revision_id)"
        ).fetchone()
        params = (*stream, first.pts)
        db.execute("INSERT INTO canonical_frame VALUES ('first',?,?,?,?)", params)
        with pytest.raises(sqlite3.IntegrityError, match="UNIQUE"):
            db.execute("INSERT INTO canonical_frame VALUES ('second',?,?,?,?)", params)
