import json
import threading
import urllib.error
import urllib.request
from dataclasses import replace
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
from aeyes.analysis.window_budget import derive_non_overlapping_pass1_window_plan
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
    plan = derive_non_overlapping_pass1_window_plan(schedule)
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


def _request(server, path, *, token, method="GET", body=None):
    data = json.dumps(body).encode() if body is not None else None
    headers = {"X-AEyes-Token": token}
    if data is not None:
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(
        f"http://127.0.0.1:{server.server_port}{path}",
        data=data,
        headers=headers,
        method=method,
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
    assert all(item.evidence_path.is_file() for item in session.items)
    assert all(item.observation_id.startswith("v3:") for item in session.items)
    sequence_by_timestamp = {}
    for item in session.items:
        sequence_by_timestamp.setdefault(item.timestamp, set()).add(item.frame_sequence_index)
    assert all(len(indices) == 1 for indices in sequence_by_timestamp.values())
    ordered_sequence = [next(iter(indices)) for _, indices in sorted(sequence_by_timestamp.items())]
    assert ordered_sequence == list(range(len(ordered_sequence)))

    decision = save_review_decision(session, same_frame[0].observation_id, "keep")
    assert decision.outcome.value == "keep"
    assert load_review_decisions(session)[same_frame[0].observation_id] == decision


def test_v3_review_snapshot_rebuild_verifies_the_source_frame(tmp_path, monkeypatch):
    analyzer = _Analyzer()
    context = _run_context(tmp_path, analyzer=analyzer)
    _run_pass1(context)
    session = load_review_session(context[3])
    item = session.items[0]
    item.evidence_path.unlink()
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


def test_v3_batch_snapshot_rebuild_extracts_each_unique_timestamp_once(tmp_path, monkeypatch):
    from aeyes.analysis.review_v3 import rebuild_review_evidence_v3_batch

    context = _run_context(tmp_path, analyzer=_Analyzer())
    _run_pass1(context)
    session = load_review_session(context[3])
    expected_paths = {item.evidence_path for item in session.items}
    for path in expected_paths:
        path.unlink()
    by_timestamp = {}
    for item in session.items:
        by_timestamp.setdefault(item.timestamp, item)

    calls = []

    def fake_extract(source, timestamps, decoder):
        calls.append((source, timestamps, decoder))
        frames = []
        for timestamp in timestamps:
            item = by_timestamp[timestamp]
            metadata = item.frame_metadata
            frames.append(
                SimpleNamespace(
                    timestamp=timestamp,
                    pts=metadata["pts"],
                    time_base=Fraction(
                        metadata["time_base_numerator"],
                        metadata["time_base_denominator"],
                    ),
                    width=metadata["width"],
                    height=metadata["height"],
                    image=np.zeros(
                        (metadata["height"], metadata["width"], 3),
                        dtype=np.uint8,
                    ),
                )
            )
        return iter(frames)

    monkeypatch.setattr(
        "aeyes.analysis.review_v3.iter_frames_at_timestamps",
        fake_extract,
    )
    progress = []
    result = rebuild_review_evidence_v3_batch(
        session,
        tuple(item.observation_id for item in session.items),
        progress_callback=lambda timestamp, completed, total: progress.append(
            (timestamp, completed, total)
        ),
    )

    assert len(calls) == 1
    assert calls[0][1] == tuple(sorted(by_timestamp))
    assert calls[0][2] == "software"
    assert set(result.values()) == expected_paths
    assert all(path.is_file() for path in expected_paths)
    assert [entry[0] for entry in progress] == sorted(by_timestamp)
    assert [entry[1] for entry in progress] == list(range(1, len(by_timestamp) + 1))
    assert all(entry[2] == len(by_timestamp) for entry in progress)


def test_review_server_refreshes_newly_completed_v3_windows(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "aeyes.analysis.review_server.rebuild_review_evidence_v3_batch",
        lambda session, observation_ids, **kwargs: (_ for _ in ()).throw(
            RuntimeError("skip test extraction")
        ),
    )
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
        server.evidence_manager.close()


def test_v3_review_server_builds_only_on_explicit_request_and_reports_shared_categories(
    tmp_path, monkeypatch
):
    import time

    import aeyes.analysis.review_server as server_module

    context = _run_context(tmp_path, analyzer=_Analyzer())
    _run_pass1(context)
    session = load_review_session(context[3])
    expected_paths = {item.evidence_path for item in session.items}
    built = set()
    batch_sizes = []
    built_lock = threading.Lock()

    def fake_rebuild_batch(active_session, observation_ids, *, progress_callback=None):
        batch_sizes.append(len(observation_ids))
        for observation_id in observation_ids:
            item = next(
                item for item in active_session.items if item.observation_id == observation_id
            )
            item.evidence_path.parent.mkdir(parents=True, exist_ok=True)
            item.evidence_path.write_bytes(b"fake png")
            with built_lock:
                built.add(item.evidence_path)
        return {
            observation_id: next(
                item.evidence_path
                for item in active_session.items
                if item.observation_id == observation_id
            )
            for observation_id in observation_ids
        }

    monkeypatch.setattr(server_module, "rebuild_review_evidence_v3_batch", fake_rebuild_batch)
    first_timestamp = session.items[0].timestamp
    same_frame = [item for item in session.items if item.timestamp == first_timestamp]
    nudity = next(item for item in same_frame if item.category == "nudity")
    gore = next(item for item in same_frame if item.category == "gore")
    for path in expected_paths:
        path.unlink()
    server = create_review_server(session, token="review-v3-evidence")
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        status, body = _request(server, "/api/session", token="review-v3-evidence")
        assert status == 200
        initial = json.loads(body)["evidence_management"]
        assert initial["ready"] == 0
        assert initial["pending"] == 0
        assert initial["worker_state"] == "idle"
        assert built == set()

        status, body = _request(
            server,
            "/api/evidence/build-all",
            token="review-v3-evidence",
            method="POST",
        )
        assert status == 202
        assert json.loads(body)["queued"] == len(expected_paths)

        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            with built_lock:
                if built == expected_paths:
                    break
            time.sleep(0.01)
        with built_lock:
            assert built == expected_paths
        assert sum(batch_sizes) == len(expected_paths)
        assert all(0 < size <= 12 for size in batch_sizes)

        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            status, body = _request(server, "/api/session", token="review-v3-evidence")
            assert status == 200
            payload = json.loads(body)
            evidence_status = payload["evidence_management"]
            if (
                evidence_status["ready"] == len(expected_paths)
                and evidence_status["worker_state"] == "idle"
            ):
                break
            time.sleep(0.01)
        assert evidence_status["ready"] == len(expected_paths)
        assert evidence_status["worker_alive"] is True
        assert evidence_status["worker_state"] == "idle"
        assert evidence_status["current_batch"] is None
        assert evidence_status["last_progress_seconds_ago"] >= 0
        items = {item["id"]: item for item in payload["items"]}
        assert items[nudity.observation_id]["shared_categories"] == ["gore"]
        assert items[gore.observation_id]["shared_categories"] == ["nudity"]

        for item, outcome in ((gore, "reject"), (nudity, "keep")):
            status, _ = _request(
                server,
                f"/api/decisions/{item.observation_id}",
                token="review-v3-evidence",
                method="PUT",
                body={"outcome": outcome},
            )
            assert status == 200

        status, body = _request(server, "/api/session", token="review-v3-evidence")
        assert status == 200
        items = {item["id"]: item for item in json.loads(body)["items"]}
        assert items[nudity.observation_id]["shared_categories"] == []
        assert items[gore.observation_id]["shared_categories"] == ["nudity"]
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
        server.evidence_manager.close()


def test_v3_bulk_delete_removes_only_unique_evidence_cache_files(tmp_path, monkeypatch):
    import aeyes.analysis.review_server as server_module

    monkeypatch.setattr(
        server_module,
        "rebuild_review_evidence_v3_batch",
        lambda session, observation_ids, **kwargs: (_ for _ in ()).throw(RuntimeError("unused")),
    )
    context = _run_context(tmp_path, analyzer=_Analyzer())
    _run_pass1(context)
    session = load_review_session(context[3])
    unique_paths = {item.evidence_path for item in session.items}
    for path in unique_paths:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"cached image")

    # Reject findings except one kept shared frame and one unreviewed frame.
    first_timestamp = session.items[0].timestamp
    shared_frame_items = [item for item in session.items if item.timestamp == first_timestamp]
    retained_item = shared_frame_items[0]
    pending_item = next(item for item in session.items if item.timestamp != first_timestamp)
    for item in session.items:
        if item not in (retained_item, pending_item):
            save_review_decision(session, item.observation_id, "reject")
    save_review_decision(session, retained_item.observation_id, "keep")
    retained_path = retained_item.evidence_path
    pending_path = pending_item.evidence_path

    manifest_path = session.run_directory / "run-manifest.json"
    manifest_before = manifest_path.read_bytes()
    decisions_before = (session.run_directory / "review" / "decisions.json").read_bytes()
    artifact_paths = {session.run_directory / item.artifact_path for item in session.items}
    assert all(path.is_file() for path in artifact_paths)

    server = create_review_server(session, token="review-v3-delete")
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        status, body = _request(
            server,
            "/api/evidence/delete-all",
            token="review-v3-delete",
            method="POST",
        )
        assert status == 200
        result = json.loads(body)
        expected_deleted = unique_paths - {retained_path, pending_path}
        assert result["deleted"] == len(expected_deleted)
        assert result["preserved"] == 2
        assert all(not path.exists() for path in expected_deleted)
        assert retained_path.is_file()
        assert pending_path.is_file()
        assert retained_item.observation_id not in result["deleted_observation_ids"]
        assert pending_item.observation_id not in result["deleted_observation_ids"]
        assert manifest_path.read_bytes() == manifest_before
        decisions_path = session.run_directory / "review" / "decisions.json"
        assert decisions_path.read_bytes() == decisions_before
        assert all(path.is_file() for path in artifact_paths)
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
        server.evidence_manager.close()

    # Reopening must not regenerate snapshots whose only findings were rejected.
    reopened_server = create_review_server(session, token="review-v3-reopen")
    reopened_thread = threading.Thread(
        target=reopened_server.serve_forever,
        daemon=True,
    )
    reopened_thread.start()
    try:
        status, body = _request(
            reopened_server,
            "/api/session",
            token="review-v3-reopen",
        )
        assert status == 200
        evidence = json.loads(body)["evidence_management"]
        assert evidence["total"] == 2
        assert evidence["ready"] == 2
        assert evidence["not_needed"] == len(expected_deleted)
        assert all(not path.exists() for path in expected_deleted)
    finally:
        reopened_server.shutdown()
        reopened_server.server_close()
        reopened_thread.join()
        reopened_server.evidence_manager.close()


def test_v3_individual_snapshot_rebuild_uses_v3_extractor(tmp_path, monkeypatch):
    import aeyes.analysis.review_server as server_module

    context = _run_context(tmp_path, analyzer=_Analyzer())
    _run_pass1(context)
    session = load_review_session(context[3])
    item = session.items[0]
    item.evidence_path.unlink()
    calls = []

    def fake_rebuild(active_session, observation_id):
        calls.append((active_session, observation_id))
        return item.evidence_path

    monkeypatch.setattr(server_module, "rebuild_review_evidence_v3", fake_rebuild)
    monkeypatch.setattr(
        server_module,
        "rebuild_review_evidence_v3_batch",
        lambda active_session, observation_ids, **kwargs: (_ for _ in ()).throw(
            RuntimeError("skip automatic extraction")
        ),
    )
    server = create_review_server(session, token="review-v3-single-rebuild")
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        status, body = _request(
            server,
            f"/api/evidence/{item.observation_id}/rebuild",
            token="review-v3-single-rebuild",
            method="POST",
        )
        assert status == 200
        assert json.loads(body)["rebuilt"] is True
        assert calls == [(session, item.observation_id)]
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
        server.evidence_manager.close()


def test_v3_bulk_build_retries_failed_snapshots_and_reuses_existing_files(tmp_path, monkeypatch):
    import time

    import aeyes.analysis.review_server as server_module

    context = _run_context(tmp_path, analyzer=_Analyzer())
    _run_pass1(context)
    session = load_review_session(context[3])
    expected_paths = {item.evidence_path for item in session.items}
    for path in expected_paths:
        path.unlink()
    calls = []
    retry_enabled = {"value": False}

    def fake_rebuild_batch(active_session, observation_ids, *, progress_callback=None):
        if not retry_enabled["value"]:
            raise RuntimeError("simulated transient extraction failure")
        result = {}
        for observation_id in observation_ids:
            item = next(
                item for item in active_session.items if item.observation_id == observation_id
            )
            item.evidence_path.parent.mkdir(parents=True, exist_ok=True)
            item.evidence_path.write_bytes(b"fake png")
            calls.append(item.evidence_path)
            result[observation_id] = item.evidence_path
        return result

    monkeypatch.setattr(server_module, "rebuild_review_evidence_v3_batch", fake_rebuild_batch)
    server = create_review_server(session, token="review-v3-build")
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        status, body = _request(server, "/api/session", token="review-v3-build")
        assert status == 200
        initial_evidence = json.loads(body)["evidence_management"]
        assert initial_evidence["pending"] == 0
        assert initial_evidence["failed"] == 0
        assert initial_evidence["ready"] == 0
        assert calls == []

        status, body = _request(
            server,
            "/api/evidence/build-all",
            token="review-v3-build",
            method="POST",
        )
        assert status == 202
        assert json.loads(body)["queued"] == len(expected_paths)

        deadline = time.monotonic() + 5
        failed_count = 0
        while time.monotonic() < deadline:
            status, body = _request(server, "/api/session", token="review-v3-build")
            assert status == 200
            failed_count = json.loads(body)["evidence_management"]["failed"]
            if failed_count == len(expected_paths):
                break
            time.sleep(0.01)
        assert failed_count == len(expected_paths)
        retry_enabled["value"] = True

        status, body = _request(
            server,
            "/api/evidence/build-all",
            token="review-v3-build",
            method="POST",
        )
        assert status == 202
        assert json.loads(body)["queued"] == len(expected_paths)

        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and {p for p in calls} != expected_paths:
            time.sleep(0.01)
        assert {p for p in calls} == expected_paths

        status, body = _request(server, "/api/session", token="review-v3-build")
        assert status == 200
        evidence = json.loads(body)["evidence_management"]
        assert evidence["ready"] == len(expected_paths)
        assert evidence["failed"] == 0

        status, body = _request(
            server,
            "/api/evidence/build-all",
            token="review-v3-build",
            method="POST",
        )
        assert status == 202
        assert json.loads(body)["queued"] == 0
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
        server.evidence_manager.close()


def test_v3_group_delete_preserves_snapshots_shared_outside_group(tmp_path, monkeypatch):
    import aeyes.analysis.review_server as server_module

    monkeypatch.setattr(
        server_module,
        "rebuild_review_evidence_v3_batch",
        lambda session, observation_ids, **kwargs: (_ for _ in ()).throw(
            RuntimeError("automatic extraction disabled for test")
        ),
    )
    context = _run_context(tmp_path, analyzer=_Analyzer())
    _run_pass1(context)
    session = load_review_session(context[3])
    for item in session.items:
        item.evidence_path.parent.mkdir(parents=True, exist_ok=True)
        item.evidence_path.write_bytes(b"cached image")

    first_timestamp = session.items[0].timestamp
    # Keep the first timestamp shared across categories, but give the other
    # category its own snapshots at later timestamps so group deletion has
    # both protected and deletable evidence to exercise.
    session = replace(
        session,
        items=tuple(
            replace(
                item,
                evidence_path=(
                    session.run_directory
                    / "review"
                    / "evidence"
                    / f"outside-{item.window_index}-{item.frame_index}-{item.category}.png"
                ),
            )
            if item.category == "gore" and item.timestamp != first_timestamp
            else item
            for item in session.items
        ),
    )
    for item in session.items:
        if item.category == "gore" and item.timestamp != first_timestamp:
            item.evidence_path.write_bytes(b"outside group image")
    same_frame = [item for item in session.items if item.timestamp == first_timestamp]
    selected = next(item for item in same_frame if item.category == "nudity")
    shared_path = selected.evidence_path
    group_ids = [
        item.observation_id for item in session.items if item.category == selected.category
    ]
    group_paths = {item.evidence_path for item in session.items if item.observation_id in group_ids}
    assert any(
        item.observation_id not in group_ids and item.evidence_path == shared_path
        for item in session.items
    )

    server = create_review_server(session, token="review-group-delete")
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        status, body = _request(
            server,
            "/api/evidence/group/delete",
            token="review-group-delete",
            method="POST",
            body={"observation_ids": group_ids},
        )
        assert status == 200
        result = json.loads(body)
        assert result["preserved"] >= 1
        assert shared_path.is_file()
        for evidence_path in group_paths - {shared_path}:
            assert not evidence_path.exists()
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
        server.evidence_manager.close()


def test_v3_deleted_evidence_stays_missing_across_refresh_and_decisions(tmp_path, monkeypatch):
    import aeyes.analysis.review_server as server_module

    context = _run_context(tmp_path, analyzer=_Analyzer())
    _run_pass1(context)
    session = load_review_session(context[3])
    item = session.items[0]
    expected_paths = {candidate.evidence_path for candidate in session.items}
    for candidate in session.items:
        save_review_decision(session, candidate.observation_id, "reject")
    rebuild_calls = []

    def unexpected_rebuild(*args, **kwargs):
        rebuild_calls.append((args, kwargs))
        raise AssertionError("implicit evidence reconstruction must not run")

    monkeypatch.setattr(
        server_module,
        "rebuild_review_evidence_v3_batch",
        unexpected_rebuild,
    )
    server = create_review_server(session, token="review-no-auto-build")
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        status, body = _request(
            server,
            "/api/evidence/delete-all",
            token="review-no-auto-build",
            method="POST",
        )
        assert status == 200
        assert json.loads(body)["deleted"] == len(expected_paths)
        assert all(not path.exists() for path in expected_paths)

        status, _ = _request(
            server,
            f"/api/decisions/{item.observation_id}",
            token="review-no-auto-build",
            method="DELETE",
        )
        assert status == 200
        status, body = _request(server, "/api/session", token="review-no-auto-build")
        assert status == 200
        payload = json.loads(body)
        assert payload["evidence_management"]["pending"] == 0
        assert payload["evidence_management"]["ready"] == 0
        assert all(not path.exists() for path in expected_paths)
        assert rebuild_calls == []
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
        server.evidence_manager.close()

