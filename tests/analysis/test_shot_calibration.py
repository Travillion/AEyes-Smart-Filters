import json
from decimal import Decimal
from fractions import Fraction
from pathlib import Path
from threading import Thread
from urllib.request import Request, urlopen

import numpy as np
from PIL import Image

from aeyes.analysis.shot_calibration import (
    _match_one_to_one,
    calibrate_hard_cuts,
    create_reference_template,
)
from aeyes.analysis.shot_calibration_review_server import create_shot_calibration_server
from aeyes.analysis.shot_detection import (
    ShotDetectionStatus,
    assess_shot_boundaries,
)
from aeyes.video.sampler import SampledFrame


def make_frame(index: int, timestamp: str, image: np.ndarray) -> SampledFrame:
    return SampledFrame(
        index=index,
        requested_timestamp=Decimal(timestamp),
        timestamp=Decimal(timestamp),
        pts=index,
        time_base=Fraction(1, 10),
        width=image.shape[1],
        height=image.shape[0],
        image=image.astype(np.uint8),
    )


def stable_image(value: int, seed: int) -> np.ndarray:
    rng = np.random.default_rng(seed)
    noise = rng.integers(-2, 3, size=(32, 48, 3))
    return np.clip(value + noise, 0, 255).astype(np.uint8)


def test_all_boundary_assessment_finds_hard_cut_once():
    frames = [
        make_frame(0, "0.0", stable_image(25, 1)),
        make_frame(1, "0.1", stable_image(27, 2)),
        make_frame(2, "0.2", stable_image(24, 3)),
        make_frame(3, "0.3", stable_image(220, 4)),
        make_frame(4, "0.4", stable_image(218, 5)),
        make_frame(5, "0.5", stable_image(221, 6)),
    ]

    results = assess_shot_boundaries(frames)

    accepted = [item for item in results if item.status == ShotDetectionStatus.TRANSITION]
    assert [item.transition_timestamp for item in accepted] == [Decimal("0.3")]


def test_reference_matching_maximizes_matches_before_minimizing_error():
    matches, missed, unmatched = _match_one_to_one(
        [Decimal("10.0"), Decimal("10.1")],
        [Decimal("10.04"), Decimal("9.95")],
        Decimal("0.1"),
    )

    assert len(matches) == 2
    assert missed == []
    assert unmatched == []


def test_reference_matching_is_one_to_one_and_prefers_closest_pair():
    matches, missed, unmatched = _match_one_to_one(
        [Decimal("10.0"), Decimal("10.2")],
        [Decimal("10.1"), Decimal("10.25")],
        Decimal("0.15"),
    )

    assert matches == [
        (Decimal("10.0"), Decimal("10.1")),
        (Decimal("10.2"), Decimal("10.25")),
    ]
    assert missed == []
    assert unmatched == []


def _write_test_archive(root: Path) -> Path:
    image_directory = root / "frame-archive"
    image_directory.mkdir(parents=True)
    images = [
        stable_image(25, 1),
        stable_image(27, 2),
        stable_image(24, 3),
        stable_image(220, 4),
        stable_image(218, 5),
        stable_image(221, 6),
        stable_image(40, 7),
        stable_image(42, 8),
    ]
    frames = []
    for index, pixels in enumerate(images):
        filename = f"frame_{index + 1:06d}.jpg"
        Image.fromarray(pixels).save(image_directory / filename, format="JPEG", quality=100)
        timestamp = Decimal(index) / Decimal(10)
        frames.append(
            {
                "frame_id": filename[:-4],
                "requested_timestamp": str(timestamp),
                "actual_timestamp": str(timestamp),
                "pts": index,
                "time_base_numerator": 1,
                "time_base_denominator": 10,
                "image_path": f"frame-archive/{filename}",
            }
        )
    manifest = {
        "schema_version": "1.0.0",
        "archive_id": "archive-test-001",
        "movie": {"fingerprint": "movie-fingerprint"},
        "scene": {"id": "scene-test", "start_seconds": "0", "end_seconds": "1"},
        "frames": frames,
    }
    path = root / "archive-manifest.json"
    path.write_text(json.dumps(manifest), encoding="utf-8")
    return path


def test_calibration_writes_json_and_html_and_reports_hard_cut_recall(tmp_path):
    archive_path = _write_test_archive(tmp_path)
    reference_path = tmp_path / "hard-cut-reference.json"
    create_reference_template(archive_path, reference_path)
    reference = json.loads(reference_path.read_text(encoding="utf-8"))
    reference["hard_cuts"] = [{"timestamp": "0.3", "note": "Test cut"}]
    reference["reviewed_false_positives"] = ["0.6"]
    reference_path.write_text(json.dumps(reference), encoding="utf-8")

    output = calibrate_hard_cuts(
        archive_path,
        reference_path,
        tmp_path / "calibration.json",
    )

    result = json.loads(output.read_text(encoding="utf-8"))
    assert result["metrics"]["reference_count"] == 1
    assert result["metrics"]["matched_count"] == 1
    assert result["metrics"]["missed_count"] == 0
    assert result["metrics"]["recall"] == 1.0
    assert result["metrics"]["reviewed_false_positive_count"] == 1
    assert result["metrics"]["reviewed_precision"] == 0.5
    sweep = result["threshold_sweep"]
    assert {row["minimum_change_score"] for row in sweep} >= {0.1, 0.42, 0.5}
    assert all(
        row["score_candidate_count"] >= row["consistency_qualified_count"]
        for row in sweep
    )
    cut_assessment = next(
        item for item in result["assessments"] if item["candidate_timestamp"] == "0.3"
    )
    assert cut_assessment["acceptance_gates"]["score_pass"] is True
    assert cut_assessment["acceptance_gates"]["consistency_pass"] is True
    assert cut_assessment["failed_gates"] == []
    assert output.with_suffix(".html").is_file()



def test_visual_review_saves_exact_frame_timestamps_and_restores_labels(tmp_path):
    archive_path = _write_test_archive(tmp_path)
    server = create_shot_calibration_server(
        archive_path,
        minimum_change_score=0.2,
        maximum_side_change_score=0.25,
        minimum_consistency_ratio=1.5,
    )
    assert server.minimum_change_score == 0.2
    assert server.maximum_side_change_score == 0.25
    assert server.minimum_consistency_ratio == 1.5
    worker = Thread(target=server.serve_forever, daemon=True)
    worker.start()
    base_url = f"http://127.0.0.1:{server.server_port}"
    headers = {"X-AEyes-Token": server.review_token}

    def request(path: str, method: str = "GET", payload=None):
        body = json.dumps(payload).encode("utf-8") if payload is not None else None
        req = Request(
            base_url + path,
            data=body,
            headers=headers,
            method=method,
        )
        with urlopen(req, timeout=5) as response:
            if response.headers.get_content_type() == "application/json":
                return json.loads(response.read())
            return response.read()

    try:
        session = request("/api/session")
        assert len(session["frames"]) == 8
        assert session["frames"][3]["timestamp"] == "0.3"
        assert session["frames"][3]["detected"] is True

        request("/api/label/0.3", "PUT", {"label": "hard_cut"})
        request("/api/label/0.6", "PUT", {"label": "false_positive"})

        refreshed = request("/api/session")
        assert refreshed["frames"][3]["hard_cut"] is True
        assert refreshed["frames"][6]["false_positive"] is True

        reference = json.loads(Path(session["reference_path"]).read_text(encoding="utf-8"))
        assert reference["hard_cuts"] == [{"timestamp": "0.3"}]
        assert reference["reviewed_false_positives"] == ["0.6"]
    finally:
        server.shutdown()
        server.server_close()
        worker.join(timeout=5)
