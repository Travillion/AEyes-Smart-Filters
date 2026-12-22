from __future__ import annotations

import argparse
import json
from pathlib import Path

from aeyes.analysis.directed_scene import prepare_directed_scene_archive


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Decode an explicit directed-scene timestamp schedule once into a reusable JPEG archive."
    )
    parser.add_argument("--media", required=True, type=Path, help="Local movie file.")
    parser.add_argument("--scene-spec", required=True, type=Path, help="JSON scene specification.")
    parser.add_argument(
        "--experiment", required=True, type=Path, help="New experiment root directory."
    )
    parser.add_argument(
        "--fps", type=int, default=4, help="Explicit frame sampling rate (default: 4)."
    )
    parser.add_argument(
        "--decoder",
        choices=("d3d11va", "software"),
        default="d3d11va",
        help="Decoder used for the one-time archive extraction.",
    )
    parser.add_argument("--image-max-side", type=int, default=1280)
    parser.add_argument("--jpeg-quality", type=int, default=90)
    parser.add_argument(
        "--qualify-database", action="store_true",
        help="Pin the full source fingerprint for an opt-in software database run.",
    )
    parser.add_argument("--video-stream-index", type=int, help="Absolute input stream index for database qualification.")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    manifest = prepare_directed_scene_archive(
        args.media,
        args.scene_spec,
        args.experiment,
        fps=args.fps,
        decoder=args.decoder,
        image_max_side=args.image_max_side,
        jpeg_quality=args.jpeg_quality,
        qualify_database=args.qualify_database,
        video_stream_index=args.video_stream_index,
    )
    payload = json.loads(manifest.read_text(encoding="utf-8"))
    print(f"Canonical archive: {manifest}")
    print(f"Frames: {len(payload['frames'])}")
    print(f"Sampling: {payload['sampling']['sampling_rate']}")
    print(f"Decoder: {payload['sampling']['decoder']}")
    print(f"Image size: max side {payload['sampling']['image_max_side']}px")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
