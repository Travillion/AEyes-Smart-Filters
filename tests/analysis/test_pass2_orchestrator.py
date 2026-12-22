from __future__ import annotations

import json
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

from aeyes.analysis.pass2_boundary_resolution import (
    BoundaryResolution,
    BoundaryResolutionStatus,
)
from aeyes.analysis.pass2_models import (
    BoundarySide,
    BoundaryTask,
    Pass2BlockPlan,
    SearchEnvelope,
)
from aeyes.analysis.pass2_orchestrator import Pass2RunConfig, run_pass2
from aeyes.analysis.pass2_vision import BoundaryVisionConfig


def _task(side: BoundarySide) -> BoundaryTask:
    return BoundaryTask(
        task_id=f"block-1:{side.value}",
        block_id="block-1",
        side=side,
        anchor_timestamp=Decimal(10) if side is BoundarySide.START else Decimal(20),
        envelope=SearchEnvelope(
            start=Decimal(9) if side is BoundarySide.START else Decimal(20),
            end=Decimal(10) if side is BoundarySide.START else Decimal(21),
            include_start=True,
            include_end=True,
        ),
        barrier_frame_key=None,
        keep_reference_frame_key=("keep-start" if side is BoundarySide.START else "keep-end"),
        cut_reference_frame_key=("cut-start" if side is BoundarySide.START else "cut-end"),
        keep_reference_timestamp=(Decimal(9) if side is BoundarySide.START else Decimal(21)),
        cut_reference_timestamp=(Decimal(10) if side is BoundarySide.START else Decimal(20)),
    )


def _pass2_input(tmp_path: Path):
    movie = SimpleNamespace(
        source_path=str(tmp_path / "movie.mkv"),
        file_size_bytes=123,
        modified_time_ns=456,
        fingerprint="movie-fingerprint",
    )
    draft = SimpleNamespace(
        archive_id="archive-1",
        source_run_id="directed-run-1",
        scene_id="scene-1",
        decision_fingerprint="decision-fingerprint",
    )
    return SimpleNamespace(
        archive_directory=tmp_path,
        revision=3,
        revision_sha256="revision-sha256",
        draft=draft,
        movie=movie,
        session=SimpleNamespace(scene_start=Decimal(0), scene_end=Decimal(30)),
    )


def _plan():
    start_task = _task(BoundarySide.START)
    end_task = _task(BoundarySide.END)
    return SimpleNamespace(
        blocks=(
            Pass2BlockPlan(
                block_id="block-1",
                frame_keys=("cut-1", "cut-2"),
                source_start=Decimal(10),
                source_end=Decimal(20),
                preceding_keep_frame_key="keep-start",
                following_keep_frame_key="keep-end",
                start_task=start_task,
                end_task=end_task,
            ),
        ),
        boundary_task_count=2,
    )


@dataclass
class _FakeVisionRefiner:
    task: BoundaryTask
    config: BoundaryVisionConfig
    evaluations: list
    model_requests_attempted: int = 1
    resolved_bracket: None = None
    termination_reason: str = "adjacent_source_frames"

    def __call__(self, task: BoundaryTask):
        assert task == self.task
        return Decimal(20)


def test_orchestrator_runs_scdet_first_and_persists_both_boundary_results(
    tmp_path, monkeypatch
) -> None:
    import aeyes.analysis.pass2_orchestrator as orchestrator

    pass2_input = _pass2_input(tmp_path)
    plan = _plan()
    monkeypatch.setattr(orchestrator, "load_pass2_input", lambda *_, **__: pass2_input)
    monkeypatch.setattr(orchestrator, "plan_pass2_boundaries", lambda _: plan)

    class FakeProvider:
        def __init__(self, movie, *, decoder):
            assert movie is pass2_input.movie
            assert decoder == "software"

    monkeypatch.setattr(orchestrator, "BoundaryFrameProvider", FakeProvider)
    monkeypatch.setattr(
        orchestrator,
        "IterativeBoundaryVisionRefiner",
        lambda task, session, provider, *, config, analyzer, retain_model_evidence: (
            _FakeVisionRefiner(task, config, [])
        ),
    )
    calls = []

    def fake_resolve(task, movie_path, *, vision_refiner, scdet_config):
        calls.append(task.side)
        if task.side is BoundarySide.START:
            return BoundaryResolution(
                task_id=task.task_id,
                status=BoundaryResolutionStatus.SHOT_ALIGNED,
                boundary_timestamp=Decimal(10),
                scdet_attempted=True,
                scdet_evidence=None,
                scdet_error=None,
                vision_attempted=False,
                vision_error=None,
            )
        assert vision_refiner(task) == Decimal(20)
        return BoundaryResolution(
            task_id=task.task_id,
            status=BoundaryResolutionStatus.CONTENT_REFINED,
            boundary_timestamp=Decimal(20),
            scdet_attempted=True,
            scdet_evidence=None,
            scdet_error=None,
            vision_attempted=True,
            vision_error=None,
        )

    monkeypatch.setattr(orchestrator, "resolve_boundary", fake_resolve)
    preview_calls = []

    def fake_write_cut_preview(source, intervals, output, *, padding_seconds):
        preview_calls.append((source, intervals, output, padding_seconds))
        output.write_bytes(b"edited preview")
        return SimpleNamespace(
            path=output,
            preview_start=Decimal(5),
            preview_end=Decimal(25),
            duration_seconds=Decimal(10),
            padding_seconds=Decimal(5),
            cut_intervals=((Decimal(10), Decimal(20)),),
            keep_intervals=((Decimal(5), Decimal(10)), (Decimal(20), Decimal(25))),
            has_audio=True,
        )

    monkeypatch.setattr(orchestrator, "write_cut_preview", fake_write_cut_preview)
    result = run_pass2(
        tmp_path,
        3,
        Pass2RunConfig(run_id="run-1", decoder="software"),
    )

    assert calls == [BoundarySide.START, BoundarySide.END]
    assert result.status == "completed"
    assert result.completed_blocks == 1
    assert preview_calls[0][1] == [("10", "20")]
    assert preview_calls[0][3] == Decimal(5)
    summary = json.loads((result.output_directory / "run-summary.json").read_text(encoding="utf-8"))
    assert summary["cut_preview"]["status"] == "completed"
    assert summary["cut_preview"]["preview_start_seconds"] == "5"
    assert summary["cut_preview"]["preview_end_seconds"] == "25"
    assert summary["kodi_edl"]["status"] == "completed"
    assert summary["kodi_edl"]["action"] == 0
    assert (tmp_path / "movie.edl").read_text(encoding="utf-8") == ("00:00:10.000 00:00:20.000 0\n")
    artifact = json.loads(
        (result.output_directory / "blocks" / "block-1.json").read_text(encoding="utf-8")
    )
    assert artifact["final_cut_interval"] == {
        "start_seconds": "10",
        "end_seconds_exclusive": "20",
    }
    assert artifact["boundaries"]["start"]["method"] == "shot_aligned"
    assert artifact["boundaries"]["start"]["vision"]["model_requests_attempted"] == 0
    assert artifact["boundaries"]["end"]["method"] == "content_refined"
    assert artifact["boundaries"]["end"]["vision"]["model_requests_attempted"] == 1


def test_resume_adopts_completed_block_artifact_without_rerunning_boundary_work(
    tmp_path, monkeypatch
) -> None:
    import aeyes.analysis.pass2_orchestrator as orchestrator

    pass2_input = _pass2_input(tmp_path)
    plan = _plan()
    monkeypatch.setattr(orchestrator, "load_pass2_input", lambda *_, **__: pass2_input)
    monkeypatch.setattr(orchestrator, "plan_pass2_boundaries", lambda _: plan)

    class FakeProvider:
        def __init__(self, movie, *, decoder):
            pass

    monkeypatch.setattr(orchestrator, "BoundaryFrameProvider", FakeProvider)
    monkeypatch.setattr(
        orchestrator,
        "resolve_boundary",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("must not rerun")),
    )
    run_dir = tmp_path / "review" / "pass2" / "run-2"
    run_dir.mkdir(parents=True)
    artifact_dir = run_dir / "blocks"
    artifact_dir.mkdir()
    artifact_path = artifact_dir / "block-1.json"
    artifact_path.write_text(
        json.dumps(
            {
                "schema_version": "pass2-1.0.0",
                "block_id": "block-1",
                "input": {
                    "archive_id": "archive-1",
                    "source_run_id": "directed-run-1",
                    "scene_id": "scene-1",
                    "revision": 3,
                    "revision_sha256": "revision-sha256",
                    "decision_fingerprint": "decision-fingerprint",
                    "movie": {
                        "source_path": str(tmp_path / "movie.mkv"),
                        "file_size_bytes": 123,
                        "modified_time_ns": 456,
                        "fingerprint": "movie-fingerprint",
                    },
                },
                "source_cut": {"frame_keys": ["cut-1", "cut-2"]},
                "final_cut_interval": {
                    "start_seconds": "10",
                    "end_seconds_exclusive": "20",
                },
                "boundaries": {
                    "start": {
                        "boundary_timestamp": "10",
                        "method": "shot_aligned",
                    },
                    "end": {
                        "boundary_timestamp": "20",
                        "method": "content_refined",
                    },
                },
            }
        ),
        encoding="utf-8",
    )
    manifest = {
        "schema_version": "pass2-run-1.0.0",
        "run_id": "run-2",
        "input": {
            "archive_id": "archive-1",
            "source_run_id": "directed-run-1",
            "scene_id": "scene-1",
            "revision": 3,
            "revision_sha256": "revision-sha256",
            "decision_fingerprint": "decision-fingerprint",
            "movie_fingerprint": "movie-fingerprint",
        },
        "configuration": {
            "decoder": "software",
            "scdet_threshold": "2",
            "scdet_max_frame_gap": 2,
            "scdet_timeout_seconds": 300.0,
            "vision_base_url": BoundaryVisionConfig().base_url,
            "vision_model": BoundaryVisionConfig().model,
            "vision_timeout_seconds": 600.0,
            "vision_image_max_side": BoundaryVisionConfig().image_max_side,
            "vision_jpeg_quality": BoundaryVisionConfig().jpeg_quality,
            "cut_preview": {
                "container": "mp4",
                "mode": "edited_keep_segments_h264_aac_stereo",
                "padding_seconds": "5",
                "video_color_normalization": "aeyes_frame_extraction",
                "audio": "primary_track_aac_stereo",
            },
        },
        "blocks": {
            "block-1": {
                "status": "pending",
                "artifact": "blocks/block-1.json",
            }
        },
    }
    (run_dir / "pass2-manifest.json").write_text(json.dumps(manifest), encoding="utf-8")

    result = run_pass2(
        tmp_path,
        3,
        Pass2RunConfig(run_id="run-2", decoder="software", resume=True),
    )

    assert result.status == "completed"
    assert result.completed_blocks == 1
    updated = json.loads((run_dir / "pass2-manifest.json").read_text(encoding="utf-8"))
    assert updated["blocks"]["block-1"]["recovered_orphan_artifact"] is True
