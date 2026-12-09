import json
from dataclasses import replace
from decimal import Decimal
from types import SimpleNamespace

import pytest

from aeyes.analysis.artifacts import (
    ProcessingMetadata,
    WindowArtifact,
    write_window_artifact,
)
from aeyes.analysis.movie_orchestrator import (
    MovieAnalysisConfig,
    analyze_movie_pass1,
)
from aeyes.analysis.windows import AnalysisWindow
from aeyes.video.probe import MediaInfo, VideoStreamInfo
from aeyes.video.timestamps import TimeRange


def _processing():
    return ProcessingMetadata(
        stage="pass1",
        created_at="2026-12-03T12:00:00Z",
        model_id="gemma4:12b",
        prompt_version="pass1-v1",
        response_schema_version="iterative-v2",
        sampling={"sample_rate": 6, "window_seconds": "15", "overlap_seconds": "3"},
        preprocessing_version="hdr-sdr-v1",
        algorithm_version="pass1-v1",
    )


def _media(path, duration=Decimal(30)):
    return MediaInfo(
        path=path,
        duration=duration,
        format_name="matroska,webm",
        size_bytes=1000,
        bit_rate=100000,
        video_streams=(
            VideoStreamInfo(
                index=0,
                codec="hevc",
                width=3840,
                height=2160,
                frame_rate=None,
                nominal_frame_rate=None,
                pixel_format="yuv420p10le",
                color_transfer="smpte2084",
                color_primaries="bt2020",
                color_space="bt2020nc",
                bits_per_raw_sample=10,
            ),
        ),
        audio_streams=(),
    )


def _config(tmp_path, **overrides):
    values = {
        "output_directory": tmp_path / "pass1",
        "run_id": "run-001",
        "processing": _processing(),
    }
    values.update(overrides)
    return MovieAnalysisConfig(**values)


def _mark_fake_cutsheet_complete(output_directory, window_index):
    cutsheet = output_directory / "cutsheet"
    cutsheet.mkdir(parents=True, exist_ok=True)
    manifest_path = cutsheet / "manifest.json"
    existing = (
        json.loads(manifest_path.read_text(encoding="utf-8"))
        if manifest_path.exists()
        else {"schema_version": "1.0", "windows": [], "frames": []}
    )
    existing["windows"] = sorted(set(existing["windows"]) | {window_index})
    manifest_path.write_text(json.dumps(existing), encoding="utf-8")
    (cutsheet / "index.html").write_text("<html></html>", encoding="utf-8")


def _patch_pipeline(monkeypatch, captured):
    def fake_sampler(path, time_range, sample_rate, decoder):
        captured["sampler"] = (path, time_range, sample_rate, decoder)
        return iter(())

    def fake_metadata_sampler(path, schedule, decoder):
        captured["metadata_sampler"] = (path, schedule, decoder)
        return iter(())

    def fake_windows(frames, movie_duration, window_seconds, overlap_seconds, **kwargs):
        captured["windows"] = (frames, movie_duration, window_seconds, overlap_seconds, kwargs)
        return iter(())

    def fake_selective_windows(
        path, metadata_windows, *, decoder, image_budget, max_images_per_batch
    ):
        captured["selective_windows"] = (
            path,
            metadata_windows,
            decoder,
            image_budget,
            max_images_per_batch,
        )
        return iter(())

    def fake_analysis(
        windows,
        analyzer,
        provider,
        artifact_config,
        *,
        on_window_complete,
        on_attempt_start=None,
        on_attempt_failure=None,
    ):
        captured["analysis"] = (windows, analyzer, provider, artifact_config)
        _, _, window_seconds, overlap_seconds, bounds = captured["windows"]
        stride = window_seconds - overlap_seconds
        start = bounds["start_seconds"]
        end = bounds["end_seconds"]
        completed = []
        index = 0
        while start < end:
            window_end = min(start + window_seconds, end)
            if on_attempt_start is not None:
                on_attempt_start(index)
            artifact = WindowArtifact(
                run_id=artifact_config.run_id,
                movie=artifact_config.movie,
                window_index=index,
                start_seconds=start,
                end_seconds=window_end,
                processing=artifact_config.processing,
                interactions=(),
                observations=(),
            )
            write_window_artifact(artifact_config.output_directory, artifact)
            _mark_fake_cutsheet_complete(artifact_config.output_directory, index)
            on_window_complete(SimpleNamespace(window_index=index))
            completed.append(SimpleNamespace(window_index=index))
            if window_end >= end:
                break
            index += 1
            start += stride
        return SimpleNamespace(
            windows=tuple(completed), findings=(), candidates=(), observations=()
        )

    monkeypatch.setattr(
        "aeyes.analysis.movie_orchestrator.iter_sampled_frames",
        fake_sampler,
    )
    monkeypatch.setattr(
        "aeyes.analysis.movie_orchestrator.iter_scheduled_frame_metadata",
        fake_metadata_sampler,
    )
    monkeypatch.setattr("aeyes.analysis.movie_orchestrator.iter_analysis_windows", fake_windows)
    monkeypatch.setattr(
        "aeyes.analysis.movie_orchestrator.iter_selective_analysis_windows",
        fake_selective_windows,
    )
    monkeypatch.setattr(
        "aeyes.analysis.movie_orchestrator.analyze_windows_iteratively_with_artifacts",
        fake_analysis,
    )


def test_movie_orchestrator_defaults_to_full_movie_range(tmp_path, monkeypatch):
    source = tmp_path / "movie.mkv"
    source.write_bytes(b"local movie placeholder")
    media = _media(source)
    captured = {}
    monkeypatch.setattr(
        "aeyes.analysis.movie_orchestrator.probe_media",
        lambda path, ffprobe_path=None: media,
    )
    _patch_pipeline(monkeypatch, captured)

    result = analyze_movie_pass1(source, object(), object(), _config(tmp_path))

    sampled_path, schedule, decoder = captured["metadata_sampler"]
    assert sampled_path == source.resolve()
    assert schedule.time_range.start == Decimal(0)
    assert schedule.time_range.end == Decimal(30)
    assert len(schedule.targets) == 180
    assert decoder == "d3d11va"
    selective_path, metadata_windows, selective_decoder, image_budget, batch_limit = captured[
        "selective_windows"
    ]
    assert selective_path == source.resolve()
    assert metadata_windows == ()
    assert selective_decoder == "d3d11va"
    assert image_budget == 12
    assert batch_limit == 32
    _, duration, window_seconds, overlap_seconds, bounds = captured["windows"]
    assert duration == Decimal(30)
    assert window_seconds == Decimal(15)
    assert overlap_seconds == Decimal(3)
    assert bounds == {"start_seconds": Decimal(0), "end_seconds": Decimal(30)}
    assert result.analysis_range.start == Decimal(0)
    assert result.analysis_range.end == Decimal(30)
    assert result.completed_window_count == 3
    manifest = json.loads(
        (result.output_directory / "run-manifest.json").read_text(encoding="utf-8")
    )
    assert manifest["status"] == "completed"
    assert manifest["expected_window_count"] == 3
    assert manifest["completed_window_count"] == 3
    assert all(window["status"] == "completed" for window in manifest["windows"])
    assert all(window["artifact"] for window in manifest["windows"])
    summary = json.loads((result.output_directory / "run-summary.json").read_text(encoding="utf-8"))
    assert manifest["status"] == "completed"
    assert summary["completed_windows"] == manifest["completed_window_count"] == 3
    assert summary["run_id"] == manifest["run_id"]
    assert summary["timing"]["run_started_at"]
    assert summary["timing"]["analysis_finished_at"]
    assert summary["timing"]["total_elapsed_seconds"] >= 0
    assert summary["timing"]["metadata_prepass_seconds"] >= 0
    assert summary["timing"]["window_processing_seconds"] >= 0
    assert summary["timing"]["total_elapsed_scope"].startswith("orchestration entry")
    assert summary["timing"]["window_processing_includes"] == [
        "selective image transfer and normalization",
        "iterative model analysis",
        "window artifact and cutsheet persistence",
    ]


@pytest.mark.parametrize(
    ("range_end", "expected_ranges"),
    [
        (
            Decimal(87),
            [(Decimal(60), Decimal(75)), (Decimal(72), Decimal(87))],
        ),
        (
            Decimal(88),
            [
                (Decimal(60), Decimal(75)),
                (Decimal(72), Decimal(87)),
                (Decimal(84), Decimal(88)),
            ],
        ),
    ],
)
def test_movie_orchestrator_manifest_matches_final_window_ownership(
    tmp_path, monkeypatch, range_end, expected_ranges
):
    source = tmp_path / "movie.mkv"
    source.write_bytes(b"local movie placeholder")
    media = _media(source, duration=Decimal(100))
    captured = {}
    monkeypatch.setattr(
        "aeyes.analysis.movie_orchestrator.probe_media",
        lambda path, ffprobe_path=None: media,
    )
    _patch_pipeline(monkeypatch, captured)
    progress = []

    result = analyze_movie_pass1(
        source,
        object(),
        object(),
        _config(
            tmp_path,
            start_seconds=Decimal(60),
            end_seconds=range_end,
        ),
        progress_callback=lambda *args: progress.append(args),
    )

    manifest = json.loads(
        (result.output_directory / "run-manifest.json").read_text(encoding="utf-8")
    )
    manifest_ranges = [
        (Decimal(item["start_seconds"]), Decimal(item["end_seconds"]))
        for item in manifest["windows"]
    ]
    assert manifest_ranges == expected_ranges
    assert manifest["expected_window_count"] == len(expected_ranges)
    assert manifest["completed_window_count"] == len(expected_ranges)
    assert result.completed_window_count == len(expected_ranges)
    assert progress == [
        (
            index + 1,
            len(expected_ranges),
            (
                expected_ranges[index + 1][0]
                if index + 1 < len(expected_ranges)
                else expected_ranges[index][1]
            ),
            range_end,
        )
        for index in range(len(expected_ranges))
    ]


def test_movie_orchestrator_samples_only_selected_range_without_rebasing(tmp_path, monkeypatch):
    source = tmp_path / "movie.mkv"
    source.write_bytes(b"local movie placeholder")
    media = _media(source, duration=Decimal(7200))
    captured = {}
    monkeypatch.setattr(
        "aeyes.analysis.movie_orchestrator.probe_media",
        lambda path, ffprobe_path=None: media,
    )
    _patch_pipeline(monkeypatch, captured)
    progress = []

    result = analyze_movie_pass1(
        source,
        object(),
        object(),
        _config(
            tmp_path,
            start_seconds=Decimal(2380),
            end_seconds=Decimal(2410),
        ),
        progress_callback=lambda *args: progress.append(args),
    )

    _, sampled_schedule, _ = captured["metadata_sampler"]
    assert (sampled_schedule.time_range.start, sampled_schedule.time_range.end) == (
        Decimal(2380),
        Decimal(2410),
    )
    _, _, _, _, bounds = captured["windows"]
    assert bounds == {"start_seconds": Decimal(2380), "end_seconds": Decimal(2410)}
    assert result.analysis_range.start == Decimal(2380)
    assert result.analysis_range.end == Decimal(2410)
    assert result.media.duration == Decimal(7200)
    assert progress == [
        (1, 3, Decimal(2392), Decimal(2410)),
        (2, 3, Decimal(2404), Decimal(2410)),
        (3, 3, Decimal(2410), Decimal(2410)),
    ]


@pytest.mark.parametrize(
    "overrides",
    [
        {"sample_rate": 3},
        {"decoder": "cuda"},
        {"window_seconds": Decimal(0)},
        {"window_seconds": Decimal(15), "overlap_seconds": Decimal(15)},
        {"overlap_seconds": Decimal(-1)},
        {"start_seconds": Decimal(-1)},
        {"start_seconds": Decimal(10), "end_seconds": Decimal(10)},
    ],
)
def test_movie_config_rejects_invalid_sampling_window_and_range_settings(tmp_path, overrides):
    with pytest.raises(ValueError):
        _config(tmp_path, **overrides)


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"start_seconds": Decimal(30)}, "before the end of the movie"),
        ({"start_seconds": Decimal(20), "end_seconds": Decimal(31)}, "cannot exceed"),
        ({"start_seconds": Decimal(20), "end_seconds": Decimal(19)}, "greater than"),
    ],
)
def test_movie_orchestrator_rejects_range_outside_movie(tmp_path, monkeypatch, overrides, message):
    source = tmp_path / "movie.mkv"
    source.write_bytes(b"placeholder")
    monkeypatch.setattr(
        "aeyes.analysis.movie_orchestrator.probe_media",
        lambda path, ffprobe_path=None: _media(path),
    )
    with pytest.raises(ValueError, match=message):
        analyze_movie_pass1(source, object(), object(), _config(tmp_path, **overrides))


def test_movie_orchestrator_rejects_media_without_duration_or_video(tmp_path, monkeypatch):
    source = tmp_path / "movie.mkv"
    source.write_bytes(b"placeholder")
    monkeypatch.setattr(
        "aeyes.analysis.movie_orchestrator.probe_media",
        lambda path, ffprobe_path=None: _media(path, duration=None),
    )

    with pytest.raises(ValueError, match="valid movie duration"):
        analyze_movie_pass1(source, object(), object(), _config(tmp_path))


def test_movie_config_requires_pass1_processing_stage(tmp_path):
    processing = ProcessingMetadata(
        stage="pass2",
        created_at="2026-12-03T12:00:00Z",
        model_id="gemma4:12b",
        prompt_version="pass1-v1",
        response_schema_version="iterative-v2",
        sampling={},
        preprocessing_version="hdr-sdr-v1",
        algorithm_version="pass1-v1",
    )
    with pytest.raises(ValueError, match="stage='pass1'"):
        _config(tmp_path, processing=processing)


def _prepare_orchestrator_test(tmp_path, monkeypatch):
    source = tmp_path / "movie.mkv"
    source.write_bytes(b"local movie placeholder")
    captured = {}
    monkeypatch.setattr(
        "aeyes.analysis.movie_orchestrator.probe_media",
        lambda path, ffprobe_path=None: _media(path),
    )
    _patch_pipeline(monkeypatch, captured)
    return source, captured


def test_movie_orchestrator_preserves_completed_windows_when_later_window_fails(
    tmp_path, monkeypatch
):
    source, _ = _prepare_orchestrator_test(tmp_path, monkeypatch)

    def fail_after_first_window(
        windows,
        analyzer,
        provider,
        artifact_config,
        *,
        on_window_complete,
        on_attempt_start=None,
        on_attempt_failure=None,
    ):
        if on_attempt_start is not None:
            on_attempt_start(0)
        artifact = WindowArtifact(
            run_id=artifact_config.run_id,
            movie=artifact_config.movie,
            window_index=0,
            start_seconds=Decimal(0),
            end_seconds=Decimal(15),
            processing=artifact_config.processing,
            interactions=(),
            observations=(),
        )
        write_window_artifact(artifact_config.output_directory, artifact)
        _mark_fake_cutsheet_complete(artifact_config.output_directory, 0)
        on_window_complete(SimpleNamespace(window_index=0))
        error = RuntimeError("model failed in the second window")
        if on_attempt_start is not None:
            on_attempt_start(1)
        if on_attempt_failure is not None:
            on_attempt_failure(1, error)
        raise error

    monkeypatch.setattr(
        "aeyes.analysis.movie_orchestrator.analyze_windows_iteratively_with_artifacts",
        fail_after_first_window,
    )

    with pytest.raises(RuntimeError, match="second window"):
        analyze_movie_pass1(source, object(), object(), _config(tmp_path))

    manifest = json.loads(
        (_config(tmp_path).output_directory / "run-manifest.json").read_text(encoding="utf-8")
    )
    assert manifest["status"] == "failed"
    assert manifest["completed_window_count"] == 1
    assert [item["status"] for item in manifest["windows"]] == ["completed", "pending", "pending"]
    assert (_config(tmp_path).output_directory / manifest["windows"][0]["artifact"]).is_file()


def test_movie_orchestrator_records_interruption_without_losing_manifest(tmp_path, monkeypatch):
    source, _ = _prepare_orchestrator_test(tmp_path, monkeypatch)

    def interrupt(
        windows,
        analyzer,
        provider,
        artifact_config,
        *,
        on_window_complete,
        on_attempt_start=None,
        on_attempt_failure=None,
    ):
        error = KeyboardInterrupt()
        if on_attempt_start is not None:
            on_attempt_start(0)
        if on_attempt_failure is not None:
            on_attempt_failure(0, error)
        raise error

    monkeypatch.setattr(
        "aeyes.analysis.movie_orchestrator.analyze_windows_iteratively_with_artifacts",
        interrupt,
    )

    with pytest.raises(KeyboardInterrupt):
        analyze_movie_pass1(source, object(), object(), _config(tmp_path))

    manifest = json.loads(
        (_config(tmp_path).output_directory / "run-manifest.json").read_text(encoding="utf-8")
    )
    assert manifest["status"] == "interrupted"
    assert manifest["completed_window_count"] == 0
    assert all(item["status"] == "pending" for item in manifest["windows"])


def test_movie_orchestrator_marks_run_failed_if_final_summary_cannot_be_saved(
    tmp_path, monkeypatch
):
    source, _ = _prepare_orchestrator_test(tmp_path, monkeypatch)

    def fail_summary(result):
        raise OSError("disk full while writing summary")

    monkeypatch.setattr(
        "aeyes.analysis.movie_orchestrator._write_movie_run_summary",
        fail_summary,
    )

    with pytest.raises(OSError, match="disk full"):
        analyze_movie_pass1(source, object(), object(), _config(tmp_path))

    manifest = json.loads(
        (_config(tmp_path).output_directory / "run-manifest.json").read_text(encoding="utf-8")
    )
    assert manifest["status"] == "failed"
    assert manifest["completed_window_count"] == 3
    assert not (_config(tmp_path).output_directory / "run-summary.json").exists()


def test_movie_orchestrator_marks_artifact_persistence_failure_as_failed(tmp_path, monkeypatch):
    source, _ = _prepare_orchestrator_test(tmp_path, monkeypatch)

    def fail_artifact_write(
        windows,
        analyzer,
        provider,
        artifact_config,
        *,
        on_window_complete,
        on_attempt_start=None,
        on_attempt_failure=None,
    ):
        error = OSError("window artifact write failed")
        if on_attempt_start is not None:
            on_attempt_start(0)
        if on_attempt_failure is not None:
            on_attempt_failure(0, error)
        raise error

    monkeypatch.setattr(
        "aeyes.analysis.movie_orchestrator.analyze_windows_iteratively_with_artifacts",
        fail_artifact_write,
    )

    with pytest.raises(OSError, match="window artifact write failed"):
        analyze_movie_pass1(source, object(), object(), _config(tmp_path))

    manifest = json.loads(
        (_config(tmp_path).output_directory / "run-manifest.json").read_text(encoding="utf-8")
    )
    assert manifest["status"] == "failed"
    assert manifest["completed_window_count"] == 0
    assert all(item["status"] == "pending" for item in manifest["windows"])
    assert not (_config(tmp_path).output_directory / "run-summary.json").exists()


def test_movie_orchestrator_preserves_original_error_if_manifest_update_fails(
    tmp_path, monkeypatch
):
    source, _ = _prepare_orchestrator_test(tmp_path, monkeypatch)

    def fail_analysis(
        windows,
        analyzer,
        provider,
        artifact_config,
        *,
        on_window_complete,
        on_attempt_start=None,
        on_attempt_failure=None,
    ):
        error = RuntimeError("original model failure")
        if on_attempt_start is not None:
            on_attempt_start(0)
        if on_attempt_failure is not None:
            on_attempt_failure(0, error)
        raise error

    def fail_manifest_update(*args, **kwargs):
        raise OSError("manifest storage unavailable")

    monkeypatch.setattr(
        "aeyes.analysis.movie_orchestrator.analyze_windows_iteratively_with_artifacts",
        fail_analysis,
    )
    monkeypatch.setattr(
        "aeyes.analysis.movie_orchestrator.finish_movie_run_manifest",
        fail_manifest_update,
    )

    with pytest.raises(RuntimeError, match="original model failure") as captured:
        analyze_movie_pass1(source, object(), object(), _config(tmp_path))

    assert any("manifest storage unavailable" in note for note in captured.value.__notes__)


def test_software_decoder_keeps_the_existing_single_pass_sampling_path(tmp_path, monkeypatch):
    source, captured = _prepare_orchestrator_test(tmp_path, monkeypatch)

    result = analyze_movie_pass1(
        source,
        object(),
        object(),
        _config(tmp_path, decoder="software"),
    )

    sampled_path, time_range, sample_rate, decoder = captured["sampler"]
    assert sampled_path == source.resolve()
    assert (time_range.start, time_range.end) == (Decimal(0), Decimal(30))
    assert sample_rate == 6
    assert decoder == "software"
    assert "metadata_sampler" not in captured
    assert "selective_windows" not in captured
    manifest = json.loads(
        (result.output_directory / "run-manifest.json").read_text(encoding="utf-8")
    )
    assert manifest["configuration"]["initial_image_transfer"] == "all_candidates"
    assert manifest["configuration"]["max_initial_images_per_batch"] is None


def test_movie_orchestrator_resume_skips_completed_windows(tmp_path, monkeypatch):
    source, initial_capture = _prepare_orchestrator_test(tmp_path, monkeypatch)
    config = _config(tmp_path)

    def fail_after_first_window(
        windows,
        analyzer,
        provider,
        artifact_config,
        *,
        on_window_complete,
        on_attempt_start=None,
        on_attempt_failure=None,
    ):
        if on_attempt_start is not None:
            on_attempt_start(0)
        first = WindowArtifact(
            run_id=artifact_config.run_id,
            movie=artifact_config.movie,
            window_index=0,
            start_seconds=Decimal(0),
            end_seconds=Decimal(15),
            processing=artifact_config.processing,
            interactions=(),
            observations=(),
        )
        write_window_artifact(artifact_config.output_directory, first)
        _mark_fake_cutsheet_complete(artifact_config.output_directory, 0)
        on_window_complete(SimpleNamespace(window_index=0))
        error = RuntimeError("simulated interruption")
        if on_attempt_start is not None:
            on_attempt_start(1)
        if on_attempt_failure is not None:
            on_attempt_failure(1, error)
        raise error

    monkeypatch.setattr(
        "aeyes.analysis.movie_orchestrator.analyze_windows_iteratively_with_artifacts",
        fail_after_first_window,
    )
    with pytest.raises(RuntimeError, match="simulated interruption"):
        analyze_movie_pass1(source, object(), object(), config)

    generated_windows = [
        AnalysisWindow(index=0, time_range=TimeRange(Decimal(12), Decimal(22)), frames=()),
        AnalysisWindow(index=1, time_range=TimeRange(Decimal(20), Decimal(30)), frames=()),
    ]
    monkeypatch.setattr(
        "aeyes.analysis.movie_orchestrator.iter_analysis_windows",
        lambda *args, **kwargs: iter(generated_windows),
    )
    monkeypatch.setattr(
        "aeyes.analysis.movie_orchestrator.iter_selective_analysis_windows",
        lambda path, metadata_windows, **kwargs: iter(metadata_windows),
    )
    captured = {}

    def resume_analysis(
        windows,
        analyzer,
        provider,
        artifact_config,
        *,
        on_window_complete,
        on_attempt_start=None,
        on_attempt_failure=None,
    ):
        pending = list(windows)
        captured["indexes"] = [window.index for window in pending]
        completed = []
        for window in pending:
            if on_attempt_start is not None:
                on_attempt_start(window.index)
            artifact = WindowArtifact(
                run_id=artifact_config.run_id,
                movie=artifact_config.movie,
                window_index=window.index,
                start_seconds=window.start,
                end_seconds=window.end,
                processing=artifact_config.processing,
                interactions=(),
                observations=(),
            )
            write_window_artifact(artifact_config.output_directory, artifact)
            _mark_fake_cutsheet_complete(artifact_config.output_directory, window.index)
            on_window_complete(SimpleNamespace(window_index=window.index))
            completed.append(SimpleNamespace(window_index=window.index))
        return SimpleNamespace(
            windows=tuple(completed), findings=(), candidates=(), observations=()
        )

    monkeypatch.setattr(
        "aeyes.analysis.movie_orchestrator.analyze_windows_iteratively_with_artifacts",
        resume_analysis,
    )
    resumed = analyze_movie_pass1(
        source,
        object(),
        object(),
        _config(
            tmp_path,
            resume=True,
            sample_rate=4,
            decoder="software",
            window_seconds=Decimal(10),
            overlap_seconds=Decimal(2),
            processing=replace(_processing(), model_id="qwen3-vl:8b-instruct"),
        ),
    )

    assert captured["indexes"] == [3, 4]
    sampled_path, sampled_range, sampled_rate, sampled_decoder = initial_capture["sampler"]
    assert sampled_path == source.resolve()
    assert (sampled_range.start, sampled_range.end) == (Decimal(12), Decimal(30))
    assert sampled_rate == 4
    assert sampled_decoder == "software"
    assert resumed.completed_window_count == 3
    manifest = json.loads(
        (config.output_directory / "run-manifest.json").read_text(encoding="utf-8")
    )
    assert manifest["status"] == "completed"
    assert manifest["completed_window_count"] == 2
    active_revision = manifest["configuration_revisions"][-1]
    assert active_revision["resume_boundary_seconds"] == "12"
    assert active_revision["processing"]["model_id"] == "qwen3-vl:8b-instruct"
    assert active_revision["configuration"]["sample_rate"] == 4
    assert active_revision["configuration"]["decoder"] == "software"
    assert [window["status"] for window in manifest["windows"]] == [
        "completed",
        "superseded",
        "superseded",
        "completed",
        "completed",
    ]
    assert [attempt["status"] for attempt in manifest["windows"][1]["attempts"]] == ["failed"]
