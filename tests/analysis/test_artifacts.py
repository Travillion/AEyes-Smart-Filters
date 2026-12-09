import json
from decimal import Decimal

import pytest

from aeyes.analysis.artifacts import (
    ARTIFACT_SCHEMA_VERSION,
    ArtifactValidationError,
    FrameObservation,
    ImageAvailability,
    ImageReference,
    ModelInteraction,
    MovieIdentity,
    ObservationStatus,
    ProcessingMetadata,
    WindowArtifact,
    artifact_from_dict,
    artifact_to_dict,
    read_window_artifact,
    window_artifact_filename,
    write_window_artifact,
)


def make_processing():
    return ProcessingMetadata(
        stage="pass1_window",
        created_at="2026-12-02T12:00:00Z",
        model_id="ollama/gemma4:12b",
        prompt_version="pass1-iterative-v2",
        response_schema_version="iterative-response-v2",
        sampling={"sample_rate": 2, "window_seconds": "15", "overlap_seconds": "3"},
        preprocessing_version="hdr-sdr-normalization-v1",
        algorithm_version="pass1-pipeline-v1",
    )


def make_observation(image=None):
    return FrameObservation(
        observation_id="w000003-f000007-r01",
        timestamp=Decimal("36.0416666667"),
        pts=8641,
        time_base_numerator=1,
        time_base_denominator=240,
        status=ObservationStatus.SUSPICIOUS,
        reason="Possible partial exposure; detail is not conclusive.",
        source_window_index=3,
        source_frame_index=7,
        request_round=1,
        model_id="ollama/gemma4:12b",
        category="nudity",
        subcategory="female_breast",
        confidence=Decimal("0.72"),
        image=image,
    )


def make_artifact(observations=None):
    return WindowArtifact(
        run_id="run-20261202-001",
        movie=MovieIdentity(
            source_path="E:/Movies/Example/Example.mkv",
            file_size_bytes=123456789,
            modified_time_ns=1764680000000000000,
            fingerprint="sha256:abc123",
            duration_seconds=Decimal("7200.1234567"),
        ),
        window_index=3,
        start_seconds=Decimal(36),
        end_seconds=Decimal(48),
        processing=make_processing(),
        interactions=(
            ModelInteraction(
                request_round=0,
                request={"window_start": "36", "frame_count": 12},
                raw_response='{"decision":"complete","findings":[]}',
                parsed_response={"decision": "complete", "findings": []},
                remaining_image_budget=4,
            ),
        ),
        observations=tuple(observations if observations is not None else (make_observation(),)),
    )


def test_artifact_round_trip_preserves_exact_decimal_values():
    artifact = make_artifact()
    restored = artifact_from_dict(artifact_to_dict(artifact))

    assert restored == artifact
    assert restored.movie.duration_seconds == Decimal("7200.1234567")
    assert restored.observations[0].timestamp == Decimal("36.0416666667")


def test_window_filename_is_sortable_and_human_readable():
    assert window_artifact_filename(0, Decimal(0)) == "window-000000-00-00-00.json"
    assert window_artifact_filename(159, Decimal(1908)) == "window-000159-00-31-48.json"
    assert window_artifact_filename(2, Decimal("12.125")) == "window-000002-00-00-12-f125.json"


def test_window_index_keeps_filenames_unique_even_when_starts_match():
    first = window_artifact_filename(1, Decimal(12))
    second = window_artifact_filename(2, Decimal(12))
    assert first != second


def test_artifact_file_write_and_read(tmp_path):
    expected = make_artifact()
    path = write_window_artifact(tmp_path, expected)

    assert path.name == "window-000003-00-00-36.json"
    assert read_window_artifact(path) == expected
    assert json.loads(path.read_text(encoding="utf-8"))["schema_version"] == ARTIFACT_SCHEMA_VERSION


def test_window_artifact_write_is_idempotent_but_refuses_mutation(tmp_path):
    artifact = make_artifact()
    path = write_window_artifact(tmp_path, artifact)
    assert write_window_artifact(tmp_path, artifact) == path

    changed = make_artifact((make_observation(),))
    changed = WindowArtifact(
        run_id="different-run",
        movie=changed.movie,
        window_index=changed.window_index,
        start_seconds=changed.start_seconds,
        end_seconds=changed.end_seconds,
        processing=changed.processing,
        interactions=changed.interactions,
        observations=changed.observations,
    )
    with pytest.raises(FileExistsError, match="immutable window artifact"):
        write_window_artifact(tmp_path, changed)


def test_artifact_remains_valid_without_retained_images():
    artifact = make_artifact(observations=(make_observation(),))
    payload = artifact_to_dict(artifact)
    assert payload["observations"][0]["image"] is None

    restored = artifact_from_dict(payload)
    assert restored.observations[0].reason == "Possible partial exposure; detail is not conclusive."
    assert restored.observations[0].timestamp == Decimal("36.0416666667")


def test_discarded_image_keeps_reextraction_metadata_without_path():
    image = ImageReference(
        image_id="frame-000007",
        availability=ImageAvailability.DISCARDED,
        requested_timestamp=Decimal(36),
        actual_timestamp=Decimal("36.0416666667"),
        pts=8641,
        time_base_numerator=1,
        time_base_denominator=240,
        width=3840,
        height=2160,
        decoder="software",
        preprocessing_version="hdr-sdr-normalization-v1",
    )
    restored = artifact_from_dict(artifact_to_dict(make_artifact((make_observation(image),))))

    assert restored.observations[0].image.availability is ImageAvailability.DISCARDED
    assert restored.observations[0].image.actual_timestamp == Decimal("36.0416666667")
    assert restored.observations[0].image.relative_path is None


def test_retained_image_requires_relative_path():
    with pytest.raises(ArtifactValidationError, match="require a relative_path"):
        ImageReference(
            image_id="frame-1",
            availability=ImageAvailability.RETAINED,
            requested_timestamp=Decimal(1),
            actual_timestamp=Decimal("1.04"),
            pts=25,
            time_base_numerator=1,
            time_base_denominator=25,
            width=1920,
            height=1080,
        )


def test_observation_must_belong_to_its_window():
    with pytest.raises(ArtifactValidationError, match="inside its source window"):
        make_artifact(
            (
                FrameObservation(
                    observation_id="outside",
                    timestamp=Decimal(48),
                    pts=1200,
                    time_base_numerator=1,
                    time_base_denominator=25,
                    status="clear",
                    reason="No objectionable content visible.",
                    source_window_index=3,
                    source_frame_index=0,
                    request_round=0,
                    model_id="test-model",
                ),
            )
        )


@pytest.mark.parametrize("confidence", [Decimal("-0.1"), Decimal("1.1")])
def test_observation_rejects_confidence_outside_unit_interval(confidence):
    with pytest.raises(ArtifactValidationError, match="between 0 and 1"):
        FrameObservation(
            observation_id="bad-confidence",
            timestamp=Decimal(36),
            pts=900,
            time_base_numerator=1,
            time_base_denominator=25,
            status="qualifying",
            reason="A finding is visible.",
            source_window_index=3,
            source_frame_index=0,
            request_round=0,
            model_id="test-model",
            confidence=confidence,
        )


def test_observation_rejects_category_subcategory_mismatch():
    with pytest.raises(ArtifactValidationError, match="not valid for category"):
        FrameObservation(
            observation_id="bad-taxonomy",
            timestamp=Decimal(36),
            pts=900,
            time_base_numerator=1,
            time_base_denominator=25,
            status="qualifying",
            reason="A finding is visible.",
            source_window_index=3,
            source_frame_index=0,
            request_round=0,
            model_id="test-model",
            category="gore",
            subcategory="female_breast",
        )


def test_unknown_schema_version_is_rejected():
    payload = artifact_to_dict(make_artifact())
    payload["schema_version"] = "99.0.0"
    with pytest.raises(ArtifactValidationError, match="Unsupported artifact schema version"):
        artifact_from_dict(payload)


def test_non_finite_decimal_is_rejected():
    with pytest.raises(ArtifactValidationError, match="finite"):
        FrameObservation(
            observation_id="bad-time",
            timestamp=Decimal("NaN"),
            pts=0,
            time_base_numerator=1,
            time_base_denominator=25,
            status="clear",
            reason="Clear.",
            source_window_index=0,
            source_frame_index=0,
            request_round=0,
            model_id="test-model",
        )


def test_window_artifact_write_failure_never_publishes_partial_final_file(tmp_path, monkeypatch):
    import aeyes.analysis.artifacts as artifacts_module

    def fail_link(source, destination):
        raise OSError("simulated publication failure")

    monkeypatch.setattr(artifacts_module.os, "link", fail_link)
    with pytest.raises(OSError, match="publication failure"):
        write_window_artifact(tmp_path, make_artifact())

    assert not (tmp_path / "window-000003-00-00-36.json").exists()
    assert list(tmp_path.glob("*.tmp")) == []
    assert list(tmp_path.glob(".*.tmp")) == []
