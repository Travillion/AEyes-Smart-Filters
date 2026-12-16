import shutil
import subprocess
from decimal import Decimal

import pytest

from aeyes.analysis.pass2_frame_provider import BoundaryFrameError, BoundaryFrameProvider
from aeyes.analysis.pass2_models import (
    BoundarySide,
    BoundaryTask,
    MovieSourceIdentity,
    SearchEnvelope,
)


@pytest.fixture
def sample_video(tmp_path):
    ffmpeg = shutil.which("ffmpeg")
    ffprobe = shutil.which("ffprobe")
    if not ffmpeg or not ffprobe:
        pytest.skip("FFmpeg and FFprobe are required.")

    output = tmp_path / "boundary-provider.mp4"
    subprocess.run(
        [
            ffmpeg,
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=640x360:rate=24:duration=4",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-g",
            "24",
            "-y",
            str(output),
        ],
        check=True,
        capture_output=True,
    )
    return output


def make_task(
    *,
    start: str = "0",
    end: str = "4",
    include_start: bool = True,
    include_end: bool = False,
) -> BoundaryTask:
    return BoundaryTask(
        task_id="block-0001:start",
        block_id="block-0001",
        side=BoundarySide.START,
        anchor_timestamp=Decimal("2"),
        envelope=SearchEnvelope(
            start=Decimal(start),
            end=Decimal(end),
            include_start=include_start,
            include_end=include_end,
        ),
        barrier_frame_key=None,
    )


def make_provider(path, *, max_cache_bytes=512 * 1024 * 1024):
    stat = path.stat()
    identity = MovieSourceIdentity(
        source_path=str(path.resolve()),
        file_size_bytes=stat.st_size,
        modified_time_ns=stat.st_mtime_ns,
        fingerprint="test-source-fingerprint",
        duration_seconds=Decimal("4"),
    )
    return BoundaryFrameProvider(
        identity, decoder="software", max_cache_bytes=max_cache_bytes
    )


def test_provider_seeks_decodes_in_order_and_preserves_requested_order(sample_video):
    provider = make_provider(sample_video)
    requested = (Decimal("1.8"), Decimal("1.2"))

    result = provider.extract(make_task(), requested)

    assert result.task_id == "block-0001:start"
    assert [frame.requested_timestamp for frame in result.frames] == list(requested)
    assert result.frames[0].timestamp > result.frames[1].timestamp
    assert all(make_task().envelope.contains(frame.timestamp) for frame in result.frames)
    assert all(frame.pts is not None and frame.time_base > 0 for frame in result.frames)
    assert all(frame.image.shape == (360, 640, 3) for frame in result.frames)
    assert result.diagnostics.requested_count == 2
    assert result.diagnostics.selected_count == 2
    assert result.diagnostics.cache_misses == 2
    assert provider.cache_size == 2
    assert provider.cache_bytes > 0


def test_provider_reuses_exact_target_cache_without_decoding_again(sample_video):
    provider = make_provider(sample_video)
    task = make_task()
    requested = (Decimal("1.25"), Decimal("1.75"))

    first = provider.extract(task, requested)
    second = provider.extract(task, requested)

    assert [frame.pts for frame in second.frames] == [frame.pts for frame in first.frames]
    assert second.diagnostics.cache_hits == 2
    assert second.diagnostics.cache_misses == 0


def test_provider_never_returns_a_frame_at_an_exclusive_keep_barrier(sample_video):
    provider = make_provider(sample_video)
    task = make_task(start="0", end="2", include_end=False)

    with pytest.raises(BoundaryFrameError, match="outside the permitted boundary envelope"):
        provider.extract(task, (Decimal("1.99"),))


def test_provider_rejects_requested_timestamps_outside_the_task_envelope(sample_video):
    provider = make_provider(sample_video)
    task = make_task(start="1", end="2", include_start=False, include_end=False)

    with pytest.raises(BoundaryFrameError, match="inside the boundary task"):
        provider.extract(task, (Decimal("1"),))


def test_cached_frame_is_rechecked_against_each_task_envelope(sample_video):
    provider = make_provider(sample_video)
    requested = (Decimal("1.99"),)
    provider.extract(make_task(start="0", end="3"), requested)

    narrower_task = make_task(start="0", end="2", include_end=False)
    with pytest.raises(BoundaryFrameError, match="Cached frame"):
        provider.extract(narrower_task, requested)


def test_provider_respects_cache_memory_limit(sample_video):
    provider = make_provider(sample_video, max_cache_bytes=1024)
    task = make_task()
    requested = (Decimal("1.5"),)

    first = provider.extract(task, requested)
    second = provider.extract(task, requested)

    assert first.frames[0].image.nbytes > 1024
    assert provider.cache_size == 0
    assert second.diagnostics.cache_hits == 0
    assert second.diagnostics.cache_misses == 1


def test_provider_clear_cache_releases_cached_images(sample_video):
    provider = make_provider(sample_video)
    provider.extract(make_task(), (Decimal("1.5"),))

    assert provider.cache_size == 1
    assert provider.cache_bytes > 0

    provider.clear_cache()

    assert provider.cache_size == 0
    assert provider.cache_bytes == 0


def test_provider_rejects_source_changed_after_handoff(sample_video):
    stat = sample_video.stat()
    identity = MovieSourceIdentity(
        source_path=str(sample_video.resolve()),
        file_size_bytes=stat.st_size + 1,
        modified_time_ns=stat.st_mtime_ns,
        fingerprint="test-source-fingerprint",
        duration_seconds=Decimal("4"),
    )

    with pytest.raises(BoundaryFrameError, match="changed after Pass 2 handoff"):
        BoundaryFrameProvider(identity)
