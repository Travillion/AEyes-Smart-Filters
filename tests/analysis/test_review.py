import json
from decimal import Decimal
from fractions import Fraction
from types import SimpleNamespace

import numpy as np

import pytest

from aeyes.analysis.artifacts import (
    FrameObservation,
    MovieIdentity,
    ObservationStatus,
    ProcessingMetadata,
    WindowArtifact,
    write_window_artifact,
)
from aeyes.analysis.movie_run_manifest import (
    create_movie_run_manifest,
    finish_movie_run_manifest,
    mark_movie_window_completed,
)
from aeyes.analysis.review import (
    ReviewDataError,
    ReviewOutcome,
    clear_review_decision,
    load_review_decisions,
    load_review_session,
    rebuild_review_evidence,
    review_decisions_path,
    save_review_decision,
)
from aeyes.video.timestamps import TimeRange


def _processing():
    return ProcessingMetadata(
        stage="pass1",
        created_at="2026-12-05T12:00:00Z",
        model_id="test-model",
        prompt_version="pass1-test",
        response_schema_version="pass1-test",
        sampling={"sample_rate": 6},
        preprocessing_version="test",
        algorithm_version="test",
    )


def _observation(observation_id, timestamp, status=ObservationStatus.SUSPICIOUS):
    return FrameObservation(
        observation_id=observation_id,
        timestamp=Decimal(timestamp),
        pts=int(Decimal(timestamp) * 25),
        time_base_numerator=1,
        time_base_denominator=25,
        status=status,
        reason=f"Model reason for {observation_id}",
        source_window_index=0,
        source_frame_index=int(Decimal(timestamp) * 25),
        request_round=0,
        model_id="test-model",
        category="nudity"
        if status in {ObservationStatus.SUSPICIOUS, ObservationStatus.QUALIFYING}
        else None,
    )


def _make_run(tmp_path, observations=None, *, cutsheet=False, movie_path=None):
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    source = movie_path or (tmp_path / "Test.mkv")
    if not source.exists():
        source.write_bytes(b"test movie source")
    stat = source.stat()
    movie = MovieIdentity(
        source_path=str(source.resolve()),
        file_size_bytes=stat.st_size,
        modified_time_ns=stat.st_mtime_ns,
        fingerprint="sha256:test",
        duration_seconds=Decimal(60),
    )
    processing = _processing()
    manifest_path = create_movie_run_manifest(
        run_dir / "run-manifest.json",
        run_id="review-test-run",
        movie=movie,
        processing=processing,
        analysis_range=TimeRange(Decimal(0), Decimal(10)),
        expected_windows=[(Decimal(0), Decimal(10))],
        configuration={"cutsheet_enabled": cutsheet},
    )
    artifact = WindowArtifact(
        run_id="review-test-run",
        movie=movie,
        window_index=0,
        start_seconds=Decimal(0),
        end_seconds=Decimal(10),
        processing=processing,
        interactions=(),
        observations=tuple(
            observations
            or (
                _observation("obs-late", "8.0"),
                _observation("obs-early", "2.0"),
                _observation("obs-clear", "4.0", ObservationStatus.CLEAR),
            )
        ),
    )
    artifact_path = write_window_artifact(run_dir, artifact)
    mark_movie_window_completed(manifest_path, window_index=0, artifact_path=artifact_path)
    finish_movie_run_manifest(manifest_path, status="completed")
    return run_dir


def test_review_session_loads_only_reviewable_observations_in_timestamp_order(tmp_path):
    run_dir = _make_run(tmp_path)
    session = load_review_session(run_dir)

    assert session.run_id == "review-test-run"
    assert session.run_status == "completed"
    assert [item.observation_id for item in session.items] == ["obs-early", "obs-late"]
    assert all(item.evidence_path is None for item in session.items)


def test_review_decisions_are_binary_and_absence_means_unreviewed(tmp_path):
    run_dir = _make_run(tmp_path)
    session = load_review_session(run_dir)

    assert set(ReviewOutcome) == {ReviewOutcome.KEEP, ReviewOutcome.REJECT}
    assert load_review_decisions(session) == {}

    keep = save_review_decision(session, "obs-early", ReviewOutcome.KEEP)
    reject = save_review_decision(session, "obs-late", "reject")
    decisions = load_review_decisions(session)

    assert keep.outcome is ReviewOutcome.KEEP
    assert reject.outcome is ReviewOutcome.REJECT
    assert decisions == {"obs-early": keep, "obs-late": reject}
    assert set(decisions) == {"obs-early", "obs-late"}


def test_review_decision_can_be_replaced_and_note_is_preserved(tmp_path):
    run_dir = _make_run(tmp_path)
    session = load_review_session(run_dir)

    first = save_review_decision(session, "obs-early", "keep")
    updated = save_review_decision(
        session, "obs-early", "reject", note="Confirmed harmless context."
    )

    assert updated.outcome is ReviewOutcome.REJECT
    assert updated.note == "Confirmed harmless context."
    assert updated.updated_at >= first.updated_at
    assert load_review_decisions(session)["obs-early"] == updated


def test_review_decisions_reject_unknown_observation_ids(tmp_path):
    session = load_review_session(_make_run(tmp_path))

    with pytest.raises(ReviewDataError, match="Unknown review observation ID"):
        save_review_decision(session, "not-in-this-run", "keep")


def test_review_decision_file_rejects_legacy_or_unknown_outcomes(tmp_path):
    run_dir = _make_run(tmp_path)
    session = load_review_session(run_dir)
    path = review_decisions_path(run_dir)
    path.parent.mkdir(parents=True)
    path.write_text(
        json.dumps(
            {
                "schema_version": "1.0.0",
                "run_id": session.run_id,
                "decisions": {
                    "obs-early": {
                        "outcome": "uncertain",
                        "updated_at": "2026-12-05T12:00:00Z",
                    }
                },
            }
        ),
        encoding="utf-8",
    )

    with pytest.raises(ReviewDataError, match="Invalid review outcome"):
        load_review_decisions(session)


def test_review_decision_write_failure_preserves_previous_file(tmp_path, monkeypatch):
    import aeyes.analysis.review as review_module

    run_dir = _make_run(tmp_path)
    session = load_review_session(run_dir)
    save_review_decision(session, "obs-early", "keep")
    path = review_decisions_path(run_dir)
    original = path.read_bytes()

    def fail_replace(source, destination):
        raise OSError("simulated review publication failure")

    monkeypatch.setattr(review_module.os, "replace", fail_replace)
    with pytest.raises(OSError, match="simulated review publication failure"):
        save_review_decision(session, "obs-late", "reject")

    assert path.read_bytes() == original
    assert list(path.parent.glob("*.tmp")) == []
    assert list(path.parent.glob(".*.tmp")) == []


def test_cutsheet_evidence_is_joined_by_observation_id(tmp_path):
    from PIL import Image

    run_dir = _make_run(tmp_path)
    frames_dir = run_dir / "cutsheet" / "frames"
    frames_dir.mkdir(parents=True)
    image_path = frames_dir / "obs-early.png"
    Image.new("RGB", (2, 2)).save(image_path)
    (run_dir / "cutsheet" / "manifest.json").write_text(
        json.dumps(
            {
                "schema_version": "1.0",
                "windows": [0],
                "frames": [
                    {
                        "timestamp_seconds": "2.0",
                        "window_index": 0,
                        "observation_ids": ["obs-early"],
                        "image": "frames/obs-early.png",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    session = load_review_session(run_dir)
    by_id = {item.observation_id: item for item in session.items}

    assert by_id["obs-early"].evidence_path == image_path
    assert by_id["obs-late"].evidence_path is None



def test_missing_cutsheet_snapshot_can_be_rebuilt_from_verified_source_frame(
    tmp_path, monkeypatch
):
    from PIL import Image
    import aeyes.analysis.review as review_module

    movie_path = tmp_path / "source.mkv"
    movie_path.write_bytes(b"unchanged source movie")
    run_dir = _make_run(tmp_path, movie_path=movie_path)
    (run_dir / "cutsheet" / "frames").mkdir(parents=True)
    (run_dir / "cutsheet" / "manifest.json").write_text(
        json.dumps(
            {
                "schema_version": "1.0",
                "windows": [0],
                "frames": [
                    {
                        "timestamp_seconds": "2.0",
                        "window_index": 0,
                        "pts": 50,
                        "time_base_numerator": 1,
                        "time_base_denominator": 25,
                        "observation_ids": ["obs-early"],
                        "image": "frames/obs-early.png",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    session = load_review_session(run_dir)
    frame = SimpleNamespace(
        timestamp=Decimal("2.0"),
        pts=50,
        time_base=Fraction(1, 25),
        width=2,
        height=2,
        image=np.zeros((2, 2, 3), dtype=np.uint8),
    )
    monkeypatch.setattr(
        review_module,
        "iter_frames_at_timestamps",
        lambda *args, **kwargs: iter((frame,)),
    )

    rebuilt = rebuild_review_evidence(session, "obs-early")

    assert rebuilt.is_file()
    with Image.open(rebuilt) as image:
        assert image.size == (2, 2)

def test_clearing_a_decision_returns_observation_to_unreviewed(tmp_path):
    session = load_review_session(_make_run(tmp_path))
    save_review_decision(session, "obs-early", "keep")

    assert clear_review_decision(session, "obs-early") is True
    assert clear_review_decision(session, "obs-early") is False
    assert load_review_decisions(session) == {}
