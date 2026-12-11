from __future__ import annotations

import argparse
import importlib.util
from decimal import Decimal
from fractions import Fraction
from pathlib import Path
from types import SimpleNamespace

import pytest

from aeyes.analysis.artifacts import ProcessingMetadata
from aeyes.analysis.selection_planner import SelectionRate, SelectionSchedule
from aeyes.analysis.window_budget import (
    Pass1ImageBudget,
    derive_non_overlapping_pass1_window_plan,
    serialize_non_overlapping_pass1_window_plan,
)
from aeyes.video.timestamps import TimeRange

_CLI_PATH = Path(__file__).resolve().parents[2] / "tools" / "run_movie_pass1_v3.py"
_CLI_SPEC = importlib.util.spec_from_file_location("run_movie_pass1_v3", _CLI_PATH)
assert _CLI_SPEC is not None and _CLI_SPEC.loader is not None
cli = importlib.util.module_from_spec(_CLI_SPEC)
_CLI_SPEC.loader.exec_module(cli)


def test_selection_rate_parser_normalizes_ratio():
    assert cli._selection_rate("2:2") == SelectionRate(frames=1, seconds=1)
    assert cli._selection_rate("3:2") == SelectionRate(frames=3, seconds=2)


@pytest.mark.parametrize("value", ["1", "1:0", "0:1", "-1:2", "one:second", "1:2:3"])
def test_selection_rate_parser_rejects_invalid_values(value):
    with pytest.raises(argparse.ArgumentTypeError):
        cli._selection_rate(value)


def test_timestamp_parser_accepts_seconds_and_clock_format():
    assert cli._timestamp("90.5") == Decimal("90.5")
    assert cli._timestamp("01:30.5") == Decimal("90.5")


def test_new_run_defaults_to_20_image_bucket_and_4_follow_up_reserve(tmp_path, monkeypatch):
    media = (tmp_path / "sample.mkv").resolve()
    media.write_bytes(b"sample media")
    monkeypatch.setattr(
        cli,
        "probe_media",
        lambda path: SimpleNamespace(duration=Decimal(30), primary_video=object()),
    )
    args = cli.build_parser().parse_args(["--media", str(media)])
    settings = cli._new_run_settings(media, None, args)
    budget = settings[5]

    assert budget == Pass1ImageBudget(image_bucket_size=20, follow_up_reserve=4)
    assert budget.initial_assessment_capacity == 16
    assert budget.window_span(SelectionRate(frames=12, seconds=15)) == Decimal(20)


def test_new_run_cli_wires_local_v3_components_and_rational_plan(tmp_path, monkeypatch, capsys):
    media = (tmp_path / "sample.mkv").resolve()
    media.write_bytes(b"sample media")
    output = tmp_path / "artifacts"
    captured = {}

    monkeypatch.setattr(
        cli,
        "probe_media",
        lambda path: SimpleNamespace(duration=Decimal(20), primary_video=object()),
    )

    class FakeAnalyzer:
        def __init__(self, **kwargs):
            captured["analyzer"] = kwargs

        def check_available(self):
            captured["available_checked"] = True

    class FakeProcessor:
        def __init__(self, **kwargs):
            captured["processor"] = kwargs

    monkeypatch.setattr(cli, "LocalOllamaPass1V3Analyzer", FakeAnalyzer)
    monkeypatch.setattr(
        "aeyes.analysis.pass1_v3_window_processor.Pass1V3WindowProcessor",
        FakeProcessor,
    )

    def fake_run(**kwargs):
        captured["run"] = kwargs
        return SimpleNamespace(
            run_id=kwargs["run_id"],
            output_directory=kwargs["output_directory"],
            manifest_path=kwargs["output_directory"] / "run-manifest.json",
            window_plan=SimpleNamespace(manifest_window_indices=(0, 1)),
            previously_completed_window_count=0,
            completed_window_count=2,
        )

    monkeypatch.setattr(cli, "run_pass1_v3_movie", fake_run)
    monkeypatch.setattr(
        cli,
        "read_movie_run_manifest",
        lambda path: {
            "status": "completed",
            "analysis_range": {"start_seconds": "0", "end_seconds": "10"},
            "windows": [
                {"index": 0, "status": "completed"},
                {"index": 1, "status": "completed"},
            ],
            "sessions": [],
        },
    )

    exit_code = cli.main(
        [
            "--media",
            str(media),
            "--output",
            str(output),
            "--selection-rate",
            "2:1",
            "--image-bucket-size",
            "12",
            "--follow-up-reserve",
            "2",
            "--decoder",
            "software",
            "--start",
            "0",
            "--end",
            "10",
        ]
    )

    assert exit_code == 0
    assert captured["available_checked"] is True
    assert captured["analyzer"]["model"] == cli.DEFAULT_MODEL
    assert captured["analyzer"]["max_images"] == 10
    assert captured["processor"]["decoder"] == "software"
    assert captured["processor"]["budget"] == Pass1ImageBudget(
        image_bucket_size=12, follow_up_reserve=2
    )
    assert captured["processor"]["output_directory"] == output
    run = captured["run"]
    assert run["resume"] is False
    assert run["configuration"] == {"decoder": "software", "selection_rate": "2:1"}
    assert run["plan"].schedule.rate == SelectionRate(frames=2, seconds=1)
    assert run["plan"].schedule.origin_seconds == Fraction(0)
    assert run["plan"].schedule.time_range == TimeRange(Decimal(0), Decimal(10))
    assert run["processing"].sampling == {
        "selection_rate": "2:1",
        "decoder": "software",
    }
    output_text = capsys.readouterr().out
    assert "Local-only processing" in output_text
    assert "Analysis window: 5s" in output_text
    assert "Overlap: 0s (non-overlapping windows)" in output_text


def test_resume_settings_restores_plan_budget_and_immutable_configuration(
    tmp_path,
    monkeypatch,
):
    media = (tmp_path / "sample.mkv").resolve()
    media.write_bytes(b"sample media")
    stat = media.stat()
    schedule = SelectionSchedule(
        time_range=TimeRange(Decimal(0), Decimal(12)),
        rate=SelectionRate(frames=2, seconds=1),
        origin_seconds=Fraction(0),
    )
    budget = Pass1ImageBudget(image_bucket_size=12, follow_up_reserve=2)
    plan = derive_non_overlapping_pass1_window_plan(schedule, budget=budget)
    processing = ProcessingMetadata(
        stage="pass1",
        created_at="2026-12-09T12:00:00+00:00",
        model_id="gemma4:12b",
        prompt_version=cli.PROMPT_VERSION,
        response_schema_version=cli.RESPONSE_SCHEMA_VERSION,
        sampling={"selection_rate": "2:1", "decoder": "software"},
        preprocessing_version=cli.PREPROCESSING_VERSION,
        algorithm_version=cli.ALGORITHM_VERSION,
    )
    configuration = {
        "decoder": "software",
        "selection_rate": "2:1",
        "selection_window_plan": serialize_non_overlapping_pass1_window_plan(plan, budget=budget),
        "manifest_window_plan_indices": [
            window.index for window in plan.windows if window.selection_indices
        ],
    }
    manifest = {
        "run_id": "resume-test",
        "movie": {
            "source_path": str(media),
            "file_size_bytes": stat.st_size,
            "modified_time_ns": stat.st_mtime_ns,
            "fingerprint": None,
            "duration_seconds": "12",
        },
        "processing": {
            "stage": processing.stage,
            "created_at": processing.created_at,
            "model_id": processing.model_id,
            "prompt_version": processing.prompt_version,
            "response_schema_version": processing.response_schema_version,
            "sampling": dict(processing.sampling),
            "preprocessing_version": processing.preprocessing_version,
            "algorithm_version": processing.algorithm_version,
        },
        "configuration": configuration,
    }
    monkeypatch.setattr(cli, "read_movie_run_manifest", lambda path: manifest)
    args = cli.build_parser().parse_args(
        ["--media", str(media), "--output", str(tmp_path / "run"), "--resume"]
    )

    (
        run_id,
        movie,
        restored_processing,
        rate,
        restored_budget,
        decoder,
        base_configuration,
        start,
        end,
    ) = cli._resume_settings(tmp_path / "run", media, args)

    assert run_id == "resume-test"
    assert movie.file_size_bytes == stat.st_size
    assert restored_processing == processing
    assert rate == SelectionRate(frames=2, seconds=1)
    assert restored_budget == budget
    assert decoder == "software"
    assert base_configuration == {"decoder": "software", "selection_rate": "2:1"}
    assert start == Decimal(0)
    assert end == Decimal(12)


def test_resume_settings_rejects_changed_selection_rate(tmp_path, monkeypatch):
    media = (tmp_path / "sample.mkv").resolve()
    media.write_bytes(b"sample media")
    stat = media.stat()
    schedule = SelectionSchedule(
        time_range=TimeRange(Decimal(0), Decimal(10)),
        rate=SelectionRate(frames=1, seconds=1),
    )
    plan = derive_non_overlapping_pass1_window_plan(schedule)
    processing = ProcessingMetadata(
        stage="pass1",
        created_at="2026-12-09T12:00:00+00:00",
        model_id="gemma4:12b",
        prompt_version=cli.PROMPT_VERSION,
        response_schema_version=cli.RESPONSE_SCHEMA_VERSION,
        sampling={"selection_rate": "1:1", "decoder": "software"},
        preprocessing_version=cli.PREPROCESSING_VERSION,
        algorithm_version=cli.ALGORITHM_VERSION,
    )
    monkeypatch.setattr(
        cli,
        "read_movie_run_manifest",
        lambda path: {
            "run_id": "resume-test",
            "movie": {
                "source_path": str(media),
                "file_size_bytes": stat.st_size,
                "modified_time_ns": stat.st_mtime_ns,
                "duration_seconds": "10",
            },
            "processing": {
                "stage": processing.stage,
                "created_at": processing.created_at,
                "model_id": processing.model_id,
                "prompt_version": processing.prompt_version,
                "response_schema_version": processing.response_schema_version,
                "sampling": dict(processing.sampling),
                "preprocessing_version": processing.preprocessing_version,
                "algorithm_version": processing.algorithm_version,
            },
            "configuration": {
                "decoder": "software",
                "selection_rate": "1:1",
                "selection_window_plan": serialize_non_overlapping_pass1_window_plan(plan),
                "manifest_window_plan_indices": [
                    window.index for window in plan.windows if window.selection_indices
                ],
            },
        },
    )
    args = cli.build_parser().parse_args(
        [
            "--media",
            str(media),
            "--output",
            str(tmp_path / "run"),
            "--resume",
            "--selection-rate",
            "2:1",
        ]
    )

    with pytest.raises(ValueError, match="selection-rate cannot change"):
        cli._resume_settings(tmp_path / "run", media, args)


def test_resume_of_completed_run_is_successful_noop(
    tmp_path,
    monkeypatch,
    capsys,
):
    media = (tmp_path / "sample.mkv").resolve()
    media.write_bytes(b"sample media")
    output = tmp_path / "completed-run"
    schedule = SelectionSchedule(
        time_range=TimeRange(Decimal(0), Decimal(20)),
        rate=SelectionRate(frames=1, seconds=1),
        origin_seconds=Fraction(0),
    )
    budget = Pass1ImageBudget()
    plan = derive_non_overlapping_pass1_window_plan(schedule, budget=budget)
    processing = ProcessingMetadata(
        stage="pass1",
        created_at="2026-12-09T12:00:00+00:00",
        model_id="gemma4:12b",
        prompt_version=cli.PROMPT_VERSION,
        response_schema_version=cli.RESPONSE_SCHEMA_VERSION,
        sampling={"selection_rate": "1:1", "decoder": "d3d11va"},
        preprocessing_version=cli.PREPROCESSING_VERSION,
        algorithm_version=cli.ALGORITHM_VERSION,
    )
    monkeypatch.setattr(
        cli,
        "_resume_settings",
        lambda output, media, args: (
            "completed-run-id",
            SimpleNamespace(),
            processing,
            SelectionRate(frames=1, seconds=1),
            budget,
            "d3d11va",
            {},
            Decimal(0),
            Decimal(20),
        ),
    )
    monkeypatch.setattr(
        cli,
        "read_pass1_v3_movie_window_plan",
        lambda path: SimpleNamespace(plan=plan),
    )
    monkeypatch.setattr(
        cli,
        "read_movie_run_manifest",
        lambda path: {
            "status": "completed",
            "analysis_range": {"start_seconds": "0", "end_seconds": "20"},
            "expected_window_count": 2,
            "completed_window_count": 2,
            "failed_window_count": 0,
        },
    )

    def unexpected_call(**kwargs):
        raise AssertionError("A completed run must not start processing again.")

    monkeypatch.setattr(cli, "LocalOllamaPass1V3Analyzer", unexpected_call)
    monkeypatch.setattr(cli, "run_pass1_v3_movie", unexpected_call)

    exit_code = cli.main(["--media", str(media), "--output", str(output), "--resume"])

    captured = capsys.readouterr().out
    assert exit_code == 0
    assert "already complete" in captured
    assert "Analysis window: 16s" in captured
    assert "Overlap: 0s (non-overlapping windows)" in captured
    assert '"windows_processed_this_invocation": 0' in captured
