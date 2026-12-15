import json
from decimal import Decimal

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


def test_model_only_flagged_frames_form_sequences_and_cleared_gap_is_not_auto_merged(tmp_path):
    run, frames = _write_run(
        tmp_path, ["flagged", "flagged", "cleared", "flagged", "unassessed", "flagged"]
    )
    session = load_directed_review_session(run)
    draft = build_block_draft(session, {})

    assert [sequence.frame_keys for sequence in draft.sequences] == [
        (frames[0]["frame_key"], frames[1]["frame_key"]),
        (frames[3]["frame_key"],),
        (frames[5]["frame_key"],),
    ]
    assert len(draft.gaps) == 1
    assert draft.unresolved_frame_keys == (frames[4]["frame_key"],)
    assert len(draft.blocks) == 3
    assert sum(block.model_only_count for block in draft.blocks) == 4


def test_human_override_changes_effective_classification_without_mutating_model_result(tmp_path):
    run, frames = _write_run(tmp_path, ["flagged", "cleared", "flagged"])
    session = load_directed_review_session(run)
    save_human_classification(session, frames[1]["frame_key"], "flagged")
    decisions = load_human_decisions(session)

    draft = build_block_draft(session, decisions)

    assert len(draft.sequences) == 1
    assert draft.sequences[0].frame_keys == tuple(frame["frame_key"] for frame in frames)
    assert draft.sequences[0].human_overridden_count == 1
    assert session.frames[1].model_classification == "cleared"


def test_only_explicit_merge_of_adjacent_sequences_across_cleared_gap_joins_block(tmp_path):
    run, frames = _write_run(tmp_path, ["flagged", "cleared", "flagged"])
    session = load_directed_review_session(run)
    draft = build_block_draft(session, {})
    merged = build_block_draft(
        session, {}, ((draft.sequences[0].sequence_id, draft.sequences[1].sequence_id),)
    )

    assert len(draft.blocks) == 2
    assert len(merged.blocks) == 1
    assert merged.blocks[0].frame_keys == (frames[0]["frame_key"], frames[2]["frame_key"])


def test_unassessed_gap_cannot_be_merged_and_draft_persists_as_new_revision(tmp_path):
    run, _ = _write_run(tmp_path, ["flagged", "unassessed", "flagged"])
    session = load_directed_review_session(run)
    draft = build_block_draft(session, {})

    assert draft.gaps == ()
    assert len(draft.blocks) == 2
    path = save_block_draft(session, draft)
    assert path.name == "revision-001.json"
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert payload["source_run_id"] == session.run_id
    assert payload["unresolved_frame_keys"] == list(draft.unresolved_frame_keys)


def test_editorially_excluded_flagged_frame_splits_sequence_and_is_preserved_in_draft(tmp_path):
    run, frames = _write_run(
        tmp_path, ["flagged", "flagged", "flagged", "flagged", "flagged"]
    )
    session = load_directed_review_session(run)
    excluded_key = frames[2]["frame_key"]

    draft = build_block_draft(session, {}, excluded_frame_keys=(excluded_key,))

    assert [sequence.frame_keys for sequence in draft.sequences] == [
        (frames[0]["frame_key"], frames[1]["frame_key"]),
        (frames[3]["frame_key"], frames[4]["frame_key"]),
    ]
    assert len(draft.blocks) == 2
    assert len(draft.gaps) == 1
    assert draft.gaps[0].classification == "excluded"
    assert draft.gaps[0].frame_keys == (excluded_key,)
    assert draft.excluded_frame_keys == (excluded_key,)
    assert all(frame.model_classification == "flagged" for frame in session.frames)

    payload = block_draft_payload(draft)
    assert payload["schema_version"] == "1.1.0"
    assert payload["excluded_frame_keys"] == [excluded_key]


def test_editorially_excluded_frame_cannot_be_bridged_by_gap_merge(tmp_path):
    run, frames = _write_run(tmp_path, ["flagged", "flagged", "flagged"])
    session = load_directed_review_session(run)
    excluded_key = frames[1]["frame_key"]
    initial = build_block_draft(session, {}, excluded_frame_keys=(excluded_key,))

    try:
        build_block_draft(
            session,
            {},
            ((initial.sequences[0].sequence_id, initial.sequences[1].sequence_id),),
            (excluded_key,),
        )
    except DirectedBlockError as exc:
            assert "cannot be merged" in str(exc).lower()
    else:
        raise AssertionError("An excluded flagged frame must never be merged back into a cut.")

