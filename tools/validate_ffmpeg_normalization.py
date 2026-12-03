#!/usr/bin/env python
r"""Validate PyAV -> source-format NUT -> system FFmpeg normalization.

Run from the repository root with the project virtual environment active:
  python tools/validate_ffmpeg_normalization.py --media "E:\Movies\HDR Movie.mkv" --mode hdr --timestamps 120,121.5,300
  python tools/validate_ffmpeg_normalization.py --media "E:\Movies\SDR Movie.mkv" --mode sdr --timestamps 120,121.5,300

Writes a retained source NUT, normalized PNGs, JSON metadata, and an HTML
review page. The source movie is never modified. This is a targeted diagnostic,
not a movie-wide scan.
"""
from __future__ import annotations

import argparse
from fractions import Fraction
import html
import json
from pathlib import Path
import shutil
import subprocess
import time
from typing import Any

import av
import numpy as np


def parse_timestamps(value: str) -> list[Fraction]:
    try:
        values = [Fraction(part.strip()) for part in value.split(",") if part.strip()]
    except (ValueError, ZeroDivisionError) as exc:
        raise argparse.ArgumentTypeError(f"Invalid timestamps: {exc}") from exc
    if not values or any(value < 0 for value in values):
        raise argparse.ArgumentTypeError("Provide non-negative timestamps.")
    if values != sorted(set(values)):
        raise argparse.ArgumentTypeError("Timestamps must be unique and increasing.")
    return values


def frame_metadata(frame: av.VideoFrame) -> dict[str, Any]:
    return {
        "pts": frame.pts,
        "time_base": str(Fraction(frame.time_base)) if frame.time_base else None,
        "timestamp": (
            str(Fraction(frame.pts) * Fraction(frame.time_base))
            if frame.pts is not None and frame.time_base else None
        ),
        "width": frame.width,
        "height": frame.height,
        "pixel_format": frame.format.name,
        "color_range": str(frame.color_range),
        "colorspace": str(frame.colorspace),
        "color_primaries": str(frame.color_primaries),
        "color_trc": str(frame.color_trc),
    }


def select_frames(media: Path, timestamps: list[Fraction]):
    """Select each requested frame with an independent keyframe seek.

    Each timestamp gets a fresh demux/decode session. This avoids decoding the
    entire interval between widely separated requests. Inter-frame codecs still
    require decoding from the preceding keyframe to the selected frame.
    """
    frames: list[av.VideoFrame] = []
    records: list[dict[str, Any]] = []

    for requested in timestamps:
        seek_started = time.perf_counter()
        with av.open(str(media), mode="r") as container:
            if not container.streams.video:
                raise RuntimeError("Input contains no video stream.")
            stream = container.streams.video[0]
            if not stream.time_base:
                raise RuntimeError("Input video stream has no time base.")
            origin = (
                Fraction(container.start_time, av.time_base)
                if container.start_time is not None
                else Fraction(stream.start_time) * Fraction(stream.time_base)
                if stream.start_time is not None else Fraction(0)
            )
            absolute_target = requested + origin
            seek_pts = int(absolute_target / Fraction(stream.time_base))
            if stream.start_time is not None:
                seek_pts = max(seek_pts, stream.start_time)
            if seek_pts > 0:
                container.seek(seek_pts, stream=stream, backward=True, any_frame=False)
            seek_seconds = time.perf_counter() - seek_started

            decode_started = time.perf_counter()
            decoded_count = 0
            selected = None
            actual = None
            for frame in container.decode(stream):
                decoded_count += 1
                if frame.pts is None:
                    continue
                tb = Fraction(frame.time_base or stream.time_base)
                relative = Fraction(frame.pts) * tb - origin
                if relative >= requested:
                    selected, actual = frame, relative
                    break
            decode_seconds = time.perf_counter() - decode_started

            if selected is None:
                raise RuntimeError(f"No frame found at or after {float(requested):.6f}s.")

            frames.append(selected)
            records.append({
                "requested_seconds": float(requested),
                "actual_seconds": float(actual),
                "source_frame": frame_metadata(selected),
                "seek_seconds": seek_seconds,
                "decode_seconds": decode_seconds,
                "frames_decoded_for_request": decoded_count,
            })
    return frames, records


def _pixel_array(frame: av.VideoFrame) -> np.ndarray:
    """Return source-format pixel samples without comparing encoder line padding."""
    return frame.to_ndarray()


def write_source_nut(frames: list[av.VideoFrame], path: Path) -> None:
    first = frames[0]
    fmt = first.format.name
    supported = {
        item.name for item in (av.codec.Codec("ffv1", "w").video_formats or [])
    }
    if fmt not in supported:
        raise RuntimeError(
            f"PyAV FFV1 does not advertise source pixel format {fmt!r}; "
            "refusing an implicit conversion."
        )
    if any(
        frame.width != first.width or frame.height != first.height
        or frame.format.name != fmt
        for frame in frames
    ):
        raise RuntimeError("Selected frames do not share dimensions and pixel format.")
    with av.open(str(path), mode="w", format="nut") as output:
        stream = output.add_stream("ffv1", rate=Fraction(1, 1))
        stream.width = first.width
        stream.height = first.height
        stream.pix_fmt = fmt
        source_time_base = Fraction(first.time_base)
        # The stream time_base alone is insufficient: FFV1's encoder can
        # retain the nominal 1 fps codec timebase from add_stream(rate=1).
        # Set both explicitly so source PTS values are not quantized to whole
        # seconds before the NUT muxer sees them.
        stream.codec_context.time_base = source_time_base
        stream.time_base = source_time_base

        # NUT does not reliably preserve the source color description in
        # this PyAV/FFV1 combination. Keep the original properties in the
        # selection report and explicitly restore them in FFmpeg's filter
        # inputs; do not rely on the intermediate stream's defaults.
        for frame in frames:
            for packet in stream.encode(frame):
                output.mux(packet)
        for packet in stream.encode(None):
            output.mux(packet)


def read_nut_metadata(path: Path) -> list[dict[str, Any]]:
    result = []
    with av.open(str(path), mode="r", format="nut") as container:
        if not container.streams.video:
            raise RuntimeError("Source NUT contains no video stream.")
        for frame in container.decode(container.streams.video[0]):
            result.append(frame_metadata(frame))
    return result


def filter_chain(mode: str, source_frame: dict[str, Any]) -> str:
    # HDR requires an explicit source description so that setparams can restore
    # the original interpretation metadata lost by the PyAV/FFV1/NUT transport.
    color_range = {"1": "limited", "2": "full"}.get(source_frame["color_range"])
    colorspace = {"1": "709", "9": "2020_ncl"}.get(source_frame["colorspace"])
    primaries = {"1": "709", "9": "2020"}.get(source_frame["color_primaries"])
    transfer = {"1": "709", "14": "2020_10", "15": "2020_12",
                "16": "smpte2084", "18": "arib-std-b67"}.get(source_frame["color_trc"])

    if mode == "hdr":
        if not all((color_range, colorspace, primaries, transfer)):
            raise RuntimeError(
                "Unsupported or unspecified HDR source color description; refusing to "
                "normalize using guessed metadata: "
                f"range={source_frame['color_range']}, "
                f"matrix={source_frame['colorspace']}, "
                f"primaries={source_frame['color_primaries']}, "
                f"transfer={source_frame['color_trc']}."
            )
        # Restore the source frame's color description as frame metadata before
        # normalization. setparams changes interpretation metadata only; it does
        # not transform pixel values. This compensates for the PyAV/FFV1/NUT
        # transport path, which does not preserve these fields reliably.
        # setparams uses libavutil enum names, which differ from zscale's
        # input-option spellings (for example, bt2020 rather than 2020).
        setparams_range = {"limited": "limited", "full": "full"}[color_range]
        setparams_primaries = {"709": "bt709", "2020": "bt2020"}[primaries]
        setparams_transfer = {
            "709": "bt709",
            "2020_10": "bt2020-10",
            "2020_12": "bt2020-12",
            "smpte2084": "smpte2084",
            "arib-std-b67": "arib-std-b67",
        }[transfer]
        setparams_colorspace = {
            "709": "bt709",
            "2020_ncl": "bt2020nc",
        }[colorspace]
        setparams = (
            f"setparams=range={setparams_range}:"
            f"color_primaries={setparams_primaries}:"
            f"color_trc={setparams_transfer}:"
            f"colorspace={setparams_colorspace},"
        )
        # Keep the established HDR normalization chain unchanged. zscale reads
        # the restored input metadata from the frame rather than receiving a
        # second, separately specified input colorspace.
        color = (
            setparams
            + "zscale=transfer=linear:npl=100,"
            "format=gbrpf32le,"
            "tonemap=tonemap=hable:desat=0,"
            "zscale=primaries=bt709:transfer=bt709:matrix=gbr:range=full,"
            "format=rgb24"
        )
    else:
        # Project assumption: SDR sources are lossless Blu-ray remuxes, so
        # BT.709 is the expected matrix. Use FFmpeg's established auto-range
        # behavior: honor explicit frame range metadata when present, otherwise
        # use the pixel-format defaults for untagged YUV. Emit full-range RGB.
        color = (
            "scale=in_color_matrix=bt709:out_color_matrix=bt709:"
            "in_range=auto:out_range=pc,"
            "format=rgb24"
        )
    return (
        color
        + ",sidedata=mode=delete:type=MASTERING_DISPLAY_METADATA"
        + ",sidedata=mode=delete:type=CONTENT_LIGHT_LEVEL"
    )


def run_ffmpeg(
    ffmpeg: str, source_nut: Path, output_dir: Path, mode: str,
    source_frame: dict[str, Any],
) -> str:
    pattern = output_dir / "normalized-%03d.png"
    command = [
        ffmpeg, "-hide_banner", "-loglevel", "warning", "-nostdin", "-y",
        "-i", str(source_nut), "-map", "0:v:0", "-an", "-sn", "-dn",
        "-vf", filter_chain(mode, source_frame), "-fps_mode", "passthrough",
        "-start_number", "0", str(pattern),
    ]
    result = subprocess.run(command, capture_output=True, text=True, errors="replace")
    if result.returncode:
        raise RuntimeError(
            f"FFmpeg normalization failed ({result.returncode}):\n"
            f"{result.stderr[-12000:]}"
        )
    return result.stderr.strip()


def write_report(output_dir: Path, report: dict[str, Any]) -> None:
    (output_dir / "report.json").write_text(
        json.dumps(report, indent=2), encoding="utf-8"
    )
    cards = []
    for item in report["frames"]:
        image = html.escape(item["image"])
        cards.append(
            '<section class="frame">'
            f'<h2>Frame {item["index"]:03d} — requested '
            f'{item["requested_seconds"]:.6f}s / actual {item["actual_seconds"]:.6f}s</h2>'
            f'<img src="{image}" alt="Normalized frame {item["index"]}">'
            f'<pre>{html.escape(json.dumps(item["source_frame"], indent=2))}</pre>'
            '</section>'
        )
    page = """<!doctype html><html><head><meta charset="utf-8">
<title>AEyes FFmpeg normalization review</title>
<style>
body{font:15px system-ui,sans-serif;max-width:1200px;margin:2rem auto;padding:0 1rem;background:#171717;color:#eee}
.frame{margin:2rem 0;padding:1rem;border:1px solid #555;border-radius:8px}
img{display:block;max-width:100%;height:auto;background:#000}
pre{white-space:pre-wrap;overflow-wrap:anywhere;color:#bbb}
</style></head><body>
<h1>AEyes FFmpeg normalization review</h1>
<p>Images below are the normalized RGB outputs. Source frame metadata is shown for each selection.</p>
""" + "\n".join(cards) + "\n</body></html>"
    (output_dir / "index.html").write_text(page, encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--media", type=Path, required=True)
    parser.add_argument("--mode", choices=("sdr", "hdr"), required=True)
    parser.add_argument("--timestamps", type=parse_timestamps, required=True)
    parser.add_argument("--output-dir", type=Path)
    args = parser.parse_args()

    media = args.media.expanduser().resolve()
    if not media.is_file():
        parser.error(f"Media file does not exist: {media}")
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        parser.error("ffmpeg was not found on PATH.")

    output_dir = (
        args.output_dir.expanduser().resolve()
        if args.output_dir
        else Path("artifacts/ffmpeg-normalization")
        / f"{media.stem}-{args.mode}"
    )
    output_dir.mkdir(parents=True, exist_ok=True)
    source_nut = output_dir / "selected-source-frames.nut"

    frames, selections = select_frames(media, args.timestamps)
    write_source_nut(frames, source_nut)
    roundtrip = read_nut_metadata(source_nut)
    if len(roundtrip) != len(frames):
        raise RuntimeError(f"NUT frame count changed: {len(frames)} -> {len(roundtrip)}")

    for index, (source, transported) in enumerate(zip(selections, roundtrip)):
        before = source["source_frame"]
        if before["pixel_format"] != transported["pixel_format"]:
            raise RuntimeError(f"Frame {index}: pixel format changed during NUT transport.")
        if (before["width"], before["height"]) != (
            transported["width"], transported["height"]
        ):
            raise RuntimeError(f"Frame {index}: dimensions changed during NUT transport.")
        # The selected source color description is retained separately and
        # supplied explicitly to the FFmpeg filters below. NUT's metadata
        # fields are not used as an authority for interpreting these pixels.
        source_time = Fraction(before["timestamp"])
        nut_time = Fraction(transported["timestamp"])
        if source_time != nut_time:
            raise RuntimeError(
                f"Frame {index}: timestamp changed during NUT transport "
                f"({source_time} -> {nut_time}); "
                f"source time_base={before['time_base']}, "
                f"NUT time_base={transported['time_base']}."
            )

    # FFV1 is lossless. Verify the actual decoded pixel planes byte-for-byte,
    # independently of the color-description metadata that NUT did not retain.
    with av.open(str(source_nut), mode="r", format="nut") as container:
        transported_frames = list(container.decode(container.streams.video[0]))
    if len(transported_frames) != len(frames):
        raise RuntimeError("Unable to compare source and transported pixel planes.")
    reference_color = {
        key: selections[0]["source_frame"][key]
        for key in ("color_range", "colorspace", "color_primaries", "color_trc")
    }
    for index, (selection, source_frame, transported_frame) in enumerate(
        zip(selections, frames, transported_frames)
    ):
        source_color = {
            key: selection["source_frame"][key]
            for key in ("color_range", "colorspace", "color_primaries", "color_trc")
        }
        if source_color != reference_color:
            raise RuntimeError(
                "Selected frames have different source color descriptions; "
                "one explicit FFmpeg filter chain cannot safely normalize this batch."
            )
        if not np.array_equal(_pixel_array(source_frame), _pixel_array(transported_frame)):
            raise RuntimeError(
                f"Frame {index}: decoded pixel samples changed during FFV1/NUT transport."
            )

    ffmpeg_stderr = run_ffmpeg(
        ffmpeg, source_nut, output_dir, args.mode, selections[0]["source_frame"]
    )
    pngs = sorted(output_dir.glob("normalized-*.png"))
    if len(pngs) != len(frames):
        raise RuntimeError(
            f"Normalization output count mismatch: expected {len(frames)}, got {len(pngs)}."
        )

    output_frames = []
    with av.open(str(source_nut), mode="r", format="nut") as container:
        input_stream = container.streams.video[0]
        input_pts = [
            Fraction(frame.pts) * Fraction(frame.time_base)
            for frame in container.decode(input_stream)
        ]
    report_frames = []
    for index, (selection, png, pts_time) in enumerate(zip(selections, pngs, input_pts)):
        with av.open(str(png), mode="r") as image_container:
            image_frame = next(image_container.decode(video=0))
            output_frames.append({
                "width": image_frame.width,
                "height": image_frame.height,
                "pixel_format": image_frame.format.name,
            })
        report_frames.append({
            "index": index,
            "requested_seconds": selection["requested_seconds"],
            "actual_seconds": selection["actual_seconds"],
            "source_pts_time": str(pts_time),
            "source_frame": selection["source_frame"],
            "image": png.name,
            "normalized_image": output_frames[-1],
        })

    report = {
        "status": "PASS",
        "media": str(media),
        "mode": args.mode,
        "ffmpeg": ffmpeg,
        "ffmpeg_filter_chain": filter_chain(args.mode, selections[0]["source_frame"]),
        "selected_frame_count": len(frames),
        "seek_strategy": "independent keyframe seek per requested timestamp",
        "total_frames_decoded_for_selections": sum(
            item["frames_decoded_for_request"] for item in selections
        ),
        "selection_timings": [
            {
                "requested_seconds": item["requested_seconds"],
                "seek_seconds": item["seek_seconds"],
                "decode_seconds": item["decode_seconds"],
                "frames_decoded": item["frames_decoded_for_request"],
            }
            for item in selections
        ],
        "nut_frame_count": len(roundtrip),
        "normalized_png_count": len(pngs),
        "source_nut": source_nut.name,
        "ffmpeg_stderr": ffmpeg_stderr,
        "nut_color_metadata_note": (
            "NUT color metadata was not preserved by this PyAV/FFV1 path. "
            "Original decoded-frame color properties were retained in the report. "
            "HDR normalization restores the explicit source description with setparams; "
            "SDR normalization uses the project's BT.709 Blu-ray assumption and "
            "FFmpeg in_range=auto behavior."
        ),
        "pixel_plane_roundtrip": "byte-for-byte verified",
        "frames": report_frames,
    }
    write_report(output_dir, report)
    print(json.dumps({
        "status": "PASS",
        "output_directory": str(output_dir),
        "review_page": str(output_dir / "index.html"),
        "report": str(output_dir / "report.json"),
        "source_nut": str(source_nut),
        "normalized_images": [str(path) for path in pngs],
        "frame_count": len(frames),
        "mode": args.mode,
        "filter_chain": filter_chain(args.mode, selections[0]["source_frame"]),
    }, indent=2))
    print("\nDIAGNOSTIC RESULT: PASS — NUT transport and FFmpeg normalization completed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
