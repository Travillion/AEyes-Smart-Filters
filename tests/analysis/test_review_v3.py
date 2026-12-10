import json
import threading
import urllib.error
import urllib.request
from decimal import Decimal
from fractions import Fraction
from types import SimpleNamespace

import numpy as np
import pytest

from aeyes.analysis.artifacts import MovieIdentity, ProcessingMetadata
from aeyes.analysis.ollama_pass1_v3 import Pass1V3AnalyzerResult
from aeyes.analysis.pass1_manifest_v3 import build_pass1_input_manifest
from aeyes.analysis.pass1_v3_movie_orchestrator import run_pass1_v3_movie
from aeyes.analysis.pass1_v3_window_processor import Pass1V3WindowProcessor
from aeyes.analysis.review import (
    load_review_decisions,
    load_review_session,
    rebuild_review_evidence,
    save_review_decision,
)
from aeyes.analysis.review_server import create_review_server
from aeyes.analysis.selection_planner import SelectionRate, SelectionSchedule
from aeyes.analysis.window_budget import derive_pass1_window_plan
from aeyes.analysis.windows import AnalysisWindow
from aeyes.video.sampler import SampledFrame
from aeyes.video.timestamps import TimeRange


def _processing():
    return ProcessingMetadata(
        stage="pass1",
        created_at="2026-12-09T12:00:00Z",
        model_id="test-v3-model",
        prompt_version="pass1-assessment-v3",
        response_schema_version="pass1-assessment-v3",
        sampling={"selection_rate": "1:1", "decoder": "software"},
        preprocessing_version="ffmpeg-normalization-v1",
        algorithm_version="pass1-v3",
    )


class _Analyzer:
    def __init__(self, *, fail_on_calls=()):
        self.calls = 0
        self.fail_on_calls = set(fail_on_calls)

    def analyze(self, window: AnalysisWindow, *, primary_region_end: Decimal):
        self.calls += 1
        if self.calls in self.fail_on_calls:
            raise RuntimeError("simulated review integration interruption")
        manifest = build_pass1_input_manifest(
            window,
            primary_region_end=primary_region_end,
        )
        frame_assessments = [
            {
                "frame_id": frame_id,
                "category_assessments": [
                    {
                        "category": "nudity",
                        "assessment": "suspicious",
                        "reason": "Possible nudity in this frame.",
                    },
                    {
                        "category": "gore",
                        "assessment": "qualifying",
                        "reason": "Visible graphic injury detail.",
                    },
                ],
            }
            for frame_id in manifest.target_frame_ids
        ]
        return Pass1V3AnalyzerResult(
            raw_response=json.dumps({"frame_assessments": frame_assessments}),
            manifest=manifest,
        )


def _frame_loader(media_path, schedule, decoder):
    frames = []
    for index, target in enumerate(schedule.targets):
        timestamp = Decimal(target.numerator) / Decimal(target.denominator)
        frames.append(
            SampledFrame(
                index=index,
                requested_timestamp=timestamp,
                timestamp=timestamp,
                pts=int(timestamp * 1000),
                time_base=Fraction(1, 1000),
                width=2,
                height=2,
                image=np.zeros((2, 2, 3), dtype=np.uint8),
            )
        )
    return frames


def _run_context(tmp_path, *, analyzer):
    source = (tmp_path / "movie.mkv").resolve()
    source.write_bytes(b"local test movie bytes")
    stat = source.stat()
    movie = MovieIdentity(
        source_path=str(source),
        file_size_bytes=stat.st_size,
        modified_time_ns=stat.st_mtime_ns,
        duration_seconds=Decimal(25),
    )
    processing = _processing()
    schedule = SelectionSchedule(
        time_range=TimeRange(Decimal(0), Decimal(25)),
        rate=SelectionRate(frames=1, seconds=1),
    )
    plan = derive_pass1_window_plan(schedule)
    output = tmp_path / "run"
    processor = Pass1V3WindowProcessor(
        media_path=source,
        analyzer=analyzer,
        movie=movie,
        processing=processing,
        run_id="v3-review-integration-test",
        output_directory=output,
        decoder="software",
        frame_loader=_frame_loader,
    )
    return movie, processing, plan, output, processor


def _run_pass1(context, *, resume=False):
    movie, processing, plan, output, processor = context
    return run_pass1_v3_movie(
        processor=processor,
        plan=None if resume else plan,
        run_id=processor.run_id,
        movie=movie,
        processing=processing,
        output_directory=output,
        configuration={"decoder": "software"},
        resume=resume,
    )


def _request(server, path, *, token):
    request = urllib.request.Request(
        f"http://127.0.0.1:{server.server_port}{path}",
        headers={"X-AEyes-Token": token},
    )
    try:
        with urllib.request.urlopen(request) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()


def test_v3_review_items_are_category_scoped_and_decisions_are_persisted(tmp_path):
    analyzer = _Analyzer()
    context = _run_context(tmp_path, analyzer=analyzer)
    _run_pass1(context)

    session = load_review_session(context[3])
    assert session.run_status == "completed"
    assert session.completed_window_count == session.total_window_count
    assert session.items

    first_timestamp = session.items[0].timestamp
    same_frame = [item for item in session.items if item.timestamp == first_timestamp]
    assert {item.category for item in same_frame} == {"nudity", "gore"}
    assert len({item.observation_id for item in same_frame}) == 2
    assert same_frame[0].evidence_path == same_frame[1].evidence_path
    assert all(item.observation_id.startswith("v3:") for item in session.items)

    decision = save_review_decision(session, same_frame[0].observation_id, "keep")
    assert decision.outcome.value == "keep"
    assert load_review_decisions(session)[same_frame[0].observation_id] == decision


def test_v3_review_snapshot_rebuild_verifies_the_source_frame(tmp_path, monkeypatch):
    analyzer = _Analyzer()
    context = _run_context(tmp_path, analyzer=analyzer)
    _run_pass1(context)
    session = load_review_session(context[3])
    item = session.items[0]
    metadata = item.frame_metadata
    frame = SimpleNamespace(
        timestamp=item.timestamp,
        pts=metadata["pts"],
        time_base=Fraction(
            metadata["time_base_numerator"],
            metadata["time_base_denominator"],
        ),
        width=metadata["width"],
        height=metadata["height"],
        image=np.zeros((metadata["height"], metadata["width"], 3), dtype=np.uint8),
    )
    monkeypatch.setattr(
        "aeyes.analysis.review_v3.iter_frames_at_timestamps",
        lambda *args, **kwargs: iter((frame,)),
    )

    rebuilt = rebuild_review_evidence(session, item.observation_id)

    assert rebuilt.is_file()
    assert rebuilt.parent == context[3] / "review" / "evidence"


def test_review_server_refreshes_newly_completed_v3_windows(tmp_path):
    analyzer = _Analyzer(fail_on_calls={2})
    context = _run_context(tmp_path, analyzer=analyzer)
    with pytest.raises(RuntimeError, match="simulated review integration interruption"):
        _run_pass1(context)

    run_directory = context[3]
    initial_session = load_review_session(run_directory)
    assert initial_session.run_status == "failed"
    initial_count = len(initial_session.items)
    assert initial_count > 0

    server = create_review_server(initial_session, token="review-v3-test")
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        status, body = _request(server, "/api/session", token="review-v3-test")
        assert status == 200
        assert json.loads(body)["item_count"] == initial_count

        analyzer.fail_on_calls.clear()
        _run_pass1(context, resume=True)

        status, body = _request(server, "/api/session", token="review-v3-test")
        assert status == 200
        refreshed = json.loads(body)
        assert refreshed["run_status"] == "completed"
        assert refreshed["item_count"] > initial_count
        assert refreshed["completed_window_count"] == refreshed["total_window_count"]
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
