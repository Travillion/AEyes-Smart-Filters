from __future__ import annotations

import time
from collections import OrderedDict
from dataclasses import dataclass
from decimal import Decimal
from fractions import Fraction
from pathlib import Path
from typing import TYPE_CHECKING

import av
from numpy.typing import NDArray

from aeyes.video.ffmpeg_normalization import normalize_selected_frames
from aeyes.video.probe import probe_media
from aeyes.video.sampler import SampledFrame, frame_timestamp, timeline_origin

if TYPE_CHECKING:
    from aeyes.analysis.pass2_models import BoundaryTask, MovieSourceIdentity


class BoundaryFrameError(RuntimeError):
    """Raised when a boundary task cannot be supplied with valid source frames."""


@dataclass(frozen=True)
class BoundaryFrameDiagnostics:
    requested_count: int
    selected_count: int
    decoded_frame_count: int
    cache_hits: int
    cache_misses: int
    seek_seconds: float
    decode_seconds: float
    normalization_seconds: float


@dataclass(frozen=True)
class BoundaryFrameBatch:
    task_id: str
    frames: tuple[SampledFrame, ...]
    diagnostics: BoundaryFrameDiagnostics


@dataclass(frozen=True)
class _CachedFrame:
    timestamp: Decimal
    pts: int
    time_base: Fraction
    width: int
    height: int
    image: NDArray[np.uint8]

    @property
    def size_bytes(self) -> int:
        return int(self.image.nbytes)


class BoundaryFrameProvider:
    """Seek locally and cache normalized source frames by stable PTS identity.

    Requests may be supplied in either temporal direction. Decoding is performed
    once in ascending timestamp order, beginning at the preceding keyframe for
    the earliest requested target. Returned frames retain the caller's order.
    """

    def __init__(
        self,
        movie: MovieSourceIdentity,
        *,
        max_cache_bytes: int = 512 * 1024 * 1024,
    ) -> None:
        if max_cache_bytes < 1:
            raise ValueError("Frame cache size must be positive.")
        self.movie = movie
        self.media_path = Path(movie.source_path).expanduser().resolve()
        if not self.media_path.is_file():
            raise FileNotFoundError(f"Media file not found: {self.media_path}")
        source_stat = self.media_path.stat()
        if (
            source_stat.st_size != movie.file_size_bytes
            or source_stat.st_mtime_ns != movie.modified_time_ns
        ):
            raise BoundaryFrameError(
                "Source movie size or modification time changed after Pass 2 handoff."
            )
        self.max_cache_bytes = max_cache_bytes
        self._cache: OrderedDict[tuple[str, int, int, int, int], _CachedFrame] = OrderedDict()
        self._target_cache: OrderedDict[
            tuple[str, Decimal], tuple[str, int, int, int, int]
        ] = OrderedDict()
        self._cache_bytes = 0
        self._is_hdr = self._read_hdr_flag()

    def _read_hdr_flag(self) -> bool:
        info = probe_media(self.media_path)
        video = info.primary_video
        if video is None:
            raise BoundaryFrameError("The source movie contains no video stream.")
        return video.is_hdr

    @property
    def cache_bytes(self) -> int:
        return self._cache_bytes

    @property
    def cache_size(self) -> int:
        return len(self._cache)

    def clear_cache(self) -> None:
        self._cache.clear()
        self._target_cache.clear()
        self._cache_bytes = 0

    def _cache_key(
        self,
        stream_index: int,
        pts: int,
        time_base: Fraction,
    ) -> tuple[str, int, int, int, int]:
        return (
            self.movie.fingerprint,
            stream_index,
            pts,
            time_base.numerator,
            time_base.denominator,
        )

    def _remember(self, key: tuple[str, int, int, int, int], frame: _CachedFrame) -> None:
        if frame.size_bytes > self.max_cache_bytes:
            return
        previous = self._cache.pop(key, None)
        if previous is not None:
            self._cache_bytes -= previous.size_bytes
        self._cache[key] = frame
        self._cache_bytes += frame.size_bytes
        while self._cache_bytes > self.max_cache_bytes:
            evicted_key, evicted = self._cache.popitem(last=False)
            self._cache_bytes -= evicted.size_bytes
            for target_key, mapped_key in tuple(self._target_cache.items()):
                if mapped_key == evicted_key:
                    self._target_cache.pop(target_key, None)

    def _remember_target(
        self,
        task_id: str,
        target: Decimal,
        cache_key: tuple[str, int, int, int, int],
    ) -> None:
        if cache_key not in self._cache:
            return
        target_key = (task_id, target)
        self._target_cache[target_key] = cache_key
        self._target_cache.move_to_end(target_key)
        while len(self._target_cache) > 4096:
            self._target_cache.popitem(last=False)

    def extract(
        self,
        task: BoundaryTask,
        requested_timestamps: tuple[Decimal, ...] | list[Decimal],
    ) -> BoundaryFrameBatch:
        """Extract frames at/after each target without returning KEEP-barrier frames."""
        requested = tuple(requested_timestamps)
        if not requested:
            return BoundaryFrameBatch(
                task_id=task.task_id,
                frames=(),
                diagnostics=BoundaryFrameDiagnostics(0, 0, 0, 0, 0, 0.0, 0.0, 0.0),
            )
        if any(
            not isinstance(timestamp, Decimal)
            or not timestamp.is_finite()
            or timestamp < 0
            or not task.envelope.contains(timestamp)
            for timestamp in requested
        ):
            raise BoundaryFrameError(
                "Every requested timestamp must be a finite, non-negative value "
                "inside the boundary task's permitted envelope."
            )
        if len(set(requested)) != len(requested):
            raise BoundaryFrameError("Requested timestamps must be unique.")

        ordered_targets = tuple(sorted(requested))
        selected: dict[Decimal, _CachedFrame] = {}
        missing: list[Decimal] = []
        cache_hits = 0
        for target in ordered_targets:
            # A cached frame can be reused only when it is known to be the exact
            # first frame selected for this same target. PTS identity still keys
            # the underlying cache, allowing independent requests to converge.
            cached_match = self._cached_target_match(target, task)
            if cached_match is None:
                missing.append(target)
            else:
                selected[target] = cached_match
                cache_hits += 1

        decoded_frame_count = 0
        seek_seconds = 0.0
        decode_seconds = 0.0
        normalization_seconds = 0.0
        cache_misses = len(missing)

        if missing:
            source_frames: list[tuple[Decimal, Decimal, av.VideoFrame, Fraction]] = []
            with av.open(str(self.media_path), mode="r") as container:
                if not container.streams.video:
                    raise BoundaryFrameError("The source movie contains no video stream.")
                stream = container.streams.video[0]
                if not stream.time_base:
                    raise BoundaryFrameError("The source video stream has no usable time base.")
                origin = timeline_origin(container, stream)
                stream_time_base = Fraction(stream.time_base)

                first_target = missing[0]
                if first_target > 0:
                    seek_started = time.perf_counter()
                    seek_offset = int(
                        (Fraction(first_target) + Fraction(origin)) / stream_time_base
                    )
                    if stream.start_time is not None:
                        seek_offset = max(seek_offset, stream.start_time)
                    container.seek(
                        seek_offset,
                        stream=stream,
                        backward=True,
                        any_frame=False,
                    )
                    seek_seconds = time.perf_counter() - seek_started

                decoded = iter(container.decode(stream))
                decode_started = time.perf_counter()
                for target in missing:
                    selected_frame = None
                    selected_timestamp = None
                    selected_time_base = None
                    for source_frame in decoded:
                        decoded_frame_count += 1
                        timing = frame_timestamp(source_frame, stream, origin)
                        if timing is None:
                            continue
                        actual_timestamp, actual_time_base = timing
                        if actual_timestamp < target:
                            continue
                        if not task.envelope.contains(actual_timestamp):
                            raise BoundaryFrameError(
                                f"Target {target} resolves to frame at {actual_timestamp}, "
                                "outside the permitted boundary envelope."
                            )
                        selected_frame = source_frame
                        selected_timestamp = actual_timestamp
                        selected_time_base = actual_time_base
                        break
                    if selected_frame is None:
                        raise BoundaryFrameError(
                            f"Video ended before a permitted frame could be selected "
                            f"at or after {target} seconds."
                        )
                    assert selected_timestamp is not None
                    assert selected_time_base is not None
                    source_frames.append(
                        (target, selected_timestamp, selected_frame, selected_time_base)
                    )
                decode_seconds = time.perf_counter() - decode_started

            to_normalize: list[tuple[Decimal, Decimal, av.VideoFrame, Fraction]] = []
            for target, timestamp, source_frame, time_base in source_frames:
                if source_frame.pts is None:
                    raise BoundaryFrameError(
                        "A selected source frame has no presentation timestamp."
                    )
                key = self._cache_key(stream.index, source_frame.pts, time_base)
                cached = self._cache.get(key)
                if cached is not None:
                    self._cache.move_to_end(key)
                    selected[target] = cached
                    self._remember_target(task.task_id, target, key)
                    cache_hits += 1
                    cache_misses -= 1
                else:
                    to_normalize.append((target, timestamp, source_frame, time_base))

            if to_normalize:
                normalization_started = time.perf_counter()
                groups: dict[
                    tuple[object, ...],
                    list[tuple[Decimal, Decimal, av.VideoFrame, Fraction]],
                ] = {}
                for record in to_normalize:
                    _, _, source_frame, time_base = record
                    signature = (
                        source_frame.width,
                        source_frame.height,
                        source_frame.format.name,
                        time_base,
                        source_frame.color_range,
                        source_frame.colorspace,
                        source_frame.color_primaries,
                        source_frame.color_trc,
                    )
                    groups.setdefault(signature, []).append(record)

                for records in groups.values():
                    normalized = normalize_selected_frames(
                        [record[2] for record in records],
                        is_hdr=self._is_hdr,
                    )
                    for (target, timestamp, source_frame, time_base), rgb_frame in zip(
                        records, normalized, strict=True
                    ):
                        assert source_frame.pts is not None
                        image = rgb_frame.to_ndarray(format="rgb24")
                        cached = _CachedFrame(
                            timestamp=timestamp,
                            pts=source_frame.pts,
                            time_base=time_base,
                            width=source_frame.width,
                            height=source_frame.height,
                            image=image,
                        )
                        key = self._cache_key(stream.index, source_frame.pts, time_base)
                        self._remember(key, cached)
                        selected[target] = cached
                        self._remember_target(task.task_id, target, key)
                normalization_seconds = time.perf_counter() - normalization_started

        output = tuple(
            SampledFrame(
                index=index,
                requested_timestamp=target,
                timestamp=selected[target].timestamp,
                pts=selected[target].pts,
                time_base=selected[target].time_base,
                width=selected[target].width,
                height=selected[target].height,
                image=selected[target].image,
            )
            for index, target in enumerate(requested)
        )
        for frame in output:
            if not task.envelope.contains(frame.timestamp):
                raise BoundaryFrameError(
                    f"Decoded frame at {frame.timestamp} crosses the permitted boundary."
                )

        return BoundaryFrameBatch(
            task_id=task.task_id,
            frames=output,
            diagnostics=BoundaryFrameDiagnostics(
                requested_count=len(requested),
                selected_count=len(output),
                decoded_frame_count=decoded_frame_count,
                cache_hits=cache_hits,
                cache_misses=cache_misses,
                seek_seconds=seek_seconds,
                decode_seconds=decode_seconds,
                normalization_seconds=normalization_seconds,
            ),
        )

    def _cached_target_match(
        self,
        target: Decimal,
        task: BoundaryTask,
    ) -> _CachedFrame | None:
        """Return a cache entry only when the exact target-to-PTS mapping is known."""
        mapping = self._target_cache
        cache_key = mapping.get((task.task_id, target))
        if cache_key is None:
            return None
        cached = self._cache.get(cache_key)
        if cached is None:
            mapping.pop((task.task_id, target), None)
            return None
        self._cache.move_to_end(cache_key)
        mapping.move_to_end((task.task_id, target))
        return cached
