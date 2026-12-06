import json
from decimal import Decimal

from aeyes.analysis.artifacts import (
    MovieIdentity,
    ProcessingMetadata,
    WindowArtifact,
    write_window_artifact,
)
from aeyes.analysis.movie_run_manifest import (
    append_movie_run_configuration_revision,
    migrate_movie_run_manifest_revisions,
    create_movie_run_manifest,
    finish_movie_run_manifest,
    mark_movie_window_completed,
    reconcile_movie_run_manifest,
    start_movie_window_attempt,
    fail_movie_window_attempt,
    resume_movie_run_manifest,
)
from aeyes.video.timestamps import TimeRange


def _processing():
    return ProcessingMetadata(
        stage="pass1",
        created_at="2026-12-03T12:00:00Z",
        model_id="gemma4:12b",
        prompt_version="iterative-v2",
        response_schema_version="iterative-response-v2",
        sampling={"sample_rate": 6, "decoder": "d3d11va"},
        preprocessing_version="ffmpeg-normalization-v1",
        algorithm_version="pass1-movie-orchestrator-v1",
    )


def _movie():
    return MovieIdentity(
        source_path="E:/Movies/Test.mkv",
        file_size_bytes=123,
        modified_time_ns=456,
        duration_seconds=Decimal("60"),
    )


def _write_matching_artifact(output, *, run_id="reconcile-run", index=0, start="0", end="10",
                             movie=None, processing=None):
    artifact = WindowArtifact(
        run_id=run_id,
        movie=movie or _movie(),
        window_index=index,
        start_seconds=Decimal(start),
        end_seconds=Decimal(end),
        processing=processing or _processing(),
        interactions=(),
        observations=(),
    )
    return write_window_artifact(output, artifact)


def _reconciliation_manifest(output, *, run_id="reconcile-run"):
    return create_movie_run_manifest(
        output / "run-manifest.json",
        run_id=run_id,
        movie=_movie(),
        processing=_processing(),
        analysis_range=TimeRange(Decimal("0"), Decimal("10")),
        expected_windows=[(Decimal("0"), Decimal("10"))],
        configuration={"sample_rate": 6},
    )


def test_movie_manifest_tracks_expected_and_completed_windows(tmp_path):
    output = tmp_path / "run"
    output.mkdir()
    manifest_path = create_movie_run_manifest(
        output / "run-manifest.json",
        run_id="run-001",
        movie=MovieIdentity(
            source_path="E:/Movies/Test.mkv",
            file_size_bytes=123,
            modified_time_ns=456,
            duration_seconds=Decimal("60"),
        ),
        processing=_processing(),
        analysis_range=TimeRange(Decimal("10"), Decimal("40")),
        expected_windows=[
            (Decimal("10"), Decimal("25")),
            (Decimal("22"), Decimal("37")),
            (Decimal("34"), Decimal("40")),
        ],
        configuration={"sample_rate": 6, "cutsheet_enabled": True},
    )
    artifact = _write_matching_artifact(
        output, run_id="run-001", index=0, start="10", end="25"
    )
    cutsheet = output / "cutsheet"
    cutsheet.mkdir()
    (cutsheet / "index.html").write_text("<html></html>", encoding="utf-8")
    (cutsheet / "manifest.json").write_text(
        json.dumps({"schema_version": "1.0", "windows": [0], "frames": []}),
        encoding="utf-8",
    )
    mark_movie_window_completed(manifest_path, window_index=0, artifact_path=artifact)
    data = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert data["status"] == "running"
    assert data["expected_window_count"] == 3
    assert data["completed_window_count"] == 1
    assert data["windows"][0]["status"] == "completed"
    assert data["windows"][0]["artifact"] == "window-000000-00-00-10.json"
    assert [item["status"] for item in data["windows"]] == ["completed", "pending", "pending"]


def test_movie_manifest_refuses_completion_with_pending_windows(tmp_path):
    import pytest
    path = create_movie_run_manifest(
        tmp_path / "run-manifest.json",
        run_id="run-002",
        movie=MovieIdentity(source_path="movie.mkv"),
        processing=_processing(),
        analysis_range=TimeRange(Decimal(0), Decimal(10)),
        expected_windows=[(Decimal(0), Decimal(10))],
        configuration={},
    )
    with pytest.raises(ValueError, match="expected windows remain incomplete"):
        finish_movie_run_manifest(path, status="completed")


def test_movie_manifest_records_failed_and_interrupted_terminal_states(tmp_path):
    for status in ("failed", "interrupted"):
        path = create_movie_run_manifest(
            tmp_path / status / "run-manifest.json",
            run_id=status,
            movie=MovieIdentity(source_path="movie.mkv"),
            processing=_processing(),
            analysis_range=TimeRange(Decimal(0), Decimal(10)),
            expected_windows=[(Decimal(0), Decimal(10))],
            configuration={},
        )
        finish_movie_run_manifest(path, status=status, error="test")
        data = json.loads(path.read_text(encoding="utf-8"))
        assert data["status"] == status
        assert data["error"] == "test"


def test_movie_manifest_refuses_to_complete_window_without_persisted_artifact(tmp_path):
    import pytest
    path = create_movie_run_manifest(
        tmp_path / "run-manifest.json",
        run_id="run-missing-artifact",
        movie=MovieIdentity(source_path="movie.mkv"),
        processing=_processing(),
        analysis_range=TimeRange(Decimal(0), Decimal(10)),
        expected_windows=[(Decimal(0), Decimal(10))],
        configuration={},
    )
    with pytest.raises(FileNotFoundError, match="artifact does not exist"):
        mark_movie_window_completed(path, window_index=0, artifact_path=tmp_path / "missing-window.json")
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["completed_window_count"] == 0
    assert data["windows"][0]["status"] == "pending"
    assert data["windows"][0]["artifact"] is None


def test_reconciliation_recovers_artifact_written_before_manifest_update(tmp_path):
    output = tmp_path / "run"
    output.mkdir()
    manifest = _reconciliation_manifest(output)
    artifact = _write_matching_artifact(output)
    recovered = reconcile_movie_run_manifest(manifest)
    data = json.loads(manifest.read_text(encoding="utf-8"))
    assert recovered == [0]
    assert data["windows"][0]["status"] == "completed"
    assert data["windows"][0]["artifact"] == artifact.name
    assert data["completed_window_count"] == 1
    assert data["status"] == "running"


def test_reconciliation_leaves_pending_window_without_artifact_unchanged(tmp_path):
    output = tmp_path / "run"
    output.mkdir()
    manifest = _reconciliation_manifest(output)
    assert reconcile_movie_run_manifest(manifest) == []
    data = json.loads(manifest.read_text(encoding="utf-8"))
    assert data["windows"][0]["status"] == "pending"
    assert data["completed_window_count"] == 0


def test_reconciliation_closes_running_attempt_when_artifact_is_missing(tmp_path):
    output = tmp_path / "interrupted-attempt"
    output.mkdir()
    manifest = _reconciliation_manifest(output)
    start_movie_window_attempt(manifest, window_index=0)

    assert reconcile_movie_run_manifest(manifest) == []
    data = json.loads(manifest.read_text(encoding="utf-8"))
    attempt = data["windows"][0]["attempts"][0]
    assert data["windows"][0]["status"] == "pending"
    assert attempt["status"] == "interrupted"
    assert attempt["started_at"]
    assert attempt["ended_at"]
    assert "Process ended before the window artifact was published" in attempt["error"]


def test_reconciliation_closes_missing_artifact_attempt_before_revision_supersedes_window(tmp_path):
    output = tmp_path / "interrupted-before-revision"
    output.mkdir()
    manifest = _reconciliation_manifest(output)
    start_movie_window_attempt(manifest, window_index=0)

    # The same reconciliation used to derive a resume boundary must close
    # the stale attempt before the old pending window is superseded.
    from aeyes.analysis.movie_run_manifest import movie_run_resume_boundary

    # A single-window manifest is fully unfinished, so the resume boundary is
    # still the original start and the attempt history is nevertheless closed.
    assert movie_run_resume_boundary(manifest) == Decimal("0")
    data = json.loads(manifest.read_text(encoding="utf-8"))
    attempt = data["windows"][0]["attempts"][0]
    assert attempt["status"] == "interrupted"
    assert attempt["ended_at"]


def test_reconciliation_rejects_corrupt_or_mismatched_orphan_artifact(tmp_path):
    import pytest
    output = tmp_path / "run"
    output.mkdir()
    manifest = _reconciliation_manifest(output)
    artifact_path = output / "window-000000-00-00-00.json"
    artifact_path.write_text("{not valid json", encoding="utf-8")
    with pytest.raises(ValueError, match="artifact is invalid"):
        reconcile_movie_run_manifest(manifest)
    artifact_path.unlink()
    _write_matching_artifact(output, run_id="some-other-run")
    with pytest.raises(ValueError, match="run_id does not match"):
        reconcile_movie_run_manifest(manifest)
    data = json.loads(manifest.read_text(encoding="utf-8"))
    assert data["windows"][0]["status"] == "pending"
    assert data["completed_window_count"] == 0


def test_reconciliation_revalidates_manifest_entries_already_marked_completed(tmp_path):
    import pytest
    output = tmp_path / "run"
    output.mkdir()
    manifest = _reconciliation_manifest(output)
    artifact = _write_matching_artifact(output)
    mark_movie_window_completed(manifest, window_index=0, artifact_path=artifact)
    artifact.write_text("{}", encoding="utf-8")
    with pytest.raises(ValueError, match="artifact is invalid"):
        reconcile_movie_run_manifest(manifest)


def test_initial_manifest_publication_failure_never_leaves_partial_manifest(tmp_path, monkeypatch):
    import pytest
    import aeyes.analysis.movie_run_manifest as manifest_module
    output = tmp_path / "run"
    manifest_path = output / "run-manifest.json"

    def fail_publication(source, destination):
        raise OSError("simulated manifest publication failure")

    monkeypatch.setattr(manifest_module.os, "link", fail_publication)
    with pytest.raises(OSError, match="simulated manifest publication failure"):
        create_movie_run_manifest(
            manifest_path,
            run_id="atomic-create",
            movie=MovieIdentity(source_path="movie.mkv"),
            processing=_processing(),
            analysis_range=TimeRange(Decimal(0), Decimal(10)),
            expected_windows=[(Decimal(0), Decimal(10))],
            configuration={},
        )
    assert not manifest_path.exists()
    assert list(output.iterdir()) == []


def test_initial_manifest_creation_refuses_existing_manifest_without_replacing_it(tmp_path):
    import pytest
    path = tmp_path / "run-manifest.json"
    original = '{"existing": true}\\n'
    path.write_text(original, encoding="utf-8")
    with pytest.raises(FileExistsError, match="already exists"):
        create_movie_run_manifest(
            path,
            run_id="must-not-replace",
            movie=MovieIdentity(source_path="movie.mkv"),
            processing=_processing(),
            analysis_range=TimeRange(Decimal(0), Decimal(10)),
            expected_windows=[(Decimal(0), Decimal(10))],
            configuration={},
        )
    assert path.read_text(encoding="utf-8") == original
    assert sorted(item.name for item in path.parent.iterdir()) == ["run-manifest.json"]


def test_manifest_serialization_failure_does_not_create_manifest_or_temp_file(tmp_path):
    import pytest
    output = tmp_path / "run"
    path = output / "run-manifest.json"
    with pytest.raises(TypeError):
        create_movie_run_manifest(
            path,
            run_id="invalid-json",
            movie=MovieIdentity(source_path="movie.mkv"),
            processing=_processing(),
            analysis_range=TimeRange(Decimal(0), Decimal(10)),
            expected_windows=[(Decimal(0), Decimal(10))],
            configuration={"not_json": object()},
        )
    assert not path.exists()
    assert not output.exists()


def test_manifest_update_publication_failure_preserves_previous_valid_manifest(
    tmp_path, monkeypatch
):
    import pytest
    import aeyes.analysis.movie_run_manifest as manifest_module

    path = create_movie_run_manifest(
        tmp_path / "run" / "run-manifest.json",
        run_id="update-atomicity",
        movie=MovieIdentity(source_path="movie.mkv"),
        processing=_processing(),
        analysis_range=TimeRange(Decimal(0), Decimal(10)),
        expected_windows=[(Decimal(0), Decimal(10))],
        configuration={},
    )
    original = path.read_bytes()

    def fail_replace(source, destination):
        raise OSError("simulated manifest replacement failure")

    monkeypatch.setattr(manifest_module.os, "replace", fail_replace)
    with pytest.raises(OSError, match="simulated manifest replacement failure"):
        finish_movie_run_manifest(path, status="failed", error="simulated")

    assert path.read_bytes() == original
    assert sorted(item.name for item in path.parent.iterdir()) == ["run-manifest.json"]
    # The old manifest remains readable and retains its pre-update state.
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["status"] == "running"
    assert data["error"] is None



def test_movie_manifest_records_ordered_attempt_history_and_failure(tmp_path):
    path = _reconciliation_manifest(tmp_path / "attempt-history")
    first = start_movie_window_attempt(path, window_index=0)
    fail_movie_window_attempt(
        path, window_index=0, error="RuntimeError: model unavailable"
    )
    second = start_movie_window_attempt(path, window_index=0)
    artifact = _write_matching_artifact(tmp_path / "attempt-history")
    mark_movie_window_completed(path, window_index=0, artifact_path=artifact)

    data = json.loads(path.read_text(encoding="utf-8"))
    attempts = data["windows"][0]["attempts"]
    assert (first, second) == (1, 2)
    assert [item["status"] for item in attempts] == ["failed", "completed"]
    assert attempts[0]["error"] == "RuntimeError: model unavailable"
    assert attempts[0]["started_at"] and attempts[0]["ended_at"]
    assert attempts[1]["started_at"] and attempts[1]["ended_at"]
    assert attempts[1]["error"] is None
    assert data["windows"][0]["status"] == "completed"


def test_movie_manifest_does_not_allow_concurrent_attempts_or_retry_completed_window(tmp_path):
    import pytest
    path = _reconciliation_manifest(tmp_path / "attempt-guards")
    start_movie_window_attempt(path, window_index=0)
    with pytest.raises(ValueError, match="already has a running attempt"):
        start_movie_window_attempt(path, window_index=0)
    fail_movie_window_attempt(path, window_index=0, error="failed")
    artifact = _write_matching_artifact(tmp_path / "attempt-guards")
    mark_movie_window_completed(path, window_index=0, artifact_path=artifact)
    with pytest.raises(ValueError, match="already completed"):
        start_movie_window_attempt(path, window_index=0)


def test_reconciliation_closes_running_attempt_when_orphan_artifact_exists(tmp_path):
    output = tmp_path / "attempt-recovery"
    output.mkdir()
    manifest = _reconciliation_manifest(output)
    start_movie_window_attempt(manifest, window_index=0)
    _write_matching_artifact(output)
    assert reconcile_movie_run_manifest(manifest) == [0]
    data = json.loads(manifest.read_text(encoding="utf-8"))
    attempt = data["windows"][0]["attempts"][0]
    assert attempt["status"] == "completed"
    assert attempt["ended_at"]



def test_resume_reconciles_and_returns_only_unfinished_window_indexes(tmp_path):
    output = tmp_path / "resume-run"
    output.mkdir()
    configuration = {"sample_rate": 6, "cutsheet_enabled": False}
    expected = [
        (Decimal("0"), Decimal("10")),
        (Decimal("10"), Decimal("20")),
    ]
    path = create_movie_run_manifest(
        output / "run-manifest.json",
        run_id="resume-run",
        movie=_movie(),
        processing=_processing(),
        analysis_range=TimeRange(Decimal("0"), Decimal("20")),
        expected_windows=expected,
        configuration=configuration,
    )
    artifact = _write_matching_artifact(
        output, run_id="resume-run", index=0, start="0", end="10"
    )
    mark_movie_window_completed(path, window_index=0, artifact_path=artifact)
    finish_movie_run_manifest(path, status="interrupted", error="simulated stop")

    completed = resume_movie_run_manifest(
        path,
        run_id="resume-run",
        movie=_movie(),
        processing=_processing(),
        analysis_range=TimeRange(Decimal("0"), Decimal("20")),
        expected_windows=expected,
        configuration=configuration,
    )
    data = json.loads(path.read_text(encoding="utf-8"))
    assert completed == [0]
    assert data["status"] == "running"
    assert data["completed_at"] is None
    assert data["error"] is None
    assert [window["status"] for window in data["windows"]] == ["completed", "pending"]


def test_resume_rejects_different_movie_without_mutating_manifest(tmp_path):
    import pytest
    path = _reconciliation_manifest(tmp_path / "resume-identity")
    before = path.read_bytes()
    with pytest.raises(ValueError, match="movie identity differs"):
        resume_movie_run_manifest(
            path,
            run_id="reconcile-run",
            movie=MovieIdentity(source_path="different-movie.mkv"),
            processing=_processing(),
            analysis_range=TimeRange(Decimal("0"), Decimal("10")),
            expected_windows=[(Decimal("0"), Decimal("10"))],
            configuration={"sample_rate": 6},
        )
    assert path.read_bytes() == before



def test_reconciliation_requires_configured_cutsheet_before_recovering_orphan_artifact(tmp_path):
    import pytest
    output = tmp_path / "cutsheet-recovery"
    output.mkdir()
    manifest = create_movie_run_manifest(
        output / "run-manifest.json",
        run_id="reconcile-run",
        movie=_movie(),
        processing=_processing(),
        analysis_range=TimeRange(Decimal("0"), Decimal("10")),
        expected_windows=[(Decimal("0"), Decimal("10"))],
        configuration={"sample_rate": 6, "cutsheet_enabled": True},
    )
    _write_matching_artifact(output)
    with pytest.raises(ValueError, match="missing its required cutsheet outputs"):
        reconcile_movie_run_manifest(manifest)

    cutsheet = output / "cutsheet"
    cutsheet.mkdir()
    (cutsheet / "index.html").write_text("<html></html>", encoding="utf-8")
    (cutsheet / "manifest.json").write_text(
        json.dumps({"schema_version": "1.0", "windows": [0], "frames": []}),
        encoding="utf-8",
    )
    assert reconcile_movie_run_manifest(manifest) == [0]



def test_reconciliation_recovers_artifact_after_manifest_callback_failure(tmp_path):
    output = tmp_path / "callback-recovery"
    output.mkdir()
    manifest = _reconciliation_manifest(output)
    start_movie_window_attempt(manifest, window_index=0)
    fail_movie_window_attempt(
        manifest,
        window_index=0,
        error="OSError: manifest update failed after artifact publication",
    )
    _write_matching_artifact(output)
    assert reconcile_movie_run_manifest(manifest) == [0]
    data = json.loads(manifest.read_text(encoding="utf-8"))
    attempt = data["windows"][0]["attempts"][0]
    assert attempt["status"] == "completed"
    assert attempt["error"] is None
    assert attempt["ended_at"]


def test_manifest_starts_with_revision_one_and_stable_window_ids(tmp_path):
    path = create_movie_run_manifest(
        tmp_path / "run-manifest.json",
        run_id="revision-run",
        movie=_movie(),
        processing=_processing(),
        analysis_range=TimeRange(Decimal("0"), Decimal("30")),
        expected_windows=[
            (Decimal("0"), Decimal("15")),
            (Decimal("12"), Decimal("27")),
            (Decimal("24"), Decimal("30")),
        ],
        configuration={"sample_rate": 6},
    )
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["active_configuration_revision"] == 1
    assert data["configuration_revisions"][0]["revision"] == 1
    assert [w["configuration_revision"] for w in data["windows"]] == [1, 1, 1]
    assert [w["window_id"] for w in data["windows"]] == [
        "r1:0:15", "r1:12:27", "r1:24:30"
    ]
    assert data["next_window_index"] == 3


def test_new_configuration_revision_allocates_indexes_without_reusing_old_ids(tmp_path):
    path = create_movie_run_manifest(
        tmp_path / "run-manifest.json",
        run_id="revision-run",
        movie=_movie(),
        processing=_processing(),
        analysis_range=TimeRange(Decimal("0"), Decimal("30")),
        expected_windows=[
            (Decimal("0"), Decimal("15")),
            (Decimal("12"), Decimal("27")),
            (Decimal("24"), Decimal("30")),
        ],
        configuration={"sample_rate": 6},
    )
    before = json.loads(path.read_text(encoding="utf-8"))
    original_windows = [dict(item) for item in before["windows"]]
    finish_movie_run_manifest(path, status="failed", error="stale prior failure")
    failed = json.loads(path.read_text(encoding="utf-8"))
    assert failed["status"] == "failed"
    assert failed["error"] == "stale prior failure"
    assert failed["completed_at"] is not None
    indexes = append_movie_run_configuration_revision(
        path,
        processing=_processing(),
        configuration={"sample_rate": 12, "decoder": "software"},
        resume_boundary=Decimal("12"),
        new_windows=[
            (Decimal("12"), Decimal("20")),
            (Decimal("18"), Decimal("26")),
            (Decimal("24"), Decimal("30")),
        ],
        reason="resume with revised sampling and window layout",
        overrides={"sample_rate": 12, "decoder": "software"},
    )
    after = json.loads(path.read_text(encoding="utf-8"))
    assert indexes == [3, 4, 5]
    assert [w["index"] for w in after["windows"]] == [0, 1, 2, 3, 4, 5]
    assert [w["status"] for w in after["windows"][:3]] == [
        "superseded", "superseded", "superseded"
    ]
    assert [w["superseded_by_revision"] for w in after["windows"][:3]] == [2, 2, 2]
    assert [w["window_id"] for w in after["windows"][:3]] == [
        item["window_id"] for item in original_windows
    ]
    assert len({w["window_id"] for w in after["windows"]}) == 6
    assert [w["configuration_revision"] for w in after["windows"][3:]] == [2, 2, 2]
    assert after["configuration_revisions"][1]["parent_revision"] == 1
    assert after["configuration_revisions"][1]["overrides"]["sample_rate"] == 12
    assert after["active_configuration_revision"] == 2
    assert after["next_window_index"] == 6
    assert after["status"] == "running"
    assert after["error"] is None
    assert after["completed_at"] is None



def test_legacy_manifest_migration_adds_revision_metadata_without_changing_artifact_history(tmp_path):
    path = create_movie_run_manifest(
        tmp_path / "run-manifest.json",
        run_id="legacy-run",
        movie=_movie(),
        processing=_processing(),
        analysis_range=TimeRange(Decimal("0"), Decimal("30")),
        expected_windows=[
            (Decimal("0"), Decimal("15")),
            (Decimal("12"), Decimal("27")),
            (Decimal("24"), Decimal("30")),
        ],
        configuration={"sample_rate": 6},
    )
    data = json.loads(path.read_text(encoding="utf-8"))
    data.pop("configuration_revisions")
    data.pop("active_configuration_revision")
    data.pop("next_window_index")
    for window in data["windows"]:
        window.pop("window_id")
        window.pop("configuration_revision")
    data["windows"][0]["status"] = "completed"
    data["windows"][0]["artifact"] = "window-000000-00-00-00.json"
    path.write_text(json.dumps(data), encoding="utf-8")

    assert migrate_movie_run_manifest_revisions(path) is True
    migrated = json.loads(path.read_text(encoding="utf-8"))
    assert migrated["configuration_revisions"][0]["reason"] == "legacy-schema-1.0-migration"
    assert migrated["active_configuration_revision"] == 1
    assert migrated["next_window_index"] == 3
    assert migrated["windows"][0]["index"] == 0
    assert migrated["windows"][0]["status"] == "completed"
    assert migrated["windows"][0]["artifact"] == "window-000000-00-00-00.json"
    assert [w["configuration_revision"] for w in migrated["windows"]] == [1, 1, 1]
    assert migrate_movie_run_manifest_revisions(path) is False


def test_reconciliation_validates_each_window_against_its_own_configuration_revision(tmp_path):
    output = tmp_path / "run"
    output.mkdir()
    manifest_path = create_movie_run_manifest(
        output / "run-manifest.json",
        run_id="revision-validation",
        movie=_movie(),
        processing=_processing(),
        analysis_range=TimeRange(Decimal("0"), Decimal("10")),
        expected_windows=[
            (Decimal("0"), Decimal("6")),
            (Decimal("5"), Decimal("10")),
        ],
        configuration={"cutsheet_enabled": False, "sample_rate": 6},
    )

    old_artifact = _write_matching_artifact(
        output,
        run_id="revision-validation",
        index=0,
        start="0",
        end="6",
        processing=_processing(),
    )
    mark_movie_window_completed(
        manifest_path,
        window_index=0,
        artifact_path=old_artifact,
    )

    revised_processing = ProcessingMetadata(
        stage="pass1",
        created_at="2026-12-04T12:00:00Z",
        model_id="qwen3-vl:8b-instruct",
        prompt_version="iterative-v3",
        response_schema_version="iterative-response-v3",
        sampling={"sample_rate": 8, "decoder": "software"},
        preprocessing_version="ffmpeg-normalization-v1",
        algorithm_version="pass1-movie-orchestrator-v1",
    )
    allocated = append_movie_run_configuration_revision(
        manifest_path,
        processing=revised_processing,
        configuration={"cutsheet_enabled": False, "sample_rate": 8},
        resume_boundary=Decimal("5"),
        new_windows=[(Decimal("5"), Decimal("10"))],
        reason="test revised model and sampling",
        overrides={"model": "qwen3-vl:8b-instruct", "sample_rate": 8},
    )
    assert allocated == [2]

    new_artifact = _write_matching_artifact(
        output,
        run_id="revision-validation",
        index=2,
        start="5",
        end="10",
        processing=revised_processing,
    )
    mark_movie_window_completed(
        manifest_path,
        window_index=2,
        artifact_path=new_artifact,
    )

    assert reconcile_movie_run_manifest(manifest_path) == []
    data = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert data["windows"][0]["status"] == "completed"
    assert data["windows"][1]["status"] == "superseded"
    assert data["windows"][2]["status"] == "completed"
    assert data["completed_window_count"] == 1
    assert data["active_configuration_revision"] == 2
