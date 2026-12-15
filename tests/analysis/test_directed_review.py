import json
import threading
import urllib.error
import urllib.request
from decimal import Decimal

from aeyes.analysis.directed_review import (
    apply_human_reference,
    export_human_reference,
    frame_key_for,
    load_directed_review_session,
    load_human_decisions,
    review_groups,
    save_human_classification,
)
from aeyes.analysis.directed_review_server import create_directed_review_server


def _write_run(tmp_path, name, classifications):
    experiment = tmp_path / name
    archive = experiment / "frame-archive"
    archive.mkdir(parents=True)
    run = experiment / "runs" / "run-one"
    run.mkdir(parents=True)
    frames = []
    for index, classification in enumerate(classifications):
        requested = Decimal(index) / Decimal(4)
        pts = index * 250
        frame_key = frame_key_for(requested, pts, 1, 1000)
        image_name = f"frame_{index + 1:06d}.jpg"
        (archive / image_name).write_bytes(b"fake-jpeg")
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
                "reason": f"Model reason {index + 1}",
                "model_id": "test-model",
                "batch_index": index // 4,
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
            "model_id": "test-model",
            "sampling_rate": "4fps",
            "batch_size": 4,
        },
        "frames": frames,
    }
    (run / "run-manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return run, frames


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


def test_directed_review_loads_flagged_and_cleared_frames_without_event_grouping(tmp_path):
    run, raw_frames = _write_run(tmp_path, "experiment", ["flagged", "cleared", "flagged", "cleared"])
    session = load_directed_review_session(run)

    assert len(session.frames) == 4
    assert [frame.model_classification for frame in session.frames] == [
        "flagged",
        "cleared",
        "flagged",
        "cleared",
    ]
    decisions = load_human_decisions(session)
    flagged = review_groups(session, decisions, model_filter="flagged", group_size=12)
    cleared = review_groups(session, decisions, model_filter="cleared", group_size=12)
    assert len(flagged) == 1
    assert flagged[0]["frame_keys"] == [
        raw_frames[0]["frame_key"],
        raw_frames[2]["frame_key"],
    ]
    assert len(cleared) == 1
    assert cleared[0]["frame_keys"] == [
        raw_frames[1]["frame_key"],
        raw_frames[3]["frame_key"],
    ]


def test_human_classification_overrides_model_and_reference_reuses_canonical_frame_keys(tmp_path):
    first_run, first_frames = _write_run(
        tmp_path, "first", ["flagged", "cleared", "flagged"]
    )
    first = load_directed_review_session(first_run)
    save_human_classification(first, first_frames[0]["frame_key"], "cleared")
    save_human_classification(first, first_frames[1]["frame_key"], "flagged")
    save_human_classification(first, first_frames[2]["frame_key"], "flagged")
    reference = export_human_reference(first)

    second_run, second_frames = _write_run(
        tmp_path, "second", ["cleared", "flagged", "cleared"]
    )
    second = load_directed_review_session(second_run)
    reference_path = tmp_path / "human-reference.json"
    reference_path.write_text(json.dumps(reference), encoding="utf-8")

    assert apply_human_reference(second, reference_path) == 3
    decisions = load_human_decisions(second)
    assert decisions[second_frames[0]["frame_key"]].classification == "cleared"
    assert decisions[second_frames[1]["frame_key"]].classification == "flagged"
    assert decisions[second_frames[2]["frame_key"]].classification == "flagged"


def test_reference_export_requires_every_frame_to_be_reviewed(tmp_path):
    run, _ = _write_run(tmp_path, "experiment", ["flagged", "cleared"])
    session = load_directed_review_session(run)

    try:
        export_human_reference(session)
    except ValueError as exc:
        assert "every frame" in str(exc)
    else:
        raise AssertionError("Expected incomplete ground truth export to fail.")


def test_directed_review_server_requires_token_and_returns_all_frames(tmp_path):
    run, raw_frames = _write_run(tmp_path, "experiment", ["flagged", "cleared"])
    session = load_directed_review_session(run)
    server = create_directed_review_server(session, token="test-secret")
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        status, _ = _request(server, "/api/session", token="wrong")
        assert status == 403
        status, body = _request(server, "/api/session", token="test-secret")
        assert status == 200
        payload = json.loads(body)
        assert payload["counts"]["total"] == 2
        assert payload["counts"]["flagged"] == 1
        assert payload["counts"]["cleared"] == 1
        assert payload["counts"]["errors"] == 0
        assert payload["groups"]["flagged"][0]["frames"][0]["frame_key"] == raw_frames[0]["frame_key"]
        assert payload["groups"]["cleared"][0]["frames"][0]["frame_key"] == raw_frames[1]["frame_key"]
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def test_group_review_preserves_individual_decisions_and_individual_reject_overrides_model(tmp_path):
    run, raw_frames = _write_run(
        tmp_path, "experiment", ["flagged", "flagged", "flagged", "cleared"]
    )
    session = load_directed_review_session(run)
    save_human_classification(session, raw_frames[0]["frame_key"], "cleared")
    server = create_directed_review_server(session, token="test-secret")
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        status, body = _request(
            server,
            "/api/group-decisions",
            token="test-secret",
            method="POST",
            body={"group_id": "flagged:0", "action": "confirm"},
        )
        assert status == 200
        assert json.loads(body)["updated"] == 2
        decisions = load_human_decisions(session)
        assert decisions[raw_frames[0]["frame_key"]].classification == "cleared"
        assert decisions[raw_frames[1]["frame_key"]].classification == "flagged"
        assert decisions[raw_frames[2]["frame_key"]].classification == "flagged"

        status, body = _request(
            server,
            f"/api/decisions/{raw_frames[0]['frame_key']}",
            token="test-secret",
            method="PUT",
            body={"action": "confirm"},
        )
        assert status == 200
        assert load_human_decisions(session)[raw_frames[0]["frame_key"]].classification == "flagged"

        status, body = _request(
            server,
            f"/api/decisions/{raw_frames[3]['frame_key']}",
            token="test-secret",
            method="PUT",
            body={"action": "reject"},
        )
        assert status == 200
        assert load_human_decisions(session)[raw_frames[3]["frame_key"]].classification == "flagged"

        status, body = _request(
            server,
            "/api/reference",
            token="test-secret",
        )
        assert status == 200
        assert json.loads(body)["archive_id"] == "canonical-archive-001"
        assert (run / "review" / "human-reference.json").is_file()
    finally:
        server.shutdown()
        server.server_close()
        thread.join()



def test_unassessed_frames_can_be_human_labeled_and_exported(tmp_path):
    run, raw_frames = _write_run(
        tmp_path, "unassessed", ["unassessed", "unassessed", "flagged"]
    )
    session = load_directed_review_session(run)
    groups = review_groups(
        session, {}, model_filter="unassessed", group_size=12
    )
    assert len(groups) == 1
    assert groups[0]["frame_count"] == 2

    save_human_classification(session, raw_frames[0]["frame_key"], "flagged")
    save_human_classification(session, raw_frames[1]["frame_key"], "cleared")
    save_human_classification(session, raw_frames[2]["frame_key"], "flagged")
    assert [frame.model_classification for frame in session.frames] == [
        "unassessed",
        "unassessed",
        "flagged",
    ]
    reference = export_human_reference(session)
    assert reference["frame_count"] == 3
    assert reference["labels"][raw_frames[0]["frame_key"]]["classification"] == "flagged"
    assert reference["labels"][raw_frames[1]["frame_key"]]["classification"] == "cleared"


def test_unassessed_review_api_requires_explicit_human_classification(tmp_path):
    run, raw_frames = _write_run(
        tmp_path, "unassessed-api", ["unassessed", "unassessed"]
    )
    session = load_directed_review_session(run)
    server = create_directed_review_server(session, token="test-secret")
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        status, body = _request(
            server,
            f"/api/decisions/{raw_frames[0]['frame_key']}",
            token="test-secret",
            method="PUT",
            body={"action": "mark_cleared"},
        )
        assert status == 200
        assert json.loads(body)["human_classification"] == "cleared"

        status, body = _request(
            server,
            "/api/group-decisions",
            token="test-secret",
            method="POST",
            body={"group_id": "unassessed:0", "action": "mark_flagged"},
        )
        assert status == 200
        assert json.loads(body)["updated"] == 1
        decisions = load_human_decisions(session)
        assert decisions[raw_frames[0]["frame_key"]].classification == "cleared"
        assert decisions[raw_frames[1]["frame_key"]].classification == "flagged"

        status, body = _request(
            server,
            f"/api/decisions/{raw_frames[0]['frame_key']}",
            token="test-secret",
            method="PUT",
            body={"action": "confirm"},
        )
        assert status == 400
    finally:
        server.shutdown()
        server.server_close()
        thread.join()

def test_directed_metrics_compare_every_model_frame_to_human_reference(tmp_path):
    from aeyes.analysis.directed_metrics import evaluate_directed_run
    from aeyes.analysis.directed_review import export_human_reference, save_human_classification

    run, raw_frames = _write_run(
        tmp_path,
        "metrics",
        ["flagged", "flagged", "cleared", "cleared"],
    )
    session = load_directed_review_session(run)
    human_labels = ["flagged", "cleared", "flagged", "cleared"]
    for frame, classification in zip(raw_frames, human_labels, strict=True):
        save_human_classification(session, frame["frame_key"], classification)
    reference_path = tmp_path / "human-reference.json"
    reference_path.write_text(
        json.dumps(export_human_reference(session)),
        encoding="utf-8",
    )

    result = evaluate_directed_run(run, reference_path)

    assert result["counts"] == {
        "true_positive": 1,
        "false_positive": 1,
        "true_negative": 1,
        "false_negative": 1,
        "unassessed": 0,
    }
    assert result["metrics"]["accuracy"] == 0.5
    assert result["metrics"]["precision"] == 0.5
    assert result["metrics"]["recall"] == 0.5
    assert result["metrics"]["false_positive_rate"] == 0.5
    assert result["metrics"]["false_negative_rate"] == 0.5
    assert result["temporal"]["false_positive_runs"] == 1
    assert result["temporal"]["false_negative_runs"] == 1


def test_directed_review_errors_filter_shows_only_model_human_disagreements(tmp_path):
    run, raw_frames = _write_run(
        tmp_path,
        "errors",
        ["flagged", "flagged", "cleared", "cleared", "unassessed"],
    )
    session = load_directed_review_session(run)
    decisions = [("cleared", raw_frames[0]), ("flagged", raw_frames[2]), ("cleared", raw_frames[3]), ("flagged", raw_frames[4])]
    for classification, frame in decisions:
        save_human_classification(session, frame["frame_key"], classification)

    server = create_directed_review_server(session, token="test-secret")
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        status, body = _request(server, "/api/session", token="test-secret")
        assert status == 200
        payload = json.loads(body)
        errors = payload["groups"]["errors"]
        assert payload["counts"]["errors"] == 3
        assert errors[0]["frame_count"] == 3
        assert [frame["frame_key"] for frame in errors[0]["frames"]] == [
            raw_frames[0]["frame_key"],
            raw_frames[2]["frame_key"],
            raw_frames[3]["frame_key"],
        ]
        assert all(
            frame["model_classification"] != frame["human_classification"]
            for frame in errors[0]["frames"]
        )
        assert raw_frames[1]["frame_key"] not in {
            frame["frame_key"] for frame in errors[0]["frames"]
        }
        assert raw_frames[4]["frame_key"] not in {
            frame["frame_key"] for frame in errors[0]["frames"]
        }
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def test_directed_review_page_has_classification_filters_and_image_navigation():
    from aeyes.analysis.directed_review_server import _page

    page = _page("test-secret").decode("utf-8")

    assert "All flagged" in page
    assert "All cleared" in page
    assert "Unassessed" in page
    assert "Errors" in page
    assert "Disagreement" in page
    assert "Mark flagged" in page
    assert "Mark cleared" in page
    assert "imageDialog" in page
    assert "previousImage" in page
    assert "Confirm remaining" in page
    assert "Reject remaining" in page
    assert "Export ground truth" in page
    assert "event grouping" not in page.lower()
