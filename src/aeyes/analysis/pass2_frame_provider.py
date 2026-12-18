from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass, replace
from decimal import Decimal
from pathlib import Path
from typing import TYPE_CHECKING

from aeyes.video.probe import probe_media
from aeyes.video.sampler import SampledFrame, iter_frames_at_timestamps

if TYPE_CHECKING:
    from aeyes.analysis.pass2_models import BoundaryTask, MovieSourceIdentity


class BoundaryFrameError(RuntimeError):
    """Raised when a boundary task cannot be supplied with valid source frames."""


@dataclass(frozen=True)
class BoundaryFrameDiagnostics:
    requested_count: int
    selected_count: int
    cache_hits: int
    cache_misses: int


@dataclass(frozen=True)
class BoundaryFrameBatch:
    task_id: str
    frames: tuple[SampledFrame, ...]
    diagnostics: BoundaryFrameDiagnostics


class BoundaryFrameProvider:
    """Apply Pass 2 KEEP bounds around the shared video sampler.

    Decoding, seeking, PTS handling, and image normalization remain owned by
    aeyes.video.sampler. This adapter validates task envelopes and caches the
    normalized SampledFrame results by source-frame identity.
    """

    def __init__(
        self,
        movie: MovieSourceIdentity,
        *,
        decoder: str = "d3d11va",
        max_cache_bytes: int = 512 * 1024 * 1024,
    ) -> None:
        if decoder not in {"d3d11va", "software"}:
            raise ValueError("Decoder must be 'd3d11va' or 'software'.")
        if max_cache_bytes < 1:
            raise ValueError("Frame cache size must be positive.")

        self.movie = movie
        self.decoder = decoder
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

        media_info = probe_media(self.media_path)
        video = media_info.primary_video
        if video is None:
            raise BoundaryFrameError("The source movie contains no video stream.")
        self._stream_index = video.index
        self.max_cache_bytes = max_cache_bytes
        self._cache: OrderedDict[tuple[str, int, int, int, int], SampledFrame] = OrderedDict()
        self._target_cache: OrderedDict[Decimal, tuple[str, int, int, int, int]] = OrderedDict()
        self._cache_bytes = 0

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

    def _cache_key(self, frame: SampledFrame) -> tuple[str, int, int, int, int]:
        return (
            self.movie.fingerprint,
            self._stream_index,
            frame.pts,
            frame.time_base.numerator,
            frame.time_base.denominator,
        )

    def _remember(
        self,
        key: tuple[str, int, int, int, int],
        frame: SampledFrame,
    ) -> None:
        size_bytes = int(frame.image.nbytes)
        if size_bytes > self.max_cache_bytes:
            return
        previous = self._cache.pop(key, None)
        if previous is not None:
            self._cache_bytes -= int(previous.image.nbytes)
        self._cache[key] = frame
        self._cache_bytes += size_bytes
        while self._cache_bytes > self.max_cache_bytes:
            evicted_key, evicted = self._cache.popitem(last=False)
            self._cache_bytes -= int(evicted.image.nbytes)
            for target, mapped_key in tuple(self._target_cache.items()):
                if mapped_key == evicted_key:
                    self._target_cache.pop(target, None)

    def _remember_target(
        self,
        target: Decimal,
        cache_key: tuple[str, int, int, int, int],
    ) -> None:
        if cache_key not in self._cache:
            return
        self._target_cache[target] = cache_key
        self._target_cache.move_to_end(target)
        while len(self._target_cache) > 4096:
            self._target_cache.popitem(last=False)

    def _timestamp_allowed(self, task: BoundaryTask, timestamp: Decimal) -> bool:
        if task.envelope.contains(timestamp):
            return True
        if (
            task.side.value == "end"
            and task.envelope.upper_keep_frame_key is not None
            and timestamp == task.envelope.end
        ):
            return True

        return timestamp in {
            value
            for value in (
                task.keep_reference_timestamp,
                task.cut_reference_timestamp,
            )
            if value is not None
        }

    def extract(
        self,
        task: BoundaryTask,
        requested_timestamps: tuple[Decimal, ...] | list[Decimal],
    ) -> BoundaryFrameBatch:
        """Return frames at/after targets, never crossing the task's KEEP bounds."""
        requested = tuple(requested_timestamps)
        if not requested:
            return BoundaryFrameBatch(
                task_id=task.task_id,
                frames=(),
                diagnostics=BoundaryFrameDiagnostics(0, 0, 0, 0),
            )
        if any(
            not isinstance(timestamp, Decimal)
            or not timestamp.is_finite()
            or timestamp < 0
            or not self._timestamp_allowed(task, timestamp)
            for timestamp in requested
        ):
            raise BoundaryFrameError(
                "Every requested timestamp must be a finite, non-negative value "
                "inside the boundary task's permitted envelope."
            )
        if len(set(requested)) != len(requested):
            raise BoundaryFrameError("Requested timestamps must be unique.")

        selected: dict[Decimal, SampledFrame] = {}
        missing: list[Decimal] = []
        cache_hits = 0
        for target in sorted(requested):
            cache_key = self._target_cache.get(target)
            cached = self._cache.get(cache_key) if cache_key is not None else None
            if cached is None:
                if cache_key is not None:
                    self._target_cache.pop(target, None)
                missing.append(target)
                continue
            self._cache.move_to_end(cache_key)
            self._target_cache.move_to_end(target)
            if not self._timestamp_allowed(task, cached.timestamp):
                raise BoundaryFrameError(
                    f"Cached frame at {cached.timestamp} crosses the permitted boundary."
                )
            selected[target] = cached
            cache_hits += 1

        cache_misses = len(missing)
        if missing:
            decoded = tuple(
                iter_frames_at_timestamps(
                    self.media_path,
                    tuple(missing),
                    decoder=self.decoder,
                )
            )
            if len(decoded) != len(missing):
                raise BoundaryFrameError(
                    f"The shared sampler returned {len(decoded)} frames for "
                    f"{len(missing)} requested timestamps."
                )

            for target, frame in zip(missing, decoded, strict=True):
                if frame.timestamp < target:
                    raise BoundaryFrameError(
                        f"Sampler returned frame at {frame.timestamp} before target {target}."
                    )
                if not self._timestamp_allowed(task, frame.timestamp):
                    raise BoundaryFrameError(
                        f"Target {target} resolves to frame at {frame.timestamp}, "
                        "outside the permitted boundary envelope."
                    )
                key = self._cache_key(frame)
                cached = self._cache.get(key)
                if cached is None:
                    self._remember(key, frame)
                    cached = frame
                else:
                    self._cache.move_to_end(key)
                    cache_hits += 1
                    cache_misses -= 1
                selected[target] = cached
                self._remember_target(target, key)

        output = tuple(
            replace(
                selected[target],
                index=index,
                requested_timestamp=target,
            )
            for index, target in enumerate(requested)
        )
        for frame in output:
            if not self._timestamp_allowed(task, frame.timestamp):
                raise BoundaryFrameError(
                    f"Decoded frame at {frame.timestamp} crosses the permitted boundary."
                )

        return BoundaryFrameBatch(
            task_id=task.task_id,
            frames=output,
            diagnostics=BoundaryFrameDiagnostics(
                requested_count=len(requested),
                selected_count=len(output),
                cache_hits=cache_hits,
                cache_misses=cache_misses,
            ),
        )
