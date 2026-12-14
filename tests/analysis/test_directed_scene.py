import hashlib
import json
import re
from decimal import Decimal
from fractions import Fraction
from pathlib import Path
from types import SimpleNamespace

import numpy as np

from aeyes.analysis.directed_review import load_directed_review_session
from aeyes.analysis.directed_scene import (
    prepare_directed_scene_archive,
    run_directed_scene_assessment,
)


def _scene_spec(path: Path):
    payload = {
        "schema_version": "1.0.0",
        "scene": {
            "id": "test-scene",
            "title": "Test scene",
            "start_seconds": 1,
            "end_seconds": 2,
            "description": "People in a room; a specified wall picture may be visible.",
            "filters": [
                {
                    "category": "nudity",
                    "instructions": "Flag frames where the specified wall picture is visible.",
                    "exclusions": ["Do not infer visibility from another frame."],
                }
            ],
        },
    }
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def _fake_frames(_media, schedule, _decoder):
    for index, target in enumerate(schedule.targets):
        timestamp = Decimal(target.numerator) / Decimal(target.denominator)
        yield SimpleNamespace(
            index=index,
            requested_timestamp=timestamp,
            timestamp=timestamp,
            pts=index * 250 + 1000,
            time_base=Fraction(1, 1000),
            image=np.zeros((720, 1280, 3), dtype=np.uint8),
        )


def test_prepare_archive_decodes_only_explicit_schedule_and_persists_canonical_jpegs(
    tmp_path, monkeypatch
):
    import aeyes.analysis.directed_scene as module

    media = tmp_path / "movie.mkv"
    media.write_bytes(b"test movie bytes")
    spec_path = _scene_spec(tmp_path / "scene.json")
    monkeypatch.setattr(
        module,
        "probe_media",
        lambda _path: SimpleNamespace(primary_video=object(), duration=Decimal(10)),
    )
    calls = []
    monkeypatch.setattr(
        module,
        "iter_scheduled_frames",
        lambda media_path, schedule, decoder: (
            calls.append((media_path, schedule, decoder)) or _fake_frames(media_path, schedule, decoder)
        ),
    )

    manifest_path = prepare_directed_scene_archive(
        media,
        spec_path,
        tmp_path / "experiment",
        fps=4,
        decoder="software",
    )
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

    assert len(calls) == 1
    assert calls[0][2] == "software"
    assert len(manifest["frames"]) == 4
    assert [frame["requested_timestamp"] for frame in manifest["frames"]] == [
        "1",
        "1.25",
        "1.5",
        "1.75",
    ]
    assert all((tmp_path / "experiment" / frame["image_path"]).is_file() for frame in manifest["frames"])
    assert all(frame["width"] == 1280 and frame["height"] == 720 for frame in manifest["frames"])
    assert all(
        frame["image_sha256"]
        == hashlib.sha256((tmp_path / "experiment" / frame["image_path"]).read_bytes()).hexdigest()
        for frame in manifest["frames"]
    )



def test_archive_hash_mismatch_is_rejected_before_model_request(tmp_path, monkeypatch):
    import aeyes.analysis.directed_scene as module

    media = tmp_path / "movie.mkv"
    media.write_bytes(b"test movie bytes")
    spec_path = _scene_spec(tmp_path / "scene.json")
    monkeypatch.setattr(
        module,
        "probe_media",
        lambda _path: SimpleNamespace(primary_video=object(), duration=Decimal(10)),
    )
    monkeypatch.setattr(module, "iter_scheduled_frames", _fake_frames)
    archive_manifest = prepare_directed_scene_archive(
        media, spec_path, tmp_path / "experiment", fps=4, decoder="software"
    )
    manifest = json.loads(archive_manifest.read_text(encoding="utf-8"))
    image_path = archive_manifest.parent / manifest["frames"][0]["image_path"]
    image_path.write_bytes(image_path.read_bytes() + b"tampered")

    class AnalyzerMustNotRun:
        def __init__(self, **_kwargs):
            raise AssertionError("Model client must not be created for a corrupt archive.")

    monkeypatch.setattr(module, "LocalOllamaAnalyzer", AnalyzerMustNotRun)
    try:
        run_directed_scene_assessment(
            archive_manifest,
            archive_manifest.parent / "runs" / "qwen-batch2",
            model="qwen-test",
            batch_size=2,
        )
    except module.DirectedSceneError as exc:
        assert "integrity check failed" in str(exc)
    else:
        raise AssertionError("Expected modified archived JPEG to be rejected.")


def test_legacy_archive_without_image_hashes_remains_usable(tmp_path, monkeypatch):
    import aeyes.analysis.directed_scene as module

    media = tmp_path / "movie.mkv"
    media.write_bytes(b"test movie bytes")
    spec_path = _scene_spec(tmp_path / "scene.json")
    monkeypatch.setattr(
        module,
        "probe_media",
        lambda _path: SimpleNamespace(primary_video=object(), duration=Decimal(10)),
    )
    monkeypatch.setattr(module, "iter_scheduled_frames", _fake_frames)
    archive_manifest = prepare_directed_scene_archive(
        media, spec_path, tmp_path / "experiment", fps=4, decoder="software"
    )
    manifest = json.loads(archive_manifest.read_text(encoding="utf-8"))
    for frame in manifest["frames"]:
        frame.pop("image_sha256", None)
    archive_manifest.write_text(json.dumps(manifest), encoding="utf-8")

    class SuccessfulAnalyzer:
        def __init__(self, **_kwargs):
            pass

        def check_available(self):
            return None

        def _request_json(self, _method, _path, payload):
            frame_ids = re.findall(
                r"frame_id=(frame_\d+)", payload["messages"][1]["content"]
            )
            return {
                "message": {
                    "content": json.dumps(
                        {
                            "frame_assessments": [
                                {
                                    "frame_id": frame_id,
                                    "visible": False,
                                    "reason": "No qualifying target is visible.",
                                }
                                for frame_id in frame_ids
                            ]
                        }
                    )
                }
            }

    monkeypatch.setattr(module, "LocalOllamaAnalyzer", SuccessfulAnalyzer)
    for batch_size in (12, 16):
        run_directory = archive_manifest.parent / "runs" / f"legacy-batch{batch_size}"
        run_manifest = run_directed_scene_assessment(
            archive_manifest,
            run_directory,
            model="qwen-test",
            batch_size=batch_size,
        )
        result = json.loads(run_manifest.read_text(encoding="utf-8"))
        assert result["status"] == "completed"
        assert result["analysis"]["batch_size"] == batch_size
        assert result["counts"]["cleared"] == 4

def test_assessment_reuses_archive_and_records_every_frame_classification(tmp_path, monkeypatch):
    import aeyes.analysis.directed_scene as module

    media = tmp_path / "movie.mkv"
    media.write_bytes(b"test movie bytes")
    spec_path = _scene_spec(tmp_path / "scene.json")
    monkeypatch.setattr(
        module,
        "probe_media",
        lambda _path: SimpleNamespace(primary_video=object(), duration=Decimal(10)),
    )
    monkeypatch.setattr(module, "iter_scheduled_frames", _fake_frames)
    archive_manifest = prepare_directed_scene_archive(
        media,
        spec_path,
        tmp_path / "experiment",
        fps=4,
        decoder="software",
    )

    class FakeAnalyzer:
        def __init__(self, *, model, **_kwargs):
            self.model = model
            self.request_count = 0

        def check_available(self):
            return None

        def _request_json(self, _method, _path, payload):
            self.request_count += 1
            user_prompt = payload["messages"][1]["content"]
            frame_ids = re.findall(r"frame_id=(frame_\d+)", user_prompt)
            assessments = [
                {
                    "frame_id": frame_id,
                    "visible": frame_id.endswith(("1", "3")),
                    "reason": (
                        "The specified wall picture is visible."
                        if frame_id.endswith(("1", "3"))
                        else "No qualifying wall picture is visible."
                    ),
                }
                for frame_id in frame_ids
            ]
            return {"message": {"content": json.dumps({"frame_assessments": assessments})}}

    monkeypatch.setattr(module, "LocalOllamaAnalyzer", FakeAnalyzer)
    run_directory = tmp_path / "experiment" / "runs" / "qwen-batch2"
    manifest_path = run_directed_scene_assessment(
        archive_manifest,
        run_directory,
        model="qwen-test",
        batch_size=2,
    )
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

    assert manifest["status"] == "completed"
    assert manifest["analysis"]["batch_size"] == 2
    assert manifest["counts"] == {"flagged": 2, "cleared": 2, "unassessed": 0}
    assert len(manifest["batch_results"]) == 2
    assert all((run_directory / item["artifact"]).is_file() for item in manifest["batch_results"])
    session = load_directed_review_session(run_directory)
    assert len(session.frames) == 4
    assert [frame.model_classification for frame in session.frames] == [
        "flagged",
        "cleared",
        "flagged",
        "cleared",
    ]
    assert all(frame.image_path.is_file() for frame in session.frames)

    second_run = tmp_path / "experiment" / "runs" / "qwen-batch4"
    second_manifest_path = run_directed_scene_assessment(
        archive_manifest,
        second_run,
        model="qwen-test",
        batch_size=4,
    )
    second_session = load_directed_review_session(second_run)
    assert len(json.loads(second_manifest_path.read_text(encoding="utf-8"))["frames"]) == 4
    assert [frame.frame_key for frame in second_session.frames] == [
        frame.frame_key for frame in session.frames
    ]


def test_model_response_contract_rejects_missing_or_reordered_frames():
    from aeyes.analysis.directed_scene import DirectedSceneError, _parse_assessment

    expected = ["frame_000001", "frame_000002"]
    valid = json.dumps(
        {
            "frame_assessments": [
                {"frame_id": expected[0], "visible": True, "reason": "Target visible."},
                {"frame_id": expected[1], "visible": False, "reason": "Target absent."},
            ]
        }
    )
    assert len(_parse_assessment(valid, expected)) == 2

    invalid = json.dumps(
        {
            "frame_assessments": [
                {"frame_id": expected[1], "visible": True, "reason": "Target visible."},
                {"frame_id": expected[0], "visible": False, "reason": "Target absent."},
            ]
        }
    )
    try:
        _parse_assessment(invalid, expected)
    except DirectedSceneError as exc:
        assert "unexpected frame_id" in str(exc)
    else:
        raise AssertionError("Expected reordered frame assessments to be rejected.")


def test_failed_model_batch_is_retried_with_same_model_before_completion(tmp_path, monkeypatch):
    import aeyes.analysis.directed_scene as module

    media = tmp_path / "movie.mkv"
    media.write_bytes(b"test movie bytes")
    spec_path = _scene_spec(tmp_path / "scene.json")
    monkeypatch.setattr(
        module,
        "probe_media",
        lambda _path: SimpleNamespace(primary_video=object(), duration=Decimal(10)),
    )
    monkeypatch.setattr(module, "iter_scheduled_frames", _fake_frames)
    archive_manifest = prepare_directed_scene_archive(
        media,
        spec_path,
        tmp_path / "experiment",
        fps=4,
        decoder="software",
    )

    attempt_payloads = []

    class FailingFirstBatchAnalyzer:
        def __init__(self, **_kwargs):
            self.request_count = 0

        def check_available(self):
            return None

        def _request_json(self, _method, _path, payload):
            attempt_payloads.append(payload)
            self.request_count += 1
            if self.request_count == 1:
                raise RuntimeError("simulated Ollama request failure")
            frame_ids = re.findall(r"frame_id=(frame_\d+)", payload["messages"][1]["content"])
            assessments = [
                {
                    "frame_id": frame_id,
                    "visible": False,
                    "reason": "No qualifying wall picture is visible.",
                }
                for frame_id in frame_ids
            ]
            return {"message": {"content": json.dumps({"frame_assessments": assessments})}}

    monkeypatch.setattr(module, "LocalOllamaAnalyzer", FailingFirstBatchAnalyzer)
    run_directory = tmp_path / "experiment" / "runs" / "qwen-failed-batch"
    manifest_path = run_directed_scene_assessment(
        archive_manifest,
        run_directory,
        model="qwen-test",
        batch_size=2,
    )
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

    assert manifest["status"] == "completed"
    assert manifest["counts"] == {"flagged": 0, "cleared": 4, "unassessed": 0}
    first_batch = manifest["batch_results"][0]
    assert first_batch["status"] == "completed"
    assert len(first_batch["attempts"]) == 2
    assert first_batch["attempts"][0]["status"] == "failed"
    assert first_batch["attempts"][0]["failure_kind"] == "request"
    assert first_batch["attempts"][1]["status"] == "completed"
    assert first_batch["successful_attempt_number"] == 2
    assert manifest["batch_results"][1]["status"] == "completed"
    assert manifest["reliability"]["automatic_retry_success_count"] == 1
    assert manifest["reliability"]["response_failure_count"] == 1
    assert attempt_payloads[0]["model"] == attempt_payloads[1]["model"] == "qwen-test"
    assert attempt_payloads[0]["messages"] == attempt_payloads[1]["messages"]
    assert attempt_payloads[0]["messages"][1]["images"] == attempt_payloads[1]["messages"][1]["images"]
    session = load_directed_review_session(run_directory)
    assert [frame.model_classification for frame in session.frames] == [
        "cleared",
        "cleared",
        "cleared",
        "cleared",
    ]


def test_malformed_response_preserves_raw_content_and_assessment_counts(tmp_path, monkeypatch):
    import aeyes.analysis.directed_scene as module

    media = tmp_path / "movie.mkv"
    media.write_bytes(b"test movie bytes")
    spec_path = _scene_spec(tmp_path / "scene.json")
    monkeypatch.setattr(
        module,
        "probe_media",
        lambda _path: SimpleNamespace(primary_video=object(), duration=Decimal(10)),
    )
    monkeypatch.setattr(module, "iter_scheduled_frames", _fake_frames)
    archive_manifest = prepare_directed_scene_archive(
        media,
        spec_path,
        tmp_path / "experiment",
        fps=4,
        decoder="software",
    )
    raw_content = json.dumps(
        {
            "frame_assessments": [
                {
                    "frame_id": "frame_000001",
                    "visible": True,
                    "reason": "The target is visible.",
                }
            ]
        }
    )

    class ShortResponseAnalyzer:
        def __init__(self, **_kwargs):
            pass

        def check_available(self):
            return None

        def _request_json(self, _method, _path, _payload):
            return {
                "message": {"content": raw_content},
                "done": True,
                "done_reason": "stop",
                "eval_count": 123,
            }

    monkeypatch.setattr(module, "LocalOllamaAnalyzer", ShortResponseAnalyzer)
    run_directory = tmp_path / "experiment" / "runs" / "qwen-short-response"
    manifest_path = run_directed_scene_assessment(
        archive_manifest,
        run_directory,
        model="qwen-test",
        batch_size=2,
    )
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    batch_result = manifest["batch_results"][0]
    response_path = run_directory / batch_result["artifact"]
    response_record = json.loads(response_path.read_text(encoding="utf-8"))

    assert manifest["status"] == "completed_with_unassessed"
    assert manifest["counts"] == {"flagged": 0, "cleared": 0, "unassessed": 4}
    assert batch_result["expected_assessment_count"] == 2
    assert batch_result["actual_assessment_count"] == 1
    assert batch_result["response_received"] is True
    assert len(batch_result["attempts"]) == 2
    assert all(attempt["status"] == "failed" for attempt in batch_result["attempts"])
    assert "contains 1 frame assessments; expected 2" in batch_result["error"]
    assert response_record["raw_response_content"] == raw_content
    assert response_record["ollama_metadata"] == {
        "done": True,
        "done_reason": "stop",
        "eval_count": 123,
    }
    assert response_record["expected_assessment_count"] == 2
    assert response_record["actual_assessment_count"] == 1


def test_resume_retries_only_unresolved_batches_and_preserves_attempt_history(tmp_path, monkeypatch):
    import aeyes.analysis.directed_scene as module

    media = tmp_path / "movie.mkv"
    media.write_bytes(b"test movie bytes")
    spec_path = _scene_spec(tmp_path / "scene.json")
    monkeypatch.setattr(
        module,
        "probe_media",
        lambda _path: SimpleNamespace(primary_video=object(), duration=Decimal(10)),
    )
    monkeypatch.setattr(module, "iter_scheduled_frames", _fake_frames)
    archive_manifest = prepare_directed_scene_archive(
        media,
        spec_path,
        tmp_path / "experiment",
        fps=4,
        decoder="software",
    )
    # Simulate the original pre-hash archive format; resume must remain compatible.
    legacy_manifest = json.loads(archive_manifest.read_text(encoding="utf-8"))
    for frame in legacy_manifest["frames"]:
        frame.pop("image_sha256", None)
    archive_manifest.write_text(json.dumps(legacy_manifest), encoding="utf-8")
    calls = {"initial": 0, "resume": 0}

    class InitiallyFailingAnalyzer:
        def __init__(self, **_kwargs):
            pass

        def check_available(self):
            return None

        def _request_json(self, _method, _path, _payload):
            calls["initial"] += 1
            if calls["initial"] <= 2:
                raise RuntimeError("simulated persistent first-batch failure")
            return _valid_response(_payload)

    def _valid_response(payload):
        prompt = payload["messages"][1]["content"]
        frame_ids = re.findall(r"frame_id=(frame_\d+)", prompt)
        assessments = [
            {
                "frame_id": frame_id,
                "visible": False,
                "reason": "No qualifying wall picture is visible.",
            }
            for frame_id in frame_ids
        ]
        return {"message": {"content": json.dumps({"frame_assessments": assessments})}}

    monkeypatch.setattr(module, "LocalOllamaAnalyzer", InitiallyFailingAnalyzer)
    run_directory = tmp_path / "experiment" / "runs" / "qwen-resume"
    first_manifest_path = run_directed_scene_assessment(
        archive_manifest,
        run_directory,
        model="qwen-test",
        batch_size=2,
    )
    first_manifest = json.loads(first_manifest_path.read_text(encoding="utf-8"))
    assert first_manifest["status"] == "completed_with_unassessed"
    assert first_manifest["batch_results"][0]["status"] == "failed"
    assert first_manifest["batch_results"][1]["status"] == "completed"
    assert len(first_manifest["batch_results"][0]["attempts"]) == 2

    class ResumeAnalyzer:
        def __init__(self, **_kwargs):
            pass

        def check_available(self):
            return None

        def _request_json(self, _method, _path, payload):
            calls["resume"] += 1
            return _valid_response(payload)

    monkeypatch.setattr(module, "LocalOllamaAnalyzer", ResumeAnalyzer)
    resumed_manifest_path = run_directed_scene_assessment(
        archive_manifest,
        run_directory,
        model="qwen-test",
        batch_size=2,
        resume=True,
    )
    resumed = json.loads(resumed_manifest_path.read_text(encoding="utf-8"))

    assert calls["resume"] == 1
    assert resumed["status"] == "completed"
    assert resumed["counts"] == {"flagged": 0, "cleared": 4, "unassessed": 0}
    assert len(resumed["batch_results"][0]["attempts"]) == 3
    assert resumed["batch_results"][0]["attempts"][2]["session_number"] == 2
    assert len(resumed["batch_results"][1]["attempts"]) == 1
    assert resumed["batch_results"][0]["successful_attempt_number"] == 3
    assert resumed["reliability"]["resume_retry_success_count"] == 1
    assert len(resumed["sessions"]) == 2
    assert resumed["sessions"][1]["resumed"] is True


def test_resume_rejects_changed_model_or_batch_size(tmp_path, monkeypatch):
    import aeyes.analysis.directed_scene as module

    media = tmp_path / "movie.mkv"
    media.write_bytes(b"test movie bytes")
    spec_path = _scene_spec(tmp_path / "scene.json")
    monkeypatch.setattr(
        module,
        "probe_media",
        lambda _path: SimpleNamespace(primary_video=object(), duration=Decimal(10)),
    )
    monkeypatch.setattr(module, "iter_scheduled_frames", _fake_frames)
    archive_manifest = prepare_directed_scene_archive(
        media,
        spec_path,
        tmp_path / "experiment",
        fps=4,
        decoder="software",
    )

    class SuccessfulAnalyzer:
        def __init__(self, **_kwargs):
            pass

        def check_available(self):
            return None

        def _request_json(self, _method, _path, payload):
            prompt = payload["messages"][1]["content"]
            frame_ids = re.findall(r"frame_id=(frame_\d+)", prompt)
            return {
                "message": {
                    "content": json.dumps(
                        {
                            "frame_assessments": [
                                {
                                    "frame_id": frame_id,
                                    "visible": False,
                                    "reason": "No qualifying wall picture is visible.",
                                }
                                for frame_id in frame_ids
                            ]
                        }
                    )
                }
            }

    monkeypatch.setattr(module, "LocalOllamaAnalyzer", SuccessfulAnalyzer)
    run_directory = tmp_path / "experiment" / "runs" / "qwen-immutable"
    run_directed_scene_assessment(
        archive_manifest,
        run_directory,
        model="qwen-test",
        batch_size=2,
    )
    try:
        run_directed_scene_assessment(
            archive_manifest,
            run_directory,
            model="other-model",
            batch_size=2,
            resume=True,
        )
    except module.DirectedSceneError as exc:
        assert "model, batch size" in str(exc)
    else:
        raise AssertionError("Expected resume with a different model to be rejected.")

    try:
        run_directed_scene_assessment(
            archive_manifest,
            run_directory,
            model="qwen-test",
            batch_size=4,
            resume=True,
        )
    except module.DirectedSceneError as exc:
        assert "model, batch size" in str(exc)
    else:
        raise AssertionError("Expected resume with a different batch size to be rejected.")

def test_resume_migrates_legacy_batch_records_and_retries_only_failed_batch(
    tmp_path, monkeypatch
):
    import aeyes.analysis.directed_scene as module

    media = tmp_path / "movie.mkv"
    media.write_bytes(b"test movie bytes")
    spec_path = _scene_spec(tmp_path / "scene.json")
    monkeypatch.setattr(
        module,
        "probe_media",
        lambda _path: SimpleNamespace(primary_video=object(), duration=Decimal(10)),
    )
    monkeypatch.setattr(module, "iter_scheduled_frames", _fake_frames)
    archive_manifest = prepare_directed_scene_archive(
        media,
        spec_path,
        tmp_path / "experiment",
        fps=4,
        decoder="software",
    )

    initial_calls = 0

    def _valid_response(payload):
        prompt = payload["messages"][1]["content"]
        frame_ids = re.findall(r"frame_id=(frame_\\d+)", prompt)
        return {
            "message": {
                "content": json.dumps(
                    {
                        "frame_assessments": [
                            {
                                "frame_id": frame_id,
                                "visible": False,
                                "reason": "No qualifying wall picture is visible.",
                            }
                            for frame_id in frame_ids
                        ]
                    }
                )
            }
        }

    class InitiallyFailingAnalyzer:
        def __init__(self, **_kwargs):
            pass

        def check_available(self):
            return None

        def _request_json(self, _method, _path, payload):
            nonlocal initial_calls
            initial_calls += 1
            if initial_calls <= 2:
                raise RuntimeError("simulated legacy batch failure")
            return _valid_response(payload)

    monkeypatch.setattr(module, "LocalOllamaAnalyzer", InitiallyFailingAnalyzer)
    run_directory = archive_manifest.parent / "runs" / "qwen-legacy-resume"
    manifest_path = run_directed_scene_assessment(
        archive_manifest,
        run_directory,
        model="qwen-test",
        batch_size=2,
    )
    original = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert [item["status"] for item in original["batch_results"]] == [
        "failed",
        "completed",
    ]

    # Convert the modern fixture to the exact legacy batch-record shape:
    # frame membership remains on frame.batch_index, not batch_results.frame_ids.
    for index, batch in enumerate(original["batch_results"]):
        batch.pop("frame_ids")
        batch.pop("attempts")
        for key in (
            "last_attempt_number",
            "expected_assessment_count",
            "actual_assessment_count",
            "response_received",
            "last_failure_kind",
            "successful_attempt_number",
            "error",
        ):
            batch.pop(key, None)
        batch["artifact"] = f"responses/batch-{index + 1:04d}.json"
    original.pop("sessions")
    for response_path in (run_directory / "responses").glob(
        "batch-*-attempt-*.json"
    ):
        response_path.unlink()
    manifest_path.write_text(json.dumps(original), encoding="utf-8")

    resume_calls = 0

    class ResumeAnalyzer:
        def __init__(self, **_kwargs):
            pass

        def check_available(self):
            return None

        def _request_json(self, _method, _path, payload):
            nonlocal resume_calls
            resume_calls += 1
            return _valid_response(payload)

    monkeypatch.setattr(module, "LocalOllamaAnalyzer", ResumeAnalyzer)
    resumed_path = run_directed_scene_assessment(
        archive_manifest,
        run_directory,
        model="qwen-test",
        batch_size=2,
        resume=True,
    )
    resumed = json.loads(resumed_path.read_text(encoding="utf-8"))

    assert resume_calls == 1
    assert resumed["status"] == "completed"
    assert resumed["counts"] == {"flagged": 0, "cleared": 4, "unassessed": 0}
    assert [item["frame_ids"] for item in resumed["batch_results"]] == [
        ["frame_000001", "frame_000002"],
        ["frame_000003", "frame_000004"],
    ]
    assert [item["status"] for item in resumed["batch_results"]] == [
        "completed",
        "completed",
    ]
    assert len(resumed["batch_results"][0]["attempts"]) == 1
    assert resumed["batch_results"][0]["attempts"][0]["attempt_number"] == 1
    assert resumed["batch_results"][1]["attempts"] == []
    assert len(resumed["sessions"]) == 1
    assert resumed["sessions"][0]["resumed"] is True
