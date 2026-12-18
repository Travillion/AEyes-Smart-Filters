import hashlib
import json
from decimal import Decimal

import pytest

from aeyes.analysis.directed_blocks import build_block_draft, save_block_draft
from aeyes.analysis.directed_review import (
    frame_key_for,
    load_directed_review_session_from_archive,
)
from aeyes.analysis.pass2_handoff import load_pass2_input
from aeyes.analysis.pass2_models import BoundarySide, Pass2Error
from aeyes.analysis.pass2_planner import plan_pass2_boundaries


def _movie_fingerprint(path):
    stat = path.stat()
    digest = hashlib.sha256()
    digest.update(str(stat.st_size).encode("ascii"))
    with path.open("rb") as stream:
        digest.update(stream.read(1024 * 1024))
        if stat.st_size > 1024 * 1024:
            stream.seek(max(0, stat.st_size - 1024 * 1024))
            digest.update(stream.read(1024 * 1024))
    return digest.hexdigest()


def _archive(tmp_path, classifications):
    root = tmp_path / "experiment"
    frame_archive = root / "frame-archive"
    run_directory = root / "runs" / "run-one"
    frame_archive.mkdir(parents=True)
    run_directory.mkdir(parents=True)

    movie_path = tmp_path / "source.mkv"
    movie_path.write_bytes(b"local test movie bytes")
    stat = movie_path.stat()
    movie = {
        "source_path": str(movie_path.resolve()),
        "file_size_bytes": stat.st_size,
        "modified_time_ns": stat.st_mtime_ns,
        "fingerprint": _movie_fingerprint(movie_path),
        "duration_seconds": "10",
    }
    scene = {
        "id": "scene-one",
        "title": "Test scene",
        "start_seconds": "0",
        "end_seconds": "10",
    }
    frames = []
    for index, classification in enumerate(classifications):
        timestamp = Decimal(index)
        pts = index * 1000
        key = frame_key_for(timestamp, pts, 1, 1000)
        image_name = f"frame-{index:04d}.jpg"
        (frame_archive / image_name).write_bytes(f"image-{index}".encode())
        frames.append(
            {
                "frame_id": f"frame-{index}",
                "frame_key": key,
                "requested_timestamp": str(timestamp),
                "actual_timestamp": str(timestamp),
                "pts": pts,
                "time_base_numerator": 1,
                "time_base_denominator": 1000,
                "image_path": f"frame-archive/{image_name}",
                "model_classification": classification,
                "reason": "",
                "model_id": "test-model",
                "batch_index": 0,
                "width": 640,
                "height": 360,
            }
        )

    run_manifest = {
        "schema_version": "1.0.0",
        "run_id": "run-one",
        "archive_id": "archive-one",
        "status": "completed",
        "movie": movie,
        "scene": scene,
        "analysis": {
            "model_id": "test-model",
            "sampling_rate": "1fps",
            "batch_size": 4,
        },
        "frames": frames,
    }
    (run_directory / "run-manifest.json").write_text(json.dumps(run_manifest), encoding="utf-8")
    archive_manifest = {
        "schema_version": "1.0.0",
        "archive_id": "archive-one",
        "movie": movie,
        "scene": scene,
        "sampling": {"sampling_rate": "1fps"},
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
    (root / "archive-manifest.json").write_text(json.dumps(archive_manifest), encoding="utf-8")

    session = load_directed_review_session_from_archive(root, run_directory / "run-manifest.json")
    draft = build_block_draft(session, {})
    save_block_draft(session, draft)
    return root, movie_path, draft, frames


def test_planner_keeps_each_cut_run_separate_and_bounds_search_by_nearest_keep(tmp_path):
    root, _, draft, frames = _archive(
        tmp_path,
        ["cleared", "flagged", "flagged", "cleared", "cleared", "flagged", "cleared"],
    )

    pass2_input = load_pass2_input(root, 1)
    plan = plan_pass2_boundaries(pass2_input)

    assert len(plan.blocks) == 2
    first, second = plan.blocks
    assert first.frame_keys == draft.blocks[0].frame_keys
    assert second.frame_keys == draft.blocks[1].frame_keys

    assert first.preceding_keep_frame_key == frames[0]["frame_key"]
    assert first.following_keep_frame_key == frames[3]["frame_key"]
    assert first.start_task.side is BoundarySide.START
    assert first.start_task.envelope.start == Decimal(0)
    assert first.start_task.envelope.include_start is False
    assert first.start_task.envelope.end == Decimal(1)
    assert first.start_task.envelope.include_end is True
    assert first.start_task.keep_reference_frame_key == frames[0]["frame_key"]
    assert first.start_task.cut_reference_frame_key == frames[1]["frame_key"]
    assert first.start_task.keep_reference_timestamp == Decimal(0)
    assert first.start_task.cut_reference_timestamp == Decimal(1)
    assert first.end_task.keep_reference_frame_key == frames[3]["frame_key"]
    assert first.end_task.cut_reference_frame_key == frames[2]["frame_key"]
    assert first.end_task.keep_reference_timestamp == Decimal(3)
    assert first.end_task.cut_reference_timestamp == Decimal(2)
    assert first.end_task.envelope.start == Decimal(2)
    assert first.end_task.envelope.end == Decimal(3)
    assert first.end_task.envelope.include_end is False

    assert second.preceding_keep_frame_key == frames[4]["frame_key"]
    assert second.following_keep_frame_key == frames[6]["frame_key"]
    assert second.start_task.envelope.start == Decimal(4)
    assert second.start_task.envelope.end == Decimal(5)
    assert second.end_task.envelope.start == Decimal(5)
    assert second.end_task.envelope.end == Decimal(6)
    assert plan.boundary_task_count == 4


def test_planner_uses_scene_limits_when_no_neighboring_keep_exists(tmp_path):
    root, _, _, _ = _archive(tmp_path, ["flagged", "flagged", "flagged"])

    plan = plan_pass2_boundaries(load_pass2_input(root, 1))
    block = plan.blocks[0]

    assert block.preceding_keep_frame_key is None
    assert block.following_keep_frame_key is None
    assert block.start_task.envelope.start == Decimal(0)
    assert block.start_task.envelope.include_start is True
    assert block.end_task.envelope.end == Decimal(10)
    assert block.end_task.envelope.include_end is False
    assert block.start_task.keep_reference_frame_key is None
    assert block.end_task.keep_reference_frame_key is None


def test_handoff_rejects_tampered_saved_revision(tmp_path):
    root, _, _, _ = _archive(tmp_path, ["flagged", "cleared"])
    revision = root / "review" / "block-configurations" / "revision-001.json"
    payload = json.loads(revision.read_text(encoding="utf-8"))
    payload["keep_frame_keys"] = []
    revision.write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(Pass2Error, match="keep_frame_keys"):
        load_pass2_input(root, 1)


def test_handoff_rejects_changed_source_movie(tmp_path):
    root, movie_path, _, _ = _archive(tmp_path, ["flagged", "cleared"])
    movie_path.write_bytes(b"modified source movie")

    with pytest.raises(Pass2Error, match="movie"):
        load_pass2_input(root, 1)


def test_handoff_rejects_missing_revision_and_invalid_revision_number(tmp_path):
    root, _, _, _ = _archive(tmp_path, ["flagged", "cleared"])

    with pytest.raises(Pass2Error, match="positive"):
        load_pass2_input(root, 0)
    with pytest.raises(Pass2Error, match="Unable to read Block Builder revision"):
        load_pass2_input(root, 2)
