from decimal import Decimal
from fractions import Fraction

import pytest

from aeyes.analysis.ffmpeg_scdet import (
    ScdetDetection,
    consolidate_scdet_detections,
)


def detection(frame: int, timestamp: str, score: float) -> ScdetDetection:
    return ScdetDetection(
        frame_number=frame,
        timestamp=Decimal(timestamp),
        pts=frame * 1001,
        time_base=Fraction(1, 24000),
        score=score,
    )


def test_consolidation_keeps_earliest_frame_not_highest_score() -> None:
    detections = (
        detection(101, "4.212", 3.2),
        detection(103, "4.295", 18.7),
    )

    clusters = consolidate_scdet_detections(detections)

    assert len(clusters) == 1
    assert clusters[0].representative == detections[0]
    assert clusters[0].detections == detections


def test_consolidation_groups_transitively_within_two_source_frames() -> None:
    detections = (
        detection(10, "0.417", 2.1),
        detection(12, "0.500", 8.4),
        detection(14, "0.584", 5.0),
        detection(17, "0.709", 9.1),
    )

    clusters = consolidate_scdet_detections(detections)

    assert [cluster.representative.frame_number for cluster in clusters] == [10, 17]
    assert [len(cluster.detections) for cluster in clusters] == [3, 1]


def test_consolidation_sorts_input_and_preserves_raw_detection_metadata() -> None:
    later = detection(52, "2.169", 12.0)
    earlier = detection(50, "2.085", 2.0)

    clusters = consolidate_scdet_detections((later, earlier))

    assert clusters[0].representative is earlier
    assert clusters[0].detections == (earlier, later)
    assert clusters[0].detections[1].pts == later.pts
    assert clusters[0].detections[1].time_base == later.time_base
    assert clusters[0].detections[1].score == later.score


def test_detections_more_than_two_source_frames_apart_remain_separate() -> None:
    clusters = consolidate_scdet_detections(
        (detection(10, "0.417", 4.0), detection(13, "0.542", 4.1))
    )

    assert len(clusters) == 2


def test_empty_detection_list_returns_no_clusters() -> None:
    assert consolidate_scdet_detections(()) == ()


@pytest.mark.parametrize("gap", [-1, True, 1.5])
def test_invalid_frame_gap_is_rejected(gap: int) -> None:
    with pytest.raises(ValueError, match="non-negative integer"):
        consolidate_scdet_detections((), max_frame_gap=gap)  # type: ignore[arg-type]


def test_duplicate_detection_frame_is_rejected() -> None:
    with pytest.raises(ValueError, match="one scdet detection per source frame"):
        consolidate_scdet_detections(
            (detection(10, "0.417", 2.0), detection(10, "0.418", 3.0))
        )
