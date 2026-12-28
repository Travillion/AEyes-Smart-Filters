import json
import threading
import time
import urllib.error
import urllib.request
from decimal import Decimal
from types import SimpleNamespace

import aeyes.analysis.directed_review_server as review_server
from aeyes.analysis.directed_review import (
    apply_human_reference,
    export_human_reference,
    frame_key_for,
    load_directed_review_session,
    load_directed_review_session_from_archive,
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
    archive_manifest = {
        "schema_version": "1.0.0",
        "archive_id": "canonical-archive-001",
        "movie": manifest["movie"],
        "scene": manifest["scene"],
        "sampling": {"sampling_rate": "4fps"},
        "frames": [
            {
                key: frame[key]
                for key in (
                    "frame_id",
                    "frame_key",
                    "requested_timestamp",
                    "actual_timestamp",
                    "pts",
                    "time_base_numerator",
                    "time_base_denominator",
                    "image_path",
                    "width",
                    "height",
                )
            }
            for frame in frames
        ],
    }
    (experiment / "archive-manifest.json").write_text(
        json.dumps(archive_manifest), encoding="utf-8"
    )
    return run, frames


def _request(server, path, *, token, method="GET", body=None, extra_headers=None):
    data = json.dumps(body).encode() if body is not None else None
    headers = {"X-AEyes-Token": token, **(extra_headers or {})}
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
    run, raw_frames = _write_run(
        tmp_path, "experiment", ["flagged", "cleared", "flagged", "cleared"]
    )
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
    first_run, first_frames = _write_run(tmp_path, "first", ["flagged", "cleared", "flagged"])
    first = load_directed_review_session(first_run)
    save_human_classification(first, first_frames[0]["frame_key"], "cleared")
    save_human_classification(first, first_frames[1]["frame_key"], "flagged")
    save_human_classification(first, first_frames[2]["frame_key"], "flagged")
    reference = export_human_reference(first)

    second_run, second_frames = _write_run(tmp_path, "second", ["cleared", "flagged", "cleared"])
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
        assert (
            payload["groups"]["flagged"][0]["frames"][0]["frame_key"] == raw_frames[0]["frame_key"]
        )
        assert (
            payload["groups"]["cleared"][0]["frames"][0]["frame_key"] == raw_frames[1]["frame_key"]
        )
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def test_group_review_preserves_individual_decisions_and_individual_reject_overrides_model(
    tmp_path,
):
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
    run, raw_frames = _write_run(tmp_path, "unassessed", ["unassessed", "unassessed", "flagged"])
    session = load_directed_review_session(run)
    groups = review_groups(session, {}, model_filter="unassessed", group_size=12)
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
    run, raw_frames = _write_run(tmp_path, "unassessed-api", ["unassessed", "unassessed"])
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


def test_directed_review_page_has_chronological_archive_views_and_no_export_control():
    from aeyes.analysis.directed_review_server import _page

    page = _page("test-secret").decode("utf-8")

    assert "All images" in page
    assert "All flagged" in page
    assert "All cleared" in page
    assert "Errors" in page
    assert "Load model manifest" in page
    assert page.index('data-filter="blocks"') < page.index('id="manifestButton"')
    assert page.index('id="manifestButton"') < page.index('id="toggleAllFrames"')
    assert "primary-controls" in page
    assert "Conceal all images" in page
    assert "Conceal flagged images" in page
    assert "Reveal all images" in page
    assert "Reveal flagged images" in page
    assert "const visibleFrames=group.frames" in page
    assert "thumbnail(card,frame," in page
    assert "image.removeAttribute('src')" in page
    assert "No frames in this view" in page
    assert "image-hidden" in page
    assert "Load saved build" in page
    assert "/api/blocks/revisions" in page
    assert "/api/blocks/load" in page
    assert "Flag selected" in page
    assert "Clear selected" in page
    assert "Reset review" in page
    assert "imageDialog" in page
    assert "previousImage" in page
    assert "Flag remaining" in page
    assert "Clear remaining" in page
    assert "Chronological frame editor" in page
    assert "editorial_overrides" in page
    assert "CUT · click to KEEP" in page
    assert "KEEP · click to CUT" in page
    assert "opacity:.7" in page
    assert "Export ground truth" not in page
    assert "event grouping" not in page.lower()


def test_errors_filter_contains_only_assessed_model_human_disagreements(tmp_path):
    run, raw_frames = _write_run(
        tmp_path, "errors-filter", ["flagged", "flagged", "cleared", "cleared", "unassessed"]
    )
    session = load_directed_review_session(run)
    for frame, label in zip(
        raw_frames, ["cleared", "cleared", "cleared", "cleared", "flagged"], strict=True
    ):
        save_human_classification(session, frame["frame_key"], label)

    server = create_directed_review_server(session, token="test-secret")
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        status, body = _request(server, "/api/session", token="test-secret")
        assert status == 200
        payload = json.loads(body)
        error_frames = payload["groups"]["errors"][0]["frames"]
        assert payload["counts"]["errors"] == 2
        assert [frame["frame_key"] for frame in error_frames] == [
            raw_frames[0]["frame_key"],
            raw_frames[1]["frame_key"],
        ]
        assert all(frame["review_status"] == "disagreement" for frame in error_frames)
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def test_legacy_run_decisions_migrate_to_archive_store(tmp_path):
    run, raw_frames = _write_run(tmp_path, "legacy-migration", ["flagged", "cleared"])
    experiment = run.parent.parent
    legacy_path = run / "review" / "decisions.json"
    legacy_path.parent.mkdir(parents=True)
    legacy_path.write_text(
        json.dumps(
            {
                "schema_version": "1.0.0",
                "run_id": "run-legacy-migration",
                "archive_id": "canonical-archive-001",
                "movie_fingerprint": "movie-fingerprint",
                "scene_id": "alien-wall-pictures",
                "preview_start_seconds": "7.5",
                "scene_end_seconds": "10",
                "sampling_rate": "4fps",
                "decisions": {
                    raw_frames[0]["frame_key"]: {
                        "classification": "cleared",
                        "updated_at": "2026-12-14T00:00:00+00:00",
                    }
                },
            }
        ),
        encoding="utf-8",
    )

    session = load_directed_review_session_from_archive(experiment)
    decisions = load_human_decisions(session)

    assert decisions[raw_frames[0]["frame_key"]].classification == "cleared"
    assert (experiment / "review" / "decisions.json").is_file()


def test_legacy_run_decision_migration_rejects_conflicting_labels(tmp_path):
    first_run, raw_frames = _write_run(tmp_path, "legacy-conflicts", ["flagged"])
    experiment = first_run.parent.parent
    second_run = experiment / "runs" / "run-two"
    second_run.mkdir(parents=True)
    manifest = json.loads((first_run / "run-manifest.json").read_text(encoding="utf-8"))
    manifest["run_id"] = "run-two"
    (second_run / "run-manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    for run, classification in ((first_run, "flagged"), (second_run, "cleared")):
        path = run / "review" / "decisions.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(
                {
                    "schema_version": "1.0.0",
                    "run_id": manifest["run_id"],
                    "archive_id": "canonical-archive-001",
                    "movie_fingerprint": "movie-fingerprint",
                    "scene_id": "alien-wall-pictures",
                    "preview_start_seconds": "7.5",
                    "scene_end_seconds": "10",
                    "sampling_rate": "4fps",
                    "decisions": {
                        raw_frames[0]["frame_key"]: {
                            "classification": classification,
                            "updated_at": "2026-12-14T00:00:00+00:00",
                        }
                    },
                }
            ),
            encoding="utf-8",
        )

    session = load_directed_review_session_from_archive(experiment)
    try:
        load_human_decisions(session)
    except ValueError as exc:
        assert "conflicting" in str(exc).lower()
    else:
        raise AssertionError("Expected conflicting legacy human labels to be rejected.")


def test_browser_can_load_a_matching_run_manifest_into_archive_session(tmp_path):
    run, _ = _write_run(tmp_path, "manifest-upload", ["flagged", "cleared"])
    experiment = run.parent.parent
    archive_session = load_directed_review_session_from_archive(experiment)
    manifest_path = run / "run-manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    # The physical directory name intentionally differs from the manifest run_id.
    server = create_directed_review_server(archive_session, token="test-secret")
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        status, body = _request(
            server,
            "/api/manifest",
            token="test-secret",
            method="POST",
            body={"manifest": manifest},
        )
        assert status == 200
        assert json.loads(body)["run_id"] == "run-manifest-upload"
        assert json.loads(manifest_path.read_text(encoding="utf-8")) == manifest
        assert not (experiment / "runs" / "run-manifest-upload" / "run-manifest.json").exists()
        status, body = _request(server, "/api/session", token="test-secret")
        assert status == 200
        assert json.loads(body)["model_id"] == "test-model"
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def test_archive_only_session_exposes_canonical_frames_as_unassessed(tmp_path):
    run, _ = _write_run(tmp_path, "archive-only", ["flagged", "cleared"])
    experiment = run.parent.parent

    session = load_directed_review_session_from_archive(experiment)

    assert session.run_id == "archive-only"
    assert session.model_id == "No model loaded"
    assert [frame.model_classification for frame in session.frames] == ["unassessed", "unassessed"]
    assert all(frame.image_path.is_file() for frame in session.frames)


def test_all_images_view_is_chronological_and_marks_model_batch_starts(tmp_path):
    run, raw_frames = _write_run(
        tmp_path, "chronological-view", ["flagged" if i % 2 else "cleared" for i in range(13)]
    )
    session = load_directed_review_session(run)
    server = create_directed_review_server(session, token="test-secret")
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        status, body = _request(server, "/api/session", token="test-secret")
        assert status == 200
        groups = json.loads(body)["groups"]["all"]
        frames = [frame for group in groups for frame in group["frames"]]
        assert [frame["frame_key"] for frame in frames] == [
            frame["frame_key"] for frame in raw_frames
        ]
        assert [group["frame_count"] for group in groups] == [12, 1]
        assert [index for index, frame in enumerate(frames) if frame["window_start"]] == [
            0,
            4,
            8,
            12,
        ]
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def test_live_performance_summary_counts_human_reference_outcomes(tmp_path):
    run, raw_frames = _write_run(
        tmp_path, "live-metrics", ["flagged", "flagged", "cleared", "cleared"]
    )
    session = load_directed_review_session(run)
    for frame, human in zip(raw_frames, ["flagged", "cleared", "cleared", "flagged"], strict=True):
        save_human_classification(session, frame["frame_key"], human)

    server = create_directed_review_server(session, token="test-secret")
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        status, body = _request(server, "/api/session", token="test-secret")
        assert status == 200
        payload = json.loads(body)
        assert payload["counts"]["true_hits"] == 1
        assert payload["counts"]["true_rejections"] == 1
        assert payload["counts"]["false_positives"] == 1
        assert payload["counts"]["false_rejections"] == 1
        assert payload["counts"]["human_reviewed"] == 4
        assert payload["counts"]["errors"] == 2
        assert payload["groups"]["errors"][0]["frame_count"] == 2
        assert [frame["review_status"] for frame in payload["groups"]["errors"][0]["frames"]] == [
            "disagreement",
            "disagreement",
        ]
        assert payload["counts"]["review_coverage"] == 1.0
        assert payload["metrics"]["accuracy"] == 0.5
        assert payload["metrics"]["precision"] == 0.5
        assert payload["metrics"]["recall"] == 0.5
        assert payload["metrics"]["specificity"] == 0.5
        assert payload["metrics"]["f1"] == 0.5
        statuses = [
            frame["review_status"]
            for group in payload["groups"]["all"]
            for frame in group["frames"]
        ]
        assert statuses == ["agreement", "disagreement", "agreement", "disagreement"]
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def test_archive_level_decisions_are_shared_when_switching_model_runs(tmp_path):
    first_run, raw_frames = _write_run(
        tmp_path, "shared-archive", ["flagged", "cleared", "flagged"]
    )
    experiment = first_run.parent.parent
    second_run = experiment / "runs" / "run-two"
    second_run.mkdir(parents=True)
    manifest = json.loads((first_run / "run-manifest.json").read_text(encoding="utf-8"))
    manifest["run_id"] = "run-two"
    manifest["analysis"]["model_id"] = "second-model"
    manifest["frames"][0]["model_classification"] = "cleared"
    manifest["frames"][1]["model_classification"] = "flagged"
    for frame in manifest["frames"]:
        frame["model_id"] = "second-model"
    (second_run / "run-manifest.json").write_text(json.dumps(manifest), encoding="utf-8")

    first = load_directed_review_session_from_archive(experiment, first_run / "run-manifest.json")
    second = load_directed_review_session_from_archive(experiment, second_run / "run-manifest.json")
    save_human_classification(first, raw_frames[0]["frame_key"], "flagged")

    decisions = load_human_decisions(second)
    assert decisions[raw_frames[0]["frame_key"]].classification == "flagged"
    assert (experiment / "review" / "decisions.json").is_file()
    assert not (first_run / "review" / "decisions.json").exists()


def test_archive_loader_rejects_a_run_with_different_canonical_frame_identity(tmp_path):
    run, _ = _write_run(tmp_path, "archive-mismatch", ["flagged", "cleared"])
    experiment = run.parent.parent
    manifest = json.loads((run / "run-manifest.json").read_text(encoding="utf-8"))
    manifest["frames"][0]["actual_timestamp"] = "0.125"
    bad_run = experiment / "runs" / "bad-run"
    bad_run.mkdir()
    (bad_run / "run-manifest.json").write_text(json.dumps(manifest), encoding="utf-8")

    try:
        load_directed_review_session_from_archive(experiment, bad_run / "run-manifest.json")
    except ValueError as exc:
        assert "identity" in str(exc).lower() or "different" in str(exc).lower()
    else:
        raise AssertionError("Expected mismatched canonical frame identity to be rejected.")


def test_block_builder_api_saves_editorial_overrides_without_changing_content_decisions(
    tmp_path,
):
    run, raw_frames = _write_run(tmp_path, "editorial-overrides", ["flagged", "cleared", "flagged"])
    session = load_directed_review_session(run)
    server = create_directed_review_server(session, token="test-secret")
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    overrides = {
        raw_frames[0]["frame_key"]: "keep",
        raw_frames[1]["frame_key"]: "cut",
    }
    try:
        status, body = _request(
            server,
            "/api/blocks",
            token="test-secret",
            method="POST",
            body={"editorial_overrides": overrides, "save": True},
        )
        assert status == 200
        payload = json.loads(body)
        draft = payload["draft"]
        assert draft["editorial_overrides"] == overrides
        assert draft["cut_frame_keys"] == [
            raw_frames[1]["frame_key"],
            raw_frames[2]["frame_key"],
        ]
        assert draft["keep_frame_keys"] == [raw_frames[0]["frame_key"]]
        assert len(draft["blocks"]) == 1
        assert payload["path"].endswith("revision-001.json")
        assert [frame.model_classification for frame in session.frames] == [
            "flagged",
            "cleared",
            "flagged",
        ]
        archive_root = session.archive_directory or session.run_directory
        saved = archive_root / "review" / "block-configurations" / "revision-001.json"
        persisted = json.loads(saved.read_text(encoding="utf-8"))
        assert persisted["editorial_overrides"] == overrides
        assert persisted["cut_frame_keys"] == draft["cut_frame_keys"]
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def test_block_builder_api_lists_and_loads_saved_revisions_without_changing_content_decisions(
    tmp_path,
):
    run, raw_frames = _write_run(tmp_path, "saved-blocks", ["flagged", "cleared", "flagged"])
    session = load_directed_review_session(run)
    server = create_directed_review_server(session, token="test-secret")
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    overrides = {raw_frames[0]["frame_key"]: "keep", raw_frames[1]["frame_key"]: "cut"}
    try:
        status, body = _request(
            server,
            "/api/blocks",
            token="test-secret",
            method="POST",
            body={"editorial_overrides": overrides, "save": True},
        )
        assert status == 200

        status, body = _request(server, "/api/blocks/revisions", token="test-secret")
        assert status == 200
        revisions = json.loads(body)["revisions"]
        assert revisions == [
            {"revision": 1, "created_at": revisions[0]["created_at"], "cut_count": 2}
        ]

        status, body = _request(
            server,
            "/api/blocks/load",
            token="test-secret",
            method="POST",
            body={"revision": 1},
        )
        assert status == 200
        loaded = json.loads(body)
        assert loaded["revision"] == 1
        assert loaded["draft"]["editorial_overrides"] == overrides
        assert loaded["draft"]["cut_frame_keys"] == [
            raw_frames[1]["frame_key"],
            raw_frames[2]["frame_key"],
        ]
        assert [frame.model_classification for frame in session.frames] == [
            "flagged",
            "cleared",
            "flagged",
        ]
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def test_block_builder_api_rejects_saved_revision_after_content_decisions_change(tmp_path):
    run, raw_frames = _write_run(tmp_path, "stale-saved-blocks", ["flagged", "cleared"])
    session = load_directed_review_session(run)
    server = create_directed_review_server(session, token="test-secret")
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        status, _ = _request(
            server,
            "/api/blocks",
            token="test-secret",
            method="POST",
            body={"editorial_overrides": {raw_frames[0]["frame_key"]: "keep"}, "save": True},
        )
        assert status == 200
        save_human_classification(session, raw_frames[1]["frame_key"], "flagged")
        status, body = _request(
            server,
            "/api/blocks/load",
            token="test-secret",
            method="POST",
            body={"revision": 1},
        )
        assert status == 409
        assert "content decisions have changed" in json.loads(body)["error"].lower()
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def test_block_builder_api_rejects_unassessed_frames_until_directed_review_is_complete(
    tmp_path,
):
    run, _ = _write_run(tmp_path, "editorial-unassessed", ["flagged", "unassessed"])
    session = load_directed_review_session(run)
    server = create_directed_review_server(session, token="test-secret")
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        status, body = _request(
            server,
            "/api/blocks",
            token="test-secret",
            method="POST",
            body={"editorial_overrides": {}, "save": True},
        )
        assert status == 400
        assert "remain unassessed" in json.loads(body)["error"]
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def test_block_builder_launches_one_pass2_job_for_every_cut_block_in_scene_revision(
    tmp_path, monkeypatch
):
    run, _ = _write_run(
        tmp_path, "pass2-scene-launch", ["flagged", "cleared", "flagged", "cleared"]
    )
    session = load_directed_review_session(run)
    server = create_directed_review_server(session, token="test-secret")
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    finished = threading.Event()
    calls = []

    def fake_run_pass2(
        archive_directory, revision, config, *, progress_callback, source_manifest_path=None
    ):
        calls.append(
            (
                archive_directory,
                revision,
                config.run_id,
                config.decoder,
                config.cut_preview_padding_seconds,
                source_manifest_path,
            )
        )
        progress_callback(1, 2, "block-0001", "completed")
        progress_callback(2, 2, "block-0002", "completed")
        output_directory = tmp_path / "pass2-output"
        output_directory.mkdir(exist_ok=True)
        (output_directory / "cut-preview.mp4").write_bytes(b"browser preview")
        artifact_dir = output_directory / "blocks"
        artifact_dir.mkdir(exist_ok=True)
        artifact = {
            "block_id": "block-0001",
            "final_cut_interval": {"start_seconds": "12.5", "end_seconds_exclusive": "18.0"},
            "boundaries": {
                "start": {
                    "method": "shot_aligned",
                    "boundary_timestamp": "12.5",
                    "status": "shot_aligned",
                    "scdet_evidence": {
                        "threshold": "2",
                        "max_frame_gap": 2,
                        "raw_detections": [
                            {"timestamp": "12.5", "pts": 375, "score": 18.0, "scdet_time": "12.5"}
                        ],
                        "clusters": [],
                        "selected_cluster_index": 0,
                    },
                    "vision": {"candidate_evaluations": [], "model_requests_attempted": 0},
                },
                "end": {
                    "method": "content_refined",
                    "boundary_timestamp": "18.0",
                    "status": "content_refined",
                    "scdet_evidence": None,
                    "vision": {
                        "model": "test-model",
                        "model_requests_attempted": 2,
                        "termination_reason": "adjacent_source_frames",
                        "candidate_evaluations": [
                            {
                                "requested_timestamp": "17.9",
                                "timestamp": "17.9",
                                "pts": 537,
                                "classification": "clear",
                            }
                        ],
                        "resolved_bracket": None,
                    },
                },
            },
        }
        (artifact_dir / "block-0001.json").write_text(json.dumps(artifact), encoding="utf-8")
        (output_directory / "pass2-manifest.json").write_text(
            json.dumps(
                {
                    "run_id": config.run_id,
                    "blocks": {
                        "block-0001": {"status": "completed", "artifact": "blocks/block-0001.json"}
                    },
                }
            ),
            encoding="utf-8",
        )
        (output_directory / "run-summary.json").write_text(
            json.dumps(
                {
                    "run_id": config.run_id,
                    "status": "completed",
                    "completed_blocks": 2,
                    "failed_blocks": 0,
                    "total_blocks": 2,
                    "cut_preview": {
                        "status": "completed",
                        "scope": "first_cut_start_to_last_cut_end_with_padding",
                        "preview_start_seconds": "7.5",
                        "preview_end_seconds": "22.5",
                        "path": "cut-preview.mp4",
                        "container": "mp4",
                        "video_mode": "edited_keep_segments_h264_aac_stereo",
                        "padding_seconds": "5",
                    },
                }
            ),
            encoding="utf-8",
        )
        result = SimpleNamespace(
            run_id=config.run_id,
            output_directory=output_directory,
            status="completed",
            completed_blocks=2,
            failed_blocks=0,
            total_blocks=2,
        )
        finished.set()
        return result

    monkeypatch.setattr(review_server, "run_pass2", fake_run_pass2)
    try:
        status, body = _request(
            server,
            "/api/blocks",
            token="test-secret",
            method="POST",
            body={"editorial_overrides": {}, "save": True},
        )
        assert status == 200
        status, body = _request(
            server,
            "/api/pass2/run",
            token="test-secret",
            method="POST",
            body={
                "revision": 1,
                "decoder": "software",
                "model": "test-model",
                "cut_preview_padding_seconds": "12.5",
            },
        )
        assert status == 202
        started = json.loads(body)["job"]
        assert started["total_blocks"] == 2
        assert finished.wait(timeout=2)
        for _ in range(100):
            status, body = _request(server, "/api/pass2/status", token="test-secret")
            if json.loads(body)["job"]["status"] != "running":
                break
            time.sleep(0.01)
        assert status == 200
        job = json.loads(body)["job"]
        assert job["status"] == "completed"
        assert job["completed_blocks"] == 2
        assert calls[0][1] == 1
        assert calls[0][3] == "software"
        assert calls[0][4] == 12.5
        assert calls[0][5] == (run / "run-manifest.json").resolve()
        status, preview = _request(
            server,
            "/api/pass2/cut-preview/preview",
            token="test-secret",
            extra_headers={"Range": "bytes=0-6"},
        )
        assert status == 206
        assert preview == b"browser"
        status, body = _request(server, "/api/pass2/results", token="test-secret")
        assert status == 200
        results = json.loads(body)
        assert results["run_id"] == calls[0][2]
        assert results["cut_preview"]["scope"] == "first_cut_start_to_last_cut_end_with_padding"
        assert len(results["blocks"]) == 1
        assert results["blocks"][0]["payload"]["final_cut_interval"] == {
            "start_seconds": "12.5",
            "end_seconds_exclusive": "18.0",
        }
        assert (
            results["blocks"][0]["payload"]["boundaries"]["start"]["scdet_evidence"][
                "raw_detections"
            ][0]["score"]
            == 18.0
        )
        assert (
            results["blocks"][0]["payload"]["boundaries"]["end"]["vision"]["candidate_evaluations"][
                0
            ]["classification"]
            == "clear"
        )
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def test_historical_selected_review_version_and_withdrawal(tmp_path):
    run, frames = _write_run(tmp_path, "history", ["flagged", "cleared", "unassessed"])
    session = load_directed_review_session(run)
    keys = [frame["frame_key"] for frame in frames]
    historical = run / "review" / "decisions.json"
    historical.parent.mkdir()
    historical.write_text(json.dumps({
        "schema_version": "1.0.0", "archive_id": session.archive_id,
        "movie_fingerprint": session.movie_fingerprint, "scene_id": session.scene_id,
        "sampling_rate": session.sampling_rate,
        "decisions": {keys[0]: {"classification": "cleared", "updated_at": "2026-01-01T00:00:00Z"}},
    }), encoding="utf-8")
    before = historical.read_bytes()
    with create_directed_review_server(session, token="test") as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()

        def get_state():
            status, state = _request(server, "/api/session", token="test")
            assert status == 200
            return json.loads(state)

        def set_selected(action, keys, version):
            return _request(
                server, "/api/selected-decisions", token="test", method="POST",
                body={"action": action, "keys": keys},
                extra_headers={"X-AEyes-Review-Version": version},
            )

        try:
            initial = get_state()
            assert initial["counts"]["false_positives"] == 1
            version = initial["legacy_review_version"]
            assert set_selected("flag", keys[1:], version)[0] == 200
            assert set_selected("clear", keys, version)[0] == 409
            state = get_state()
            assert state["counts"]["false_rejections"] == 1
            assert state["counts"]["model_unassessed"] == 1
            assert set_selected("reset", keys[1:], state["legacy_review_version"])[0] == 200
            assert get_state()["legacy_review_version"] != version
        finally:
            server.shutdown()
            thread.join(timeout=5)
    assert historical.read_bytes() == before
    assert set(load_human_decisions(load_directed_review_session(run))) == {keys[0]}


def test_thumbnail_selection_and_visibility_state_in_javascript():
    import shutil
    import subprocess
    from importlib.resources import files

    import pytest

    node = shutil.which("node")
    if node is None:
        pytest.skip("Node is required to exercise thumbnail interaction state")
    state = files("aeyes.project").joinpath("thumbnail_selection.js").read_text(encoding="utf-8")
    subprocess.run([node, "-"], input=state + """
const assert = require('node:assert/strict');
const selection = new ThumbnailSelection();
selection.toggle('b', true, false, 'one', ['a','b','c','d']);
selection.toggle('d', true, true, 'one', ['a','b','c','d']);
assert.deepEqual([...selection.keys], ['b','c','d']);
selection.toggle('c', false, true, 'other', ['b','c','d']);
assert.deepEqual([...selection.keys], ['b','d']);
selection.select(['x','y']);
selection.retain(['d','y','z']);
assert.deepEqual([...selection.keys], ['d','y']);
selection.clear();
assert.equal(selection.keys.size, 0);
assert.equal(selection.anchor, null);
const visibility = new ThumbnailVisibility(true);
assert.equal(visibility.concealed('a', true), true);
visibility.set(['a'], false);
assert.equal(visibility.concealed('a', true), false);
visibility.toggleAll();
assert.equal(visibility.concealed('a', true), true);
visibility.set(['b'], false);
assert.equal(visibility.concealed('b', false), false);
visibility.toggleAll();
assert.equal(visibility.concealed('a', true), false);
""", encoding="utf-8", check=True, timeout=20)


def test_directed_thumbnail_controls_in_chromium(tmp_path):
    import re
    import shutil

    import pytest

    playwright = pytest.importorskip("playwright.sync_api")
    chromium = shutil.which("chromium")
    if chromium is None:
        pytest.skip("System Chromium required for the local browser regression")
    run, frames = _write_run(tmp_path, "browser", ["flagged", "cleared"] * 7)
    session = load_directed_review_session(run)
    with create_directed_review_server(session, token="test") as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with playwright.sync_playwright() as driver:
                browser = driver.chromium.launch(executable_path=chromium, args=["--no-sandbox"])
                page = browser.new_page(viewport={"width": 1024, "height": 620})
                errors = []
                page.on("pageerror", lambda error: errors.append(str(error)))
                mutations = []
                page.on("request", lambda request: mutations.append(request.url) if request.method == "POST" else None)
                page.on("dialog", lambda dialog: dialog.accept())
                page.goto(f"http://127.0.0.1:{server.server_port}/?token=test")
                first = page.locator("article.frame").first
                expect = playwright.expect
                toolbar = page.get_by_role("region", name="Selected frames")
                expect(toolbar).to_be_hidden()
                expect(first.get_by_role("button", name="Flag", exact=True)).to_be_visible()
                first.get_by_role("button", name="Conceal image", exact=False).click()
                expect(first.locator("img")).not_to_have_attribute("src", re.compile(".+"))
                expect(first.get_by_text("Model: flagged")).to_be_visible()
                expect(first.get_by_role("button", name="Clear", exact=True)).to_be_visible()
                first.get_by_role("button", name="Reveal image", exact=False).click()
                expect(first.locator("img")).to_have_attribute("src", re.compile("/api/image/"))
                assert not mutations
                group = page.locator("section.group").first
                group.get_by_role("button", name="Conceal group images").click()
                expect(group.get_by_role("button", name="Reveal image for", exact=False)).to_have_count(12)
                first.get_by_role("button", name="Reveal image", exact=False).click()
                expect(group.get_by_role("button", name="Reveal image for", exact=False)).to_have_count(11)
                group.get_by_role("button", name="Conceal group images").click()
                group.get_by_role("button", name="Reveal group images").click()
                expect(group.get_by_role("button", name="Reveal image for", exact=False)).to_have_count(0)
                cards = page.locator("article.frame")
                cards.nth(8).get_by_role("checkbox").click()
                cards.nth(10).get_by_role("checkbox").click(modifiers=["Shift"])
                assert page.evaluate("window.scrollY") > 400
                expect(toolbar).to_be_in_viewport()
                expect(toolbar.get_by_text("3 selected", exact=True)).to_be_visible()
                expect(page.locator(".thumbnail-selected")).to_have_count(3)
                toolbar.get_by_role("button", name="Conceal selected").click()
                expect(page.locator(".thumbnail-selected img[src]")).to_have_count(0)
                expect(cards.nth(7).locator("img")).to_have_attribute("src", re.compile("/api/image/"))
                toolbar.get_by_role("button", name="Reveal selected").click()
                expect(page.locator(".thumbnail-selected img[src]")).to_have_count(3)
                assert not mutations
                toolbar.get_by_role("button", name="Flag selected").click()
                expect(page.get_by_text("3 reviews updated", exact=False)).to_be_in_viewport()
                expect(cards.nth(9).get_by_text("Human: flagged")).to_be_visible()
                toolbar.get_by_role("button", name="Clear selected").click()
                expect(cards.nth(9).get_by_text("Human: cleared")).to_be_visible()
                expect(toolbar.get_by_text("3 selected", exact=True)).to_be_visible()
                toolbar.get_by_role("button", name="Reset selected reviews").click()
                expect(cards.nth(9).get_by_text("Human: cleared")).to_have_count(0)
                toolbar.get_by_role("button", name="Deselect all").click()
                expect(toolbar).to_be_hidden()
                expect(page.locator(".thumbnail-selected")).to_have_count(0)
                page.get_by_role("button", name="All flagged").click()
                expect(toolbar).to_be_hidden()
                page.locator("section.group").first.get_by_role("button", name="Select all in group").click()
                expect(toolbar.get_by_text("7 selected", exact=True)).to_be_visible()
                page.get_by_role("button", name="All images", exact=True).click()
                first.get_by_role("button", name="Open frame", exact=False).click()
                page.locator("#imageDialog").get_by_role("button", name="Clear", exact=True).click()
                expect(page.get_by_text("Frame cleared.", exact=True)).to_be_visible()
                first.get_by_role("button", name="Open frame", exact=False).click()
                expect(page.locator("#imageDialog").get_by_role("button", name="Reset review")).to_be_visible()
                page.get_by_role("button", name="Close", exact=True).click()
                page.get_by_role("button", name="Block Builder").click()
                editorial = page.locator(".editorial-frame").first
                expect(editorial.get_by_role("button", name="KEEP · click to CUT")).to_be_visible()
                editorial.get_by_role("button", name="Conceal image", exact=False).click()
                expect(editorial.get_by_role("button", name="KEEP · click to CUT")).to_be_visible()
                editorial.get_by_role("button", name="Reveal image", exact=False).click()
                editorial.get_by_role("checkbox").click()
                expect(toolbar.get_by_role("button", name="Conceal selected")).to_be_in_viewport()
                expect(toolbar.get_by_role("button", name="Flag selected")).to_have_count(0)
                toolbar.get_by_role("button", name="Conceal selected").click()
                toolbar.get_by_role("button", name="Reveal selected").click()
                page.get_by_role("button", name="All images", exact=True).click()
                expect(toolbar).to_be_hidden()
                assert not errors
                browser.close()
        finally:
            server.shutdown()
            thread.join(timeout=5)
    assert all(frame.image_path.read_bytes() == b"fake-jpeg" for frame in session.frames)
    assert set(load_human_decisions(session)) == {frames[0]["frame_key"]}


def test_directed_review_keyboard_shortcuts(tmp_path, review_browser):
    import re

    browser, expect = review_browser
    run, _ = _write_run(tmp_path, "shortcuts", ["flagged", "cleared"] * 7)
    session = load_directed_review_session(run)
    page = browser.new_page(viewport={"width": 1024, "height": 620})
    mutations = []
    page.on(
        "request", lambda request: mutations.append(request) if request.method != "GET" else None
    )
    page.on("dialog", lambda dialog: dialog.accept())
    cards = page.locator("article.frame")
    first, second = cards.nth(0), cards.nth(1)
    image_dialog = page.locator("#imageDialog")
    toolbar = page.get_by_role("region", name="Selected frames")
    selected_images = page.locator(".thumbnail-selected img[src]")
    snapshot = page.locator("#largeImage")

    with create_directed_review_server(session, token="test") as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            page.goto(f"http://127.0.0.1:{server.server_port}/?token=test")
            expect(first.get_by_role("button", name="Flag", exact=True)).to_be_visible()
            page.keyboard.press("f")
            expect(page.locator(".labels").get_by_text("Human:", exact=False)).to_have_count(0)
            assert not mutations

            first.get_by_role("button", name="Open frame", exact=False).click()
            page.keyboard.press("ArrowRight")
            expect(page.locator("#largeCaption")).to_contain_text("2 of")
            page.keyboard.press("ArrowLeft")
            expect(page.locator("#largeCaption")).to_contain_text("1 of")
            page.keyboard.down("v")
            expect(snapshot).to_be_hidden()
            page.keyboard.down("v")
            expect(snapshot).to_be_hidden()
            page.keyboard.up("v")
            page.keyboard.press("v")
            expect(snapshot).to_have_attribute("src", re.compile("/api/image/"))
            assert not mutations

            for key, feedback, classification in [
                ("F", "Frame flagged.", "flagged"),
                ("c", "Frame cleared.", "cleared"),
                ("r", "Review reset.", None),
            ]:
                # Uppercase event.key can be produced by Caps Lock with no modifiers.
                page.evaluate(
                    "(key) => document.activeElement.dispatchEvent(new KeyboardEvent("
                    "'keydown', {key, bubbles: true, cancelable: true}))",
                    key,
                )
                expect(page.get_by_role("status").filter(has_text=feedback)).to_be_visible()
                expect(image_dialog).to_be_hidden()
                if classification:
                    expect(first.get_by_text("Human: " + classification)).to_be_visible()
                else:
                    expect(first.get_by_text("Human:", exact=False)).to_have_count(0)
                    expect(first.get_by_text("Model: flagged")).to_be_visible()
                if key != "r":
                    first.get_by_role("button", name="Open frame", exact=False).click()

            for index in [8, 9]:
                cards.nth(index).get_by_role("checkbox").click()
            expect(toolbar.get_by_text("2 selected")).to_be_visible()
            expect(page.locator("header #reviewKeys kbd")).to_have_text(["F", "C", "R", "V", "X"])
            expect(toolbar.locator("kbd, [aria-keyshortcuts], button[title]")).to_have_count(0)
            cards.nth(8).get_by_role("button", name="Conceal image", exact=False).click()
            expect(selected_images).to_have_count(1)
            second.get_by_role("button", name="Open frame", exact=False).click()
            page.keyboard.press("v")
            expect(selected_images).to_have_count(0)
            expect(snapshot).to_be_visible()
            page.keyboard.press("v")
            expect(selected_images).to_have_count(2)
            page.keyboard.press("v")
            expect(selected_images).to_have_count(0)
            assert len(mutations) == 3

            for key, classification in [("f", "flagged"), ("c", "cleared"), ("r", None)]:
                with page.expect_response(
                    lambda response: "/api/selected-decisions" in response.url
                ):
                    page.keyboard.press(key)
                if classification:
                    expect(
                        page.locator(".thumbnail-selected").get_by_text("Human: " + classification)
                    ).to_have_count(2)
                else:
                    expect(
                        page.locator(".thumbnail-selected").get_by_text("Human:", exact=False)
                    ).to_have_count(0)
                    expect(cards.nth(8).get_by_text("Model: flagged")).to_be_visible()
                    expect(cards.nth(9).get_by_text("Model: cleared")).to_be_visible()
                expect(toolbar.get_by_text("2 selected")).to_have_count(1)
                expect(image_dialog).to_be_visible()
                expect(page.locator("#largeCaption")).to_contain_text("2 of")

            page.get_by_role("button", name="Close", exact=True).click()
            page.evaluate("window.scrollTo(0, 700)")
            y = page.evaluate("window.scrollY")
            page.keyboard.press("x")
            expect(toolbar).to_be_hidden()
            assert page.evaluate("window.scrollY") == y

            second.get_by_role("button", name="Clear", exact=True).focus()
            page.keyboard.press("v")
            expect(second.locator("img")).not_to_have_attribute("src", re.compile(".+"))
            page.evaluate("""() => {
              const unrelated = document.createElement('dialog');
              unrelated.innerHTML = '<button>Unrelated</button>';
              document.body.append(unrelated);
              unrelated.showModal();
            }""")
            page.keyboard.press("v")
            expect(second.locator("img")).not_to_have_attribute("src", re.compile(".+"))
            page.evaluate("document.querySelector('dialog:not(#imageDialog)').close()")

            pending = []
            page.route("**/api/decisions/**", pending.append)
            page.keyboard.press("f")
            expect(page.get_by_text("Saving review…")).to_be_visible()
            page.keyboard.press("c")
            page.keyboard.press("v")
            expect(second.locator("img")).to_have_attribute("src", re.compile("/api/image/"))
            assert len(pending) == 1
            pending[0].continue_()
            expect(second.get_by_text("Human: flagged")).to_be_visible()
            page.unroute("**/api/decisions/**")
            page.get_by_role("button", name="Block Builder").click()
            editorial = page.locator(".editorial-frame").nth(1)
            override = editorial.locator(".editorial-toggle")
            expect(override).to_have_text("CUT · click to KEEP")
            editorial.get_by_role("checkbox").click()
            page.keyboard.press("f")
            page.keyboard.press("c")
            page.keyboard.press("r")
            expect(override).to_have_text("CUT · click to KEEP")
            assert (
                len(
                    [
                        request
                        for request in mutations
                        if "/decisions/" in request.url or "/selected-decisions" in request.url
                    ]
                )
                == 7
            )
        finally:
            server.shutdown()
            thread.join(timeout=5)

    with create_directed_review_server(load_directed_review_session(run), token="test") as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            page.goto(f"http://127.0.0.1:{server.server_port}/?token=test")
            expect(first.get_by_text("Model: flagged")).to_be_visible()
            expect(second.get_by_text("Human: flagged")).to_be_visible()
            expect(page.locator(".labels").get_by_text("Human:", exact=False)).to_have_count(1)
        finally:
            server.shutdown()
            thread.join(timeout=5)
    assert all(frame.image_path.read_bytes() == b"fake-jpeg" for frame in session.frames)
