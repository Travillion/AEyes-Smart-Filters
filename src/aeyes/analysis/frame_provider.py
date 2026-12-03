from __future__ import annotations

from decimal import Decimal
from pathlib import Path

from aeyes.analysis.iterative import FrameRequest
from aeyes.analysis.windows import AnalysisWindow
from aeyes.video.sampler import MediaSamplingError, SampledFrame, iter_frames_at_timestamps
from aeyes.video.timestamps import TimeRange


class PyAVAdditionalFrameProvider:
    """Extract model-requested evidence frames with PyAV's software decoder.

    A range request is sampled at evenly spaced timestamps beginning at the
    inclusive range start. The end remains exclusive. A timestamp request
    selects the first decoded frame at or after that timestamp.

    This path deliberately uses the software decoder as the correctness
    reference. Selected frames are normalized to full-range BT.709 RGB by the
    shared sampler before they are returned to the analysis pipeline.
    """

    def __init__(self, media_path: str | Path) -> None:
        self.media_path = Path(media_path).expanduser().resolve()

    def extract(
        self,
        window: AnalysisWindow,
        request: FrameRequest,
    ) -> tuple[SampledFrame, ...]:
        """Return exactly the number of frames requested, or raise clearly."""
        if request.timestamp is not None:
            requested_timestamps = (request.timestamp,)
        else:
            assert request.time_range is not None
            requested_timestamps = _evenly_spaced_timestamps(
                request.time_range, request.frame_count
            )

        frames = tuple(
            iter_frames_at_timestamps(
                self.media_path,
                requested_timestamps,
                decoder="software",
            )
        )
        if len(frames) != request.frame_count:
            raise MediaSamplingError(
                f"Additional-frame extraction returned {len(frames)} frames; "
                f"{request.frame_count} were requested."
            )

        if request.time_range is not None:
            for frame in frames:
                if not (
                    request.time_range.start
                    <= frame.timestamp
                    < request.time_range.end
                ):
                    raise MediaSamplingError(
                        "The decoder could not provide a distinct frame inside "
                        "the requested time range."
                    )
        elif frames[0].timestamp < request.timestamp:
            raise MediaSamplingError(
                "The decoder returned a frame before the requested timestamp."
            )

        if any(
            frame.timestamp < window.start or frame.timestamp >= window.end
            for frame in frames
        ):
            raise MediaSamplingError(
                "An extracted frame falls outside its analysis window."
            )
        return frames


def _evenly_spaced_timestamps(
    time_range: TimeRange,
    frame_count: int,
) -> tuple[Decimal, ...]:
    """Choose frame_count deterministic targets in a half-open time range."""
    if frame_count < 1:
        raise ValueError("Frame count must be positive.")
    interval = time_range.duration / Decimal(frame_count)
    return tuple(
        time_range.start + interval * index
        for index in range(frame_count)
    )
