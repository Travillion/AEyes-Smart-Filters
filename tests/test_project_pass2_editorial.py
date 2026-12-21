"""Exercise the opt-in exact editorial path through persistence and export."""
import json
import shutil
import sqlite3
import subprocess
from contextlib import closing
from fractions import Fraction

import pytest

from aeyes.project import (
    build_pass2_cut_interval_export,
    connect_database,
    create_project_database,
    initialize_database,
    verify_database,
)
from aeyes.project.pass2_editorial import (
    AmbiguousPass2Error,
    ResolvedBoundary,
    export_pass2_editorial_result,
    record_pass2_editorial_result,
)
from aeyes.project.pass2_evidence import (
    _end_of_stream,
    _read_decode,
    _store_decode,
    install_pass2_editorial_schema,
    observe_pass2_decode,
    retain_ambiguous_pass2_evidence,
)
from tests.test_project_database import _completed_export_run, _insert_pass2_fixture

REQUESTED = (Fraction(19, 10000), Fraction(203, 10000))


def _decode(db, pts, **extra):
    return _store_decode(db, "v", {
        "pts": pts,
        "time_base": [1, 1000],
        "source_sampled_sha256": None,
        "source_full_sha256": None,
        "stream_start": None,
        "stream_duration": None,
        "last_frame_duration": None,
        **extra,
    })


def _builder(db, frames):
    initialize_database(db)
    _insert_pass2_fixture(db, frames=[(str(i), pts, decision)
                                      for i, (pts, decision) in enumerate(frames)])
    install_pass2_editorial_schema(db)


@pytest.mark.parametrize(("frames", "decoded", "expected", "cut"), [
    ([(0, "KEEP"), (13, "CUT"), (73, "KEEP")],
     [0, 4, 13, 59, 73, 140], [(4, 73)], [4, 13, 59]),
    ([(13, "CUT"), (73, "KEEP")],
     [0, 4, 13, 59, 73, 140], [(13, 73)], [13, 59]),
    ([(4, "KEEP"), (13, "CUT"), (59, "CUT")],
     [0, 4, 13, 59, 73, 140], [(13, 73)], [13, 59]),
    ([(13, "CUT"), (59, "CUT")],
     [0, 4, 13, 59, 73, 140], [(13, 73)], [13, 59]),
    ([(0, "KEEP"), (13, "CUT"), (59, "KEEP"), (73, "CUT"), (140, "KEEP")],
     [0, 4, 13, 59, 64, 73, 84, 140], [(4, 59), (64, 140)], [4, 13, 64, 73, 84]),
    ([(0, "KEEP"), (13, "KEEP")], [0, 4, 13], [], []),
    ([(4, "CUT")], [0, 4, 13], [(4, 13)], [4]),
])
def test_exact_decoded_fallback_intervals(frames, decoded, expected, cut):
    with closing(sqlite3.connect(":memory:")) as db:
        _builder(db, frames)
        decode = _decode(db, decoded)
        result = record_pass2_editorial_result(db, "bb", decode, REQUESTED)
        assert record_pass2_editorial_result(db, "bb", decode, REQUESTED) == result
        exported = json.loads(export_pass2_editorial_result(db, result))
        assert exported["requested_scene_range"] == [[19, 10000], [203, 10000]]
        assert exported["time_base"] == [1, 1000]
        intervals = exported["intervals"]
        assert [(i["start_pts"], i["end_pts"]) for i in intervals] == expected
        assert [t for t in decoded if any(a <= t < b for a, b in expected)] == cut
        assert all((pts in cut) == (decision == "CUT") for pts, decision in frames)
        for interval in intervals:
            for side in ("start", "end"):
                boundary = interval[f"{side}_boundary"]
                ref = boundary["keep_frame_id"] or boundary["cut_frame_id"]
                assert boundary["fallback_reference_frame_id"] == ref
                assert boundary["selected_pts"] == frames[int(ref)][0]
                assert decoded[boundary["executable_occurrence"]] == boundary["executable_pts"]
        assert verify_database(db).ok


@pytest.mark.parametrize("stream_duration", [None, 71, 72])
def test_exclusive_eos_requires_agreement_with_last_frame_duration(stream_duration):
    with closing(sqlite3.connect(":memory:")) as db:
        _builder(db, [(11, "CUT"), (70, "CUT")])
        decode = _decode(db, [10, 11, 70], stream_start=10, stream_duration=stream_duration,
                         last_frame_duration=11)
        if stream_duration != 71:
            with pytest.raises(ValueError, match="verified end-of-stream"):
                record_pass2_editorial_result(db, "bb", decode, REQUESTED)
            assert db.execute("SELECT count(*) FROM pass2_editorial_result").fetchone() == (0,)
        else:
            result = record_pass2_editorial_result(db, "bb", decode, REQUESTED)
            [interval] = json.loads(export_pass2_editorial_result(db, result))["intervals"]
            assert (interval["start_pts"], interval["end_pts"]) == (11, 81)
            assert interval["end_boundary"]["executable_kind"] == "end_of_stream"
            assert interval["end_boundary"]["executable_occurrence"] is None


def test_detector_and_vision_results_respect_finalized_frame_brackets():
    with closing(sqlite3.connect(":memory:")) as db:
        _builder(db, [(0, "KEEP"), (13, "CUT"), (35, "KEEP")])
        decode = _decode(db, [0, 4, 13, 28, 35])
        selection = (
            ResolvedBoundary("scdet", 4, '{"detector":"scdet"}'),
            ResolvedBoundary("vision", 28, ' original vision response\n'),
        )
        result = record_pass2_editorial_result(db, "bb", decode, REQUESTED, selections=[selection])
        exported = json.loads(export_pass2_editorial_result(db, result))
        [interval] = exported["intervals"]
        assert interval["start_pts"] == 4 and interval["end_pts"] == 28
        assert interval["start_boundary"]["fallback_reference_frame_id"] is None
        assert exported["selections"][0][1]["evidence"] == selection[1].evidence
        for side, pts in [(0, 0), (0, 28), (1, 13), (1, 36)]:
            bad = list(selection)
            bad[side] = ResolvedBoundary("scdet", pts, "detector candidate")
            with pytest.raises(ValueError, match="bracket"):
                record_pass2_editorial_result(db, "bb", decode, REQUESTED, selections=[bad])
        with pytest.raises(ValueError, match="absent"):
            record_pass2_editorial_result(
                db, "bb", decode, REQUESTED, selections=[(ResolvedBoundary("scdet", 3, "x"), None)]
            )


@pytest.mark.parametrize("repeat", [0, 4, 13, 28, 35])
def test_duplicate_pts_block_execution_and_keep_original_evidence(repeat):
    with closing(sqlite3.connect(":memory:")) as db:
        _builder(db, [(0, "KEEP"), (13, "CUT"), (35, "KEEP")])
        # A later observation can invalidate eligibility without rewriting a result.
        clean = _decode(db, [0, 4, 13, 28, 35])
        result = record_pass2_editorial_result(db, "bb", clean, REQUESTED)
        before = export_pass2_editorial_result(db, result)
        original = db.execute("SELECT * FROM frame_acquisition ORDER BY acquisition_id").fetchall()
        decoded = sorted([0, 4, 13, 28, 35, repeat])
        ambiguous = _decode(db, decoded)
        ordinal = decoded.index(repeat)
        for offset in (0, 1):
            retain_ambiguous_pass2_evidence(
                db, f"e{offset}", ambiguous, repeat, occurrence=ordinal + offset,
                acquisition=f'{{"request":{offset}}}\n'.encode(),
                submission=f' {"F001" if offset == 0 else "F002"} \n'.encode(),
                model=b' { "verdict": true }\r\n',
            )
        retain_ambiguous_pass2_evidence(db, "unattributed", ambiguous, repeat, model=b'invalid \xff')
        with pytest.raises(ValueError, match="occurrence"):
            retain_ambiguous_pass2_evidence(db, "mismatched", ambiguous, repeat,
                                            occurrence=99, model=b'evidence')
        assert db.execute(
            "SELECT occurrence,submission,model FROM pass2_ambiguous_evidence ORDER BY evidence_id"
        ).fetchall() == [
            (ordinal, b" F001 \n", b' { "verdict": true }\r\n'),
            (ordinal + 1, b" F002 \n", b' { "verdict": true }\r\n'),
            (None, None, b'invalid \xff'),
        ]
        with pytest.raises(sqlite3.IntegrityError, match="ambiguous"):
            db.execute("INSERT INTO canonical_frame VALUES ('new','p','s','v',?)", (repeat,))
        if repeat in (0, 13, 35):
            with pytest.raises(sqlite3.IntegrityError, match="ambiguous"):
                db.execute("""
                    INSERT INTO frame_acquisition(acquisition_id,frame_id,source_revision_id,status,actual_pts)
                    VALUES ('new',?,'s','acquired',?)
                    """, (str([0, 13, 35].index(repeat)), repeat))
        with pytest.raises(AmbiguousPass2Error):
            record_pass2_editorial_result(db, "bb", ambiguous, REQUESTED)
        with pytest.raises(AmbiguousPass2Error):
            export_pass2_editorial_result(db, result)
        assert any(f.code == "PASS2_EDITORIAL_AMBIGUOUS_PTS" for f in verify_database(db).findings)
        assert json.loads(before)["intervals"] == json.loads(db.execute(
            "SELECT result_json FROM pass2_editorial_result WHERE result_id=?", (result,)
        ).fetchone()[0])["intervals"]
        assert db.execute("SELECT * FROM frame_acquisition ORDER BY acquisition_id").fetchall() == original
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            db.execute("DELETE FROM pass2_ambiguous_evidence")


def test_historical_export_stays_byte_identical_after_opt_in():
    db, pin = _completed_export_run(end_method="block_builder_fallback")
    with closing(db):
        before = build_pass2_cut_interval_export(db, "p2", pin)
        rows = db.execute("SELECT * FROM pass2_boundary_result").fetchall()
        install_pass2_editorial_schema(db)
        decode = _decode(db, [-1, 0, 1])
        result = record_pass2_editorial_result(db, "bb", decode, REQUESTED)
        assert json.loads(export_pass2_editorial_result(db, result))["intervals"][0]["end_pts"] == 1
        assert db.execute("SELECT * FROM pass2_boundary_result").fetchall() == rows
        assert build_pass2_cut_interval_export(db, "p2", pin) == before


@pytest.mark.parametrize("mode", ["irregular", "repeated", "eos"])
def test_observe_generated_sequential_decode(tmp_path, mode):
    if not (shutil.which("ffmpeg") and shutil.which("ffprobe")):
        pytest.skip("requires FFmpeg and FFprobe")
    repeated = mode == "repeated"
    movie = tmp_path / ("repeated.mkv" if repeated else "irregular.mp4")
    filters = {"irregular": "setpts=N*N", "repeated": "setpts=floor(N/2)", "eos": "null"}
    editlist = [] if repeated else ["-use_editlist", "0"]
    subprocess.run([
        "ffmpeg", "-nostdin", "-v", "error", "-n",
        "-f", "lavfi", "-i", "testsrc2=size=64x64:rate=10",
        "-frames:v", "4", "-vf", filters[mode],
        "-fps_mode", "passthrough", "-c:v", "ffv1" if repeated else "mpeg4", *editlist, str(movie),
    ], check=True, timeout=60)
    path = tmp_path / "editorial.aeyes"
    create_project_database(path, movie, name="editorial")
    with closing(connect_database(path)) as db:
        install_pass2_editorial_schema(db)
        stream_id, = db.execute("SELECT stream_id FROM video_stream").fetchone()
        decode = observe_pass2_decode(db, stream_id, movie)
        assert observe_pass2_decode(db, stream_id, movie) == decode
        _, evidence = _read_decode(db, decode)
        ffprobe = json.loads(subprocess.check_output([
            "ffprobe", "-v", "error", "-select_streams", "v:0", "-show_frames",
            "-show_entries", "frame=pts,pkt_pos", "-of", "json", str(movie),
        ], timeout=60))["frames"]
        assert evidence["pts"] == [int(frame["pts"]) for frame in ffprobe]
        base = Fraction(*evidence["time_base"])
        if repeated:
            assert [pts * base for pts in evidence["pts"]] == [0, 0, Fraction(1, 10), Fraction(1, 10)]
            assert db.execute("SELECT count(*) FROM pass2_ambiguous_pts").fetchone()[0] == 2
        elif mode == "irregular":
            assert [pts * base for pts in evidence["pts"]] == [0, Fraction(1, 10), Fraction(4, 10),
                                                               Fraction(9, 10)]
        else:
            assert _end_of_stream(evidence) * base == Fraction(4, 10)
        assert verify_database(db).ok


def test_verifier_checks_stored_interval_projection():
    with closing(sqlite3.connect(":memory:")) as db:
        _builder(db, [(0, "KEEP"), (13, "CUT"), (35, "KEEP")])
        decode = _decode(db, [0, 4, 13, 35])
        result = record_pass2_editorial_result(db, "bb", decode, REQUESTED)
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            db.execute("UPDATE pass2_editorial_result SET result_json='{}'")
        forged = json.loads(export_pass2_editorial_result(db, result))
        del forged["result_id"]
        forged["intervals"][0]["start_pts"] = 0
        db.execute("INSERT INTO pass2_editorial_result VALUES ('forged','bb',?,?)",
                   (decode, json.dumps(forged)))
        with pytest.raises(ValueError, match="differs"):
            export_pass2_editorial_result(db, "forged")
        assert any(f.code == "PASS2_EDITORIAL_RESULT_INVALID" for f in verify_database(db).findings)


def test_original_database_requires_explicit_opt_in(tmp_path):
    path = tmp_path / "original.aeyes"
    with closing(connect_database(path)) as db:
        initialize_database(db)
        _insert_pass2_fixture(db)
        db.commit()
    before = path.read_bytes()
    with closing(connect_database(path)) as db:
        assert verify_database(db).ok
        with pytest.raises(ValueError, match="explicitly installed"):
            record_pass2_editorial_result(db, "bb", "unknown", REQUESTED)
    assert path.read_bytes() == before
