from decimal import Decimal
from fractions import Fraction

import numpy as np
import pytest

from aeyes.analysis.iterative_pipeline import analyze_windows_iteratively
from aeyes.analysis.sampling_plan import (
    PlannedFrame,
    plan_initial_frame_transfer,
)
from aeyes.analysis.selective_transfer import (
    iter_selective_analysis_windows,
    route_planned_frames,
)
from aeyes.analysis.windows import AnalysisWindow
from aeyes.video.sampler import SampledFrame, SampledFrameMetadata
from aeyes.video.timestamps import TimeRange


def metadata(
    index: int, timestamp: str, requested_timestamp: str | None = None
) -> SampledFrameMetadata:
    value = Decimal(timestamp)
    requested = value if requested_timestamp is None else Decimal(requested_timestamp)
    return SampledFrameMetadata(
        index=index,
        requested_timestamp=requested,
        timestamp=value,
        pts=index,
        time_base=Fraction(1, 1),
        width=8,
        height=6,
    )


def image(frame: PlannedFrame, index: int) -> SampledFrame:
    return SampledFrame(
        index=index,
        # The second image pass targets the already-resolved source timestamp.
        requested_timestamp=frame.timestamp,
        timestamp=frame.timestamp,
        pts=frame.key.pts,
        time_base=frame.key.time_base,
        width=frame.width,
        height=frame.height,
        image=np.zeros((frame.height, frame.width, 3), dtype=np.uint8),
    )


def fixture():
    shared = (
        metadata(2, "2", "1.9"),
        metadata(3, "3", "2.9"),
    )
    first = AnalysisWindow(
        0,
        TimeRange(Decimal(0), Decimal(4)),
        (metadata(0, "0"), metadata(1, "1"), *shared),
    )
    second = AnalysisWindow(
        1,
        TimeRange(Decimal(2), Decimal(6)),
        (*shared, metadata(4, "4"), metadata(5, "5")),
    )
    windows = (first, second)
    plan = plan_initial_frame_transfer(windows, image_budget=12)
    frames = tuple(image(item, index) for index, item in enumerate(plan.frames))
    return windows, plan, frames


def test_routes_unique_images_to_each_window_and_shares_overlap():
    windows, plan, frames = fixture()

    routed = route_planned_frames(plan, windows, frames)

    assert [window.index for window in routed] == [0, 1]
    assert [[frame.pts for frame in window.frames] for window in routed] == [
        [0, 1, 2, 3],
        [2, 3, 4, 5],
    ]
    assert [frame.index for frame in routed[0].frames] == [0, 1, 2, 3]
    assert [frame.index for frame in routed[1].frames] == [0, 1, 2, 3]
    assert routed[0].frames[2].image is routed[1].frames[0].image
    assert routed[0].frames[2].requested_timestamp == Decimal("1.9")
    assert routed[1].frames[0].requested_timestamp == Decimal("1.9")
    assert routed[0].frames[2].timestamp == Decimal(2)
    assert routed[0].frames[2].timestamp_error == Decimal("0.1")
    assert len(frames) == len(plan.frames) == 6


def test_rejects_missing_planned_image():
    windows, plan, frames = fixture()

    with pytest.raises(ValueError, match="omitted"):
        route_planned_frames(plan, windows, frames[:-1])


def test_rejects_duplicate_image():
    windows, plan, frames = fixture()

    with pytest.raises(ValueError, match="duplicate"):
        route_planned_frames(plan, windows, (*frames, frames[0]))


def test_rejects_unplanned_image():
    windows, plan, frames = fixture()
    extra = image(
        PlannedFrame(
            key=plan.frames[0].key.__class__(99, Fraction(1, 1)),
            requested_timestamp=Decimal(99),
            timestamp=Decimal(99),
            width=8,
            height=6,
        ),
        len(frames),
    )

    with pytest.raises(ValueError, match="unplanned"):
        route_planned_frames(plan, windows, (*frames, extra))


def test_rejects_metadata_window_mismatch():
    windows, plan, frames = fixture()
    wrong = (windows[1], windows[0])

    with pytest.raises(ValueError, match="order"):
        route_planned_frames(plan, wrong, frames)


def test_selective_window_batches_are_bounded_and_preserve_overlap(tmp_path, monkeypatch):
    windows = (
        AnalysisWindow(
            0,
            TimeRange(Decimal(0), Decimal(3)),
            tuple(metadata(i, str(i)) for i in (0, 1, 2)),
        ),
        AnalysisWindow(
            1,
            TimeRange(Decimal(2), Decimal(5)),
            tuple(metadata(i, str(i)) for i in (2, 3, 4)),
        ),
        AnalysisWindow(
            2,
            TimeRange(Decimal(4), Decimal(7)),
            tuple(metadata(i, str(i)) for i in (4, 5, 6)),
        ),
    )
    calls = []

    def fake_sampler(media_path, schedule, decoder):
        calls.append((schedule, decoder))
        plan = plan_initial_frame_transfer(
            tuple(
                window
                for window in windows
                if any(Fraction(frame.timestamp) in schedule.targets for frame in window.frames)
            ),
            image_budget=2,
        )
        return iter(
            image(item, index)
            for index, item in enumerate(plan.frames)
            if Fraction(item.timestamp) in schedule.targets
        )

    monkeypatch.setattr(
        "aeyes.analysis.selective_transfer.iter_scheduled_frames",
        fake_sampler,
    )

    routed = tuple(
        iter_selective_analysis_windows(
            tmp_path / "movie.mkv",
            windows,
            decoder="software",
            image_budget=2,
            max_images_per_batch=3,
        )
    )

    assert [window.index for window in routed] == [0, 1, 2]
    assert [len(schedule.targets) for schedule, _ in calls] == [3, 2]
    assert all(decoder == "software" for _, decoder in calls)
    assert routed[0].frames[-1].image is routed[1].frames[0].image
    # A shared source frame at a batch boundary is deliberately decoded again
    # rather than retained in a movie-long image cache.
    assert routed[1].frames[-1].pts == routed[2].frames[0].pts
    assert routed[1].frames[-1].image is not routed[2].frames[0].image


def test_iterative_lookahead_is_preserved_across_image_batch_boundaries(tmp_path, monkeypatch):
    windows = (
        AnalysisWindow(
            0,
            TimeRange(Decimal(0), Decimal(3)),
            tuple(metadata(i, str(i)) for i in (0, 1, 2)),
        ),
        AnalysisWindow(
            1,
            TimeRange(Decimal(2), Decimal(5)),
            tuple(metadata(i, str(i)) for i in (2, 3, 4)),
        ),
        AnalysisWindow(
            2,
            TimeRange(Decimal(4), Decimal(7)),
            tuple(metadata(i, str(i)) for i in (4, 5, 6)),
        ),
    )

    def fake_sampler(media_path, schedule, decoder):
        plan = plan_initial_frame_transfer(windows, image_budget=2)
        return iter(
            image(item, index)
            for index, item in enumerate(plan.frames)
            if Fraction(item.timestamp) in schedule.targets
        )

    monkeypatch.setattr(
        "aeyes.analysis.selective_transfer.iter_scheduled_frames",
        fake_sampler,
    )

    class Analyzer:
        def __init__(self):
            self.contexts = []

        def analyze(self, window, context):
            self.contexts.append((window.index, context))
            return {"decision": "complete", "findings": []}

    class Provider:
        def extract(self, window, request):
            raise AssertionError("No follow-up extraction is expected.")

    analyzer = Analyzer()
    image_windows = iter_selective_analysis_windows(
        tmp_path / "movie.mkv",
        windows,
        decoder="software",
        image_budget=2,
        max_images_per_batch=3,
    )
    result = analyze_windows_iteratively(image_windows, analyzer, Provider())

    assert len(result.windows) == 3
    assert [(index, context.has_successor) for index, context in analyzer.contexts] == [
        (0, True),
        (1, True),
        (2, False),
    ]
    assert analyzer.contexts[1][1].primary_region_end == Decimal(4)
