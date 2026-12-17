from decimal import Decimal
from fractions import Fraction

import pytest

from aeyes.analysis.ffmpeg_scdet import (
    ScdetDetection,
    consolidate_scdet_detections,
    parse_scdet_metadata,
)


def detection(frame: int, timestamp: str, score: float) -> ScdetDetection:
    return ScdetDetection(
        frame_number=frame,
        timestamp=Decimal(timestamp),
        pts=frame * 1001,
        time_base=Fraction(1, 24000),
        score=score,
        scdet_time=Decimal(timestamp),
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
def test_invalid_frame_gap_is_rejected(gap: object) -> None:
    with pytest.raises(ValueError, match="non-negative integer"):
        consolidate_scdet_detections((), max_frame_gap=gap)  # type: ignore[arg-type]


def test_duplicate_detection_frame_is_rejected() -> None:
    with pytest.raises(ValueError, match="one scdet detection per source frame"):
        consolidate_scdet_detections((detection(10, "0.417", 2.0), detection(10, "0.418", 3.0)))


def test_metadata_parser_uses_integer_pts_and_stream_time_base() -> None:
    metadata = """frame:12 pts:12012 pts_time:0.5005
lavfi.scd.score=2.750000
lavfi.scd.time=0.5005
frame:18 pts:18018 pts_time:0.75075
lavfi.scd.score=8.125000
lavfi.scd.time=0.75075
"""
    detections = parse_scdet_metadata(
        metadata,
        time_base=Fraction(1, 24000),
    )

    assert len(detections) == 2
    assert detections[0].frame_number == 12
    assert detections[0].pts == 12012
    assert detections[0].timestamp == Decimal(12012) / Decimal(24000)
    assert detections[0].score == 2.75
    assert detections[0].scdet_time == Decimal("0.5005")
    assert detections[1].frame_number == 18
    assert detections[1].timestamp == Decimal(18018) / Decimal(24000)


def test_metadata_parser_applies_movie_timeline_origin() -> None:
    detections = parse_scdet_metadata(
        "frame:2 pts:48000 pts_time:2.0\nlavfi.scd.score=4.0\nlavfi.scd.time=2.0\n",
        time_base=Fraction(1, 24000),
        timeline_origin=Decimal("1.25"),
    )

    assert detections[0].timestamp == Decimal("0.75")


def test_metadata_parser_ignores_frames_without_scdet_score() -> None:
    metadata = """frame:0 pts:0 pts_time:0
frame:1 pts:1001 pts_time:0.0417
"""
    assert parse_scdet_metadata(metadata, time_base=Fraction(1, 24000)) == ()


def test_metadata_parser_requires_event_marker_even_when_score_is_present() -> None:
    metadata = """frame:0 pts:0 pts_time:0
lavfi.scd.score=0.000
frame:1 pts:1001 pts_time:0.0417
lavfi.scd.score=0.238
lavfi.scd.time=0.0417
"""
    detections = parse_scdet_metadata(metadata, time_base=Fraction(1, 24000))

    assert len(detections) == 1
    assert detections[0].frame_number == 1
    assert detections[0].score == 0.238
    assert detections[0].scdet_time == Decimal("0.0417")


def test_metadata_parser_ignores_event_marker_without_score() -> None:
    metadata = """frame:0 pts:100 pts_time:0.1
lavfi.scd.time=0.1
"""
    assert parse_scdet_metadata(metadata, time_base=Fraction(1, 1000)) == ()



def test_parser_accepts_ffmpeg_metadata_log_prefix_and_optional_pts_time() -> None:
    metadata = """[Parsed_metadata_1 @ 0000019e51c8c580] frame:1 pts:100058
[Parsed_metadata_1 @ 0000019e51c8c580] lavfi.scd.score=0.238
[Parsed_metadata_1 @ 0000019e51c8c580] lavfi.scd.time=100.058
"""
    detections = parse_scdet_metadata(
        metadata,
        time_base=Fraction(1, 1000),
    )

    assert len(detections) == 1
    assert detections[0].frame_number == 1
    assert detections[0].timestamp == Decimal("100.058")
