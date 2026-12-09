"""Validate production software sampling and FFmpeg normalization on real media.

Example:
    python tools/validate_software_sampler.py --media "movie.mkv" --timestamps 120,121.5,123
"""

from __future__ import annotations

import argparse
import json
from decimal import Decimal
from fractions import Fraction
from itertools import pairwise
from pathlib import Path

import av
from PIL import Image

from aeyes.video.probe import probe_media
from aeyes.video.sampler import iter_frames_at_timestamps
from aeyes.video.timestamps import parse_timestamp


def parse_timestamps(value: str) -> tuple[Decimal, ...]:
    try:
        timestamps = tuple(parse_timestamp(item.strip()) for item in value.split(","))
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc
    if not timestamps:
        raise argparse.ArgumentTypeError("At least one timestamp is required.")
    if any(right <= left for left, right in pairwise(timestamps)):
        raise argparse.ArgumentTypeError("Timestamps must be strictly increasing.")
    return timestamps


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--media", type=Path, required=True)
    parser.add_argument("--timestamps", type=parse_timestamps, required=True)
    parser.add_argument("--output-dir", type=Path)
    args = parser.parse_args()

    media = args.media.expanduser().resolve()
    if not media.is_file():
        parser.error(f"Media file does not exist: {media}")

    info = probe_media(media)
    video = info.primary_video
    if video is None:
        parser.error("The media file contains no video stream.")

    output_dir = (
        args.output_dir.expanduser().resolve()
        if args.output_dir
        else Path("artifacts/software-sampler") / media.stem
    )
    output_dir.mkdir(parents=True, exist_ok=True)

    with av.open(str(media), mode="r") as container:
        stream = container.streams.video[0]
        if container.start_time is not None:
            timeline_origin = Decimal(container.start_time) / Decimal(av.time_base)
        elif stream.start_time is not None and stream.time_base:
            timeline_origin = (
                Decimal(stream.start_time)
                * Decimal(stream.time_base.numerator)
                / Decimal(stream.time_base.denominator)
            )
        else:
            timeline_origin = Decimal(0)

    frames = list(
        iter_frames_at_timestamps(
            media,
            args.timestamps,
            decoder="software",
        )
    )
    if len(frames) != len(args.timestamps):
        raise RuntimeError(
            f"Sampler returned {len(frames)} frames for {len(args.timestamps)} requests."
        )

    records = []
    for index, (requested, frame) in enumerate(zip(args.timestamps, frames)):
        if frame.requested_timestamp != requested:
            raise RuntimeError(
                f"Frame {index}: requested timestamp mapping changed "
                f"({requested} -> {frame.requested_timestamp})."
            )
        if frame.timestamp < requested:
            raise RuntimeError(
                f"Frame {index}: actual timestamp {frame.timestamp} precedes request {requested}."
            )
        if frame.image.ndim != 3 or frame.image.shape[2] != 3:
            raise RuntimeError(f"Frame {index}: output is not a three-channel RGB image.")
        if frame.image.dtype.name != "uint8":
            raise RuntimeError(f"Frame {index}: output dtype is {frame.image.dtype}, not uint8.")

        image_name = f"sample-{index:03d}-{requested}.png"
        Image.fromarray(frame.image, mode="RGB").save(output_dir / image_name)
        pts_time = Fraction(frame.pts) * frame.time_base
        movie_relative_pts_time = (
            Decimal(pts_time.numerator) / Decimal(pts_time.denominator) - timeline_origin
        )
        if movie_relative_pts_time != frame.timestamp:
            raise RuntimeError(
                f"Frame {index}: source PTS/time base resolves to "
                f"{movie_relative_pts_time}s, but sampler reports {frame.timestamp}s."
            )
        records.append(
            {
                "index": frame.index,
                "requested_seconds": str(frame.requested_timestamp),
                "actual_seconds": str(frame.timestamp),
                "timestamp_error_seconds": str(frame.timestamp_error),
                "source_pts": frame.pts,
                "source_time_base": str(frame.time_base),
                "source_pts_time_seconds": str(pts_time),
                "movie_relative_pts_time_seconds": str(movie_relative_pts_time),
                "width": frame.width,
                "height": frame.height,
                "image_format": "RGB",
                "image_dtype": str(frame.image.dtype),
                "image": image_name,
            }
        )

    actual_times = [frame.timestamp for frame in frames]
    if actual_times != sorted(actual_times):
        raise RuntimeError("Actual sample timestamps are not monotonic.")

    report = {
        "status": "PASS",
        "media": str(media),
        "video_codec": video.codec,
        "source_pixel_format": video.pixel_format,
        "source_color_transfer": video.color_transfer,
        "detected_mode": "hdr" if video.is_hdr else "sdr",
        "decoder": "software",
        "normalization": "shared standalone FFmpeg normalization",
        "selection_strategy": "sequential decode from the first requested timestamp",
        "requested_timestamps": [str(value) for value in args.timestamps],
        "frame_count": len(records),
        "frames": records,
    }
    report_path = output_dir / "report.json"
    report_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(
        json.dumps(
            {
                "status": "PASS",
                "media": str(media),
                "detected_mode": report["detected_mode"],
                "frame_count": len(records),
                "output_directory": str(output_dir),
                "report": str(report_path),
                "images": [str(output_dir / item["image"]) for item in records],
                "frames": records,
            },
            indent=2,
        )
    )
    print("\nSOFTWARE SAMPLER RESULT: PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
