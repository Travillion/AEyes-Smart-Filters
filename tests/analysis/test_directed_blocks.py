import json
from decimal import Decimal

import pytest

from aeyes.analysis.directed_blocks import (
    DirectedBlockError,
    block_draft_payload,
    build_block_draft,
    save_block_draft,
)
from aeyes.analysis.directed_review import (
    frame_key_for,
    load_directed_review_session,
    load_human_decisions,
    save_human_classification,
)


def _write_run(tmp_path, classifications):
    experiment = tmp_path / "experiment"
    archive = experiment / "frame-archive"
    archive.mkdir(parents=True)
    run = experiment / "runs" / "run-one"
    run.mkdir(parents=True)
    frames = []
    for index, classification in enumerate(classifications):
        timestamp = Decimal(index) / Decimal(4)
        pts = index * 250
        key = frame_key_for(timestamp, pts, 1, 1000)
        name = f"frame_{index:04d}.jpg"
        (archive / name).write_bytes(b"image")
        frames.append(
            {
                "frame_id": f"frame-{index}",
                "frame_key": key,
                "requested_timestamp": str(timestamp),
                "actual_timestamp": str(timestamp),
                "pts": pts,
                "time_base_numerator": 1,
                "time_base_denominator": 1000,
                "image_path": f"frame-archive/{name}",
                "model_classification": classification,
                "reason": "",
                "model_id": "test-model",
                "batch_index": 0,
                "width": 640,
                "height": 360,
            }
        )
    movie = {"source_path": "movie.mkv", "fingerprint": "fingerprint"}
    scene = {"id": "scene", "title": "Scene", "start_seconds": "0", "end_seconds": "10"}
    manifest = {
        "schema_version": "1.0.0",
        "run_id": "test-run",
        "archive_id": "archive",
        "status": "completed",
        "movie": movie,
        "scene": scene,
        "analysis": {"model_id": "test-model", "sampling_rate": "4fps", "batch_size": 4},
        "frames": frames,
    }
    (run / "run-manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    archive_manifest = {
        "schema_version": "1.0.0",
        "archive_id": "archive",
        "movie": movie,
        "scene": scene,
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


def test_content_decisions_are_defaults_and_contiguous_cut_runs_form_windows(tmp_path):
    run, frames = _write_run(
        tmp_path, ["flagged", "flagged", "cleared", "flagged", "cleared", "cleared"]
    )
    session = load_directed_review_session(run)
    draft = build_block_draft(session, {})

    assert draft.cut_frame_keys == tuple(frames[i]["frame_key"] for i in (0, 1, 3))
    assert draft.keep_frame_keys == tuple(frames[i]["frame_key"] for i in (2, 4, 5))
    assert [block.frame_keys for block in draft.blocks] == [
        (frames[0]["frame_key"], frames[1]["frame_key"]),
        (frames[3]["frame_key"],),
    ]
    assert [
        (Decimal(block.start_timestamp), Decimal(block.end_timestamp))
        for block in draft.blocks
    ] == [
        (Decimal("0"), Decimal("0.5")),
        (Decimal("0.75"), Decimal("1.0")),
    ]
    assert len(draft.gaps) == 2
    assert all(gap.classification == "keep" for gap in draft.gaps)


def test_editorial_overrides_can_cut_cleared_and_keep_flagged_without_mutating_review(tmp_path):
    run, frames = _write_run(tmp_path, ["flagged", "cleared", "flagged"])
    session = load_directed_review_session(run)
    decisions = {}
    overrides = {
        frames[0]["frame_key"]: "keep",
        frames[1]["frame_key"]: "cut",
    }

    draft = build_block_draft(session, decisions, overrides)

    assert draft.cut_frame_keys == (frames[1]["frame_key"], frames[2]["frame_key"])
    assert draft.keep_frame_keys == (frames[0]["frame_key"],)
    assert draft.blocks[0].frame_keys == (frames[1]["frame_key"], frames[2]["frame_key"])
    assert draft.editorial_overrides == tuple(sorted(overrides.items()))
    assert [frame.editorial_override for frame in draft.frames] == [True, True, False]
    assert [frame.content_classification for frame in draft.frames] == [
        "flagged",
        "cleared",
        "flagged",
    ]
    assert [frame.model_classification for frame in session.frames] == [
        "flagged",
        "cleared",
        "flagged",
    ]


def test_human_content_decision_is_preserved_separately_from_editorial_status(tmp_path):
    run, frames = _write_run(tmp_path, ["flagged", "cleared"])
    session = load_directed_review_session(run)
    save_human_classification(session, frames[1]["frame_key"], "flagged")
    decisions = load_human_decisions(session)

    draft = build_block_draft(session, decisions)

    assert draft.cut_frame_keys == tuple(frame["frame_key"] for frame in frames)
    assert draft.frames[1].decision_source == "human"
    assert draft.frames[1].content_classification == "flagged"
    assert session.frames[1].model_classification == "cleared"
    assert load_human_decisions(session)[frames[1]["frame_key"]].classification == "flagged"


def test_unassessed_frames_must_be_resolved_in_directed_review_first(tmp_path):
    run, _ = _write_run(tmp_path, ["flagged", "unassessed", "cleared"])
    session = load_directed_review_session(run)

    with pytest.raises(DirectedBlockError, match="remain unassessed"):
        build_block_draft(session, {})


def test_editorial_overrides_validate_frame_keys_and_status_values(tmp_path):
    run, frames = _write_run(tmp_path, ["flagged", "cleared"])
    session = load_directed_review_session(run)

    with pytest.raises(DirectedBlockError, match="unknown frames"):
        build_block_draft(session, {}, {"not-a-frame": "keep"})
    with pytest.raises(DirectedBlockError, match="cut"):
        build_block_draft(session, {}, {frames[0]["frame_key"]: "maybe"})


def test_block_revision_persists_editorial_layer_and_source_fingerprint(tmp_path):
    run, frames = _write_run(tmp_path, ["flagged", "cleared", "flagged"])
    session = load_directed_review_session(run)
    overrides = {frames[0]["frame_key"]: "keep", frames[1]["frame_key"]: "cut"}
    draft = build_block_draft(session, {}, overrides)

    path = save_block_draft(session, draft)
    assert path.name == "revision-001.json"
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert payload["schema_version"] == "1.2.0"
    assert payload["source_run_id"] == session.run_id
    assert payload["decision_fingerprint"] == draft.decision_fingerprint
    assert payload["editorial_overrides"] == overrides
    assert payload["cut_frame_keys"] == list(draft.cut_frame_keys)
    assert payload["keep_frame_keys"] == list(draft.keep_frame_keys)
    assert len(block_draft_payload(draft)["frames"]) == 3


def test_final_window_ends_at_last_sample_plus_sampling_interval_not_scene_end(tmp_path):
    run, frames = _write_run(tmp_path, ["cleared", "flagged", "flagged"])
    session = load_directed_review_session(run)

    draft = build_block_draft(session, {})

    assert draft.blocks[0].frame_keys == (
        frames[1]["frame_key"],
        frames[2]["frame_key"],
    )
    assert draft.blocks[0].start_timestamp == "0.25"
    assert draft.blocks[0].end_timestamp == "0.75"
    assert draft.frames[-1].end_timestamp == "0.75"
