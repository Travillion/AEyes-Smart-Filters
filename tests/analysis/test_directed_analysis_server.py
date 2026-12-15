import json
import threading
import urllib.error
import urllib.request
from decimal import Decimal

import pytest

from aeyes.analysis.directed_analysis_server import (
    _analysis_payload,
    _compatible_sessions,
    _page,
    create_directed_analysis_server,
)
from aeyes.analysis.directed_review import (
    DirectedReviewError,
    frame_key_for,
    load_directed_review_session,
    save_human_classification,
)


def _write_run(tmp_path, name, classifications, *, batch_size):
    experiment = tmp_path / "experiment"
    archive = experiment / "frame-archive"
    archive.mkdir(parents=True, exist_ok=True)
    run = experiment / "runs" / name
    run.mkdir(parents=True)
    frames = []
    for index, classification in enumerate(classifications):
        requested = Decimal(index) / Decimal(4)
        pts = index * 250
        frame_key = frame_key_for(requested, pts, 1, 1000)
        image_name = f"frame_{index + 1:06d}.jpg"
        image_path = archive / image_name
        if not image_path.exists():
            image_path.write_bytes(b"fake-jpeg")
        frames.append(
            {
                "frame_id": f"frame_{index + 1:06d}",
                "frame_key": frame_key,
                "requested_timestamp": str(requested),
                "actual_timestamp": str(requested),
                "pts": pts,
                "time_base_numerator": 1,
                "time_base_denominator": 1000,
                "image_path": f"frame-archive/{image_name}",
                "model_classification": classification,
                "reason": f"{name} reason {index + 1}",
                "model_id": name,
                "batch_index": index // batch_size,
                "width": 1280,
                "height": 720,
            }
        )
    manifest = {
        "schema_version": "1.0.0",
        "run_id": f"run-{name}",
        "archive_id": "canonical-archive-001",
        "status": "completed",
        "movie": {
            "source_path": "E:/Movies/Alien.mkv",
            "fingerprint": "movie-fingerprint",
        },
        "scene": {
            "id": "alien-wall-pictures",
            "title": "Wall pictures",
            "start_seconds": "0",
            "end_seconds": "10",
        },
        "analysis": {
            "model_id": name,
            "sampling_rate": "4fps",
            "batch_size": batch_size,
        },
        "frames": frames,
    }
    (run / "run-manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return run, frames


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


def test_analysis_view_aligns_runs_and_marks_each_runs_batch_boundaries(tmp_path):
    first_run, first_frames = _write_run(
        tmp_path, "model-batch2", ["flagged", "cleared", "flagged", "cleared"], batch_size=2
    )
    second_run, _ = _write_run(
        tmp_path, "model-batch4", ["flagged", "flagged", "cleared", "cleared"], batch_size=4
    )
    first = load_directed_review_session(first_run)
    second = load_directed_review_session(second_run)

    payload = _analysis_payload([first, second])

    assert [frame["frame_key"] for frame in payload["frames"]] == [
        frame["frame_key"] for frame in first.frames
    ]
    assert [item["batch_start"] for item in payload["frames"][0]["runs"]] == [True, True]
    assert [item["batch_start"] for item in payload["frames"][1]["runs"]] == [False, False]
    assert [item["batch_start"] for item in payload["frames"][2]["runs"]] == [True, False]
    assert payload["frames"][2]["runs"][0]["batch_index"] == 1
    assert payload["frames"][2]["runs"][1]["batch_index"] == 0
    assert payload["frames"][0]["runs"][0]["reason"] == "model-batch2 reason 1"
    assert first_frames[0]["frame_key"] == payload["frames"][0]["frame_key"]


def test_analysis_view_reads_human_decisions_and_highlights_errors_without_writing(tmp_path):
    first_run, frames = _write_run(
        tmp_path, "model-one", ["flagged", "cleared", "flagged"], batch_size=2
    )
    second_run, _ = _write_run(
        tmp_path, "model-two", ["cleared", "cleared", "flagged"], batch_size=1
    )
    first = load_directed_review_session(first_run)
    second = load_directed_review_session(second_run)
    save_human_classification(first, frames[0]["frame_key"], "cleared")
    save_human_classification(first, frames[1]["frame_key"], "flagged")

    payload = _analysis_payload([first, second])

    assert payload["frames"][0]["human_classification"] == "cleared"
    assert payload["frames"][0]["runs"][0]["comparison"] == "false_positive"
    assert payload["frames"][0]["runs"][1]["comparison"] == "agreement"
    assert payload["frames"][1]["human_classification"] == "flagged"
    assert payload["frames"][1]["runs"][0]["comparison"] == "false_negative"
    assert payload["frames"][2]["runs"][0]["comparison"] == "unreviewed"
    assert not (second_run / "review" / "decisions.json").exists()


def test_analysis_view_surfaces_conflicting_human_decisions_instead_of_choosing_one(tmp_path):
    first_run, frames = _write_run(
        tmp_path, "model-one", ["flagged", "cleared"], batch_size=1
    )
    second_run, _ = _write_run(
        tmp_path, "model-two", ["cleared", "flagged"], batch_size=1
    )
    first = load_directed_review_session(first_run)
    second = load_directed_review_session(second_run)
    save_human_classification(first, frames[0]["frame_key"], "flagged")
    save_human_classification(second, frames[0]["frame_key"], "cleared")

    payload = _analysis_payload([first, second])

    assert payload["frames"][0]["human_conflict"] is True
    assert payload["frames"][0]["human_classification"] is None
    assert payload["frames"][0]["runs"][0]["comparison"] == "human_conflict"


def test_analysis_view_rejects_runs_with_different_canonical_frame_sets(tmp_path):
    first_run, _ = _write_run(
        tmp_path, "model-one", ["flagged", "cleared"], batch_size=1
    )
    second_run, _ = _write_run(
        tmp_path, "model-two", ["flagged", "cleared", "flagged"], batch_size=1
    )
    first = load_directed_review_session(first_run)
    second = load_directed_review_session(second_run)

    with pytest.raises(DirectedReviewError, match="exact same canonical frames"):
        _compatible_sessions([first, second])


def test_analysis_server_is_local_token_protected_and_read_only(tmp_path):
    run, _ = _write_run(tmp_path, "model-one", ["flagged", "cleared"], batch_size=1)
    session = load_directed_review_session(run)
    server = create_directed_analysis_server([session], token="analysis-secret")
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        status, _ = _request(server, "/api/analysis", token="wrong")
        assert status == 403
        status, body = _request(server, "/api/analysis", token="analysis-secret")
        assert status == 200
        assert json.loads(body)["frame_count"] == 2
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def test_analysis_page_explains_separate_read_only_workflow():
    page = _page("analysis-secret").decode("utf-8")

    assert "Chronological Analysis" in page
    assert "read-only analysis view" in page.lower()
    assert "False positives" in page
    assert "False negatives" in page
    assert "Human: not reviewed" in page
    assert "batch-start" in page
    assert "refreshData" in page
