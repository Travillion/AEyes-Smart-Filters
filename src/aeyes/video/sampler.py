from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from decimal import Decimal
from fractions import Fraction
from pathlib import Path

import av
import numpy as np
from numpy.typing import NDArray

from aeyes.video.timestamps import TimeRange

SUPPORTED_SAMPLE_RATES = (2, 4, 6, 12)


class MediaSamplingError(RuntimeError):
    """Raised when video frames cannot be sampled."""


@dataclass(frozen=True)
class SampledFrame:
    """A decoded video frame with its requested and actual timestamps."""

    index: int
    requested_timestamp: Decimal
    timestamp: Decimal
    pts: int
    time_base: Fraction
    width: int
    height: int
    image: NDArray[np.uint8]

    @property
    def timestamp_error(self) -> Decimal:
        """Difference between actual and requested sampling time."""
        return self.timestamp - self.requested_timestamp


def _fraction_to_decimal(value: Fraction) -> Decimal:
    return Decimal(value.numerator) / Decimal(value.denominator)


def _frame_timestamp(
    frame: av.VideoFrame,
    stream: av.video.stream.VideoStream,
    timeline_origin: Decimal,
) -> tuple[Decimal, Fraction] | None:
    """Return a frame's movie-relative PTS and its time base."""
    if frame.pts is None:
        return None

    frame_time_base = frame.time_base or stream.time_base
    if not frame_time_base:
        return None

    time_base = Fraction(frame_time_base)
    absolute_time = Decimal(frame.pts) * _fraction_to_decimal(time_base)

    return absolute_time - timeline_origin, time_base


def _timeline_origin(
    container: av.container.InputContainer,
    stream: av.video.stream.VideoStream,
) -> Decimal:
    """Find the timestamp corresponding to the movie's timeline zero."""
    if container.start_time is not None:
        return Decimal(container.start_time) / Decimal(av.time_base)

    if stream.start_time is not None and stream.time_base:
        return Decimal(stream.start_time) * _fraction_to_decimal(Fraction(stream.time_base))

    return Decimal(0)


def iter_sampled_frames(
    media_path: str | Path,
    time_range: TimeRange,
    sample_rate: int = 2,
) -> Iterator[SampledFrame]:
    """
    Decode frames at regular requested intervals within a movie range.

    For each requested time, select the first decoded frame whose actual
    presentation timestamp is at or after that time.

    Frames are yielded one at a time, so callers do not need to retain an
    entire movie's sampled images in memory.
    """
    if isinstance(sample_rate, bool) or sample_rate not in SUPPORTED_SAMPLE_RATES:
        raise ValueError(
            f"Unsupported sample rate: {sample_rate}. Choose one of {SUPPORTED_SAMPLE_RATES}."
        )

    source = Path(media_path).expanduser().resolve()
    if not source.is_file():
        raise FileNotFoundError(f"Media file not found: {source}")

    interval = Decimal(1) / Decimal(sample_rate)

    with av.open(str(source), mode="r") as container:
        if not container.streams.video:
            raise MediaSamplingError("The media file contains no video stream.")

        stream = container.streams.video[0]

        if not stream.time_base:
            raise MediaSamplingError("The video stream has no usable time base.")

        origin = _timeline_origin(container, stream)
        stream_time_base = _fraction_to_decimal(Fraction(stream.time_base))

        # Seek to the keyframe preceding the requested start.
        # Decoding then proceeds forward to the first requested sample.
        if time_range.start > 0:
            absolute_start = time_range.start + origin
            seek_offset = int(absolute_start / stream_time_base)

            if stream.start_time is not None:
                seek_offset = max(seek_offset, stream.start_time)

            container.seek(
                seek_offset,
                stream=stream,
                backward=True,
                any_frame=False,
            )

        decoded_frames = iter(container.decode(stream))
        requested_time = time_range.start
        sample_index = 0

        while requested_time < time_range.end:
            selected_frame = None
            selected_timestamp = None
            selected_time_base = None

            # Find the first frame at or after the requested sample time.
            for frame in decoded_frames:
                timing = _frame_timestamp(frame, stream, origin)

                if timing is None:
                    continue

                actual_timestamp, frame_time_base = timing

                if actual_timestamp < time_range.start:
                    continue

                if actual_timestamp < requested_time:
                    continue

                if actual_timestamp >= time_range.end:
                    return

                selected_frame = frame
                selected_timestamp = actual_timestamp
                selected_time_base = frame_time_base
                break

            if selected_frame is None:
                return

            image = selected_frame.to_ndarray(format="rgb24")

            yield SampledFrame(
                index=sample_index,
                requested_timestamp=requested_time,
                timestamp=selected_timestamp,
                pts=selected_frame.pts,
                time_base=selected_time_base,
                width=selected_frame.width,
                height=selected_frame.height,
                image=image,
            )

            sample_index += 1
            requested_time += interval
