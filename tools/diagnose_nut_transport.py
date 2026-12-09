#!/usr/bin/env python
"""Diagnose the local FFmpeg/PyAV capabilities and lossless NUT frame transport.

Run from the repository root with the project virtual environment active:
  python tools/diagnose_nut_transport.py
  python tools/diagnose_nut_transport.py --media "E:\\Movies\\Example.mkv" --timestamps 120,121.5,300

The script is diagnostic only. It never modifies the source media and stores
its temporary NUT file in the operating system's temporary directory.
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
from fractions import Fraction
from pathlib import Path
from typing import Any

import av


def run_command(command: list[str], timeout: int = 30) -> dict[str, Any]:
    try:
        result = subprocess.run(
            command,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
        return {
            "returncode": result.returncode,
            "stdout": result.stdout.strip(),
            "stderr": result.stderr.strip(),
        }
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"returncode": None, "error": str(exc)}


def version_tuple(value: Any) -> str:
    try:
        return ".".join(str(part) for part in value)
    except TypeError:
        return str(value)


def listed_names(output: str) -> set[str]:
    """Extract FFmpeg component names from its tabular listing output.

    FFmpeg listings put capability flags in column 1 and the component name
    in column 2. Descriptions or media-type arrows follow in later columns.
    """
    names: set[str] = set()
    for line in output.splitlines():
        fields = line.split()
        # FFmpeg uses a variable-length flags field (for example "..C",
        # "DEV", or " E"). Do not whitelist its first character: the flags
        # differ between filters, codecs, muxers, and demuxers.
        if len(fields) >= 2:
            names.update(fields[1].split(","))
    return names


def ffmpeg_diagnostics() -> dict[str, Any]:
    executable = shutil.which("ffmpeg")
    report: dict[str, Any] = {"executable": executable}
    if not executable:
        return report

    version = run_command([executable, "-hide_banner", "-version"])
    report["version"] = version.get("stdout", "").splitlines()[:3]
    filters = run_command([executable, "-hide_banner", "-filters"])
    encoders = run_command([executable, "-hide_banner", "-encoders"])
    muxers = run_command([executable, "-hide_banner", "-muxers"])
    demuxers = run_command([executable, "-hide_banner", "-demuxers"])

    filter_names = listed_names(filters.get("stdout", ""))
    encoder_names = listed_names(encoders.get("stdout", ""))
    muxer_names = listed_names(muxers.get("stdout", ""))
    demuxer_names = listed_names(demuxers.get("stdout", ""))

    report["listing_commands"] = {
        "filters": {"returncode": filters.get("returncode"), "error": filters.get("error")},
        "encoders": {"returncode": encoders.get("returncode"), "error": encoders.get("error")},
        "muxers": {"returncode": muxers.get("returncode"), "error": muxers.get("error")},
        "demuxers": {"returncode": demuxers.get("returncode"), "error": demuxers.get("error")},
    }
    report["filters"] = {
        name: name in filter_names for name in ("scale", "zscale", "tonemap", "format", "sidedata")
    }
    report["ffv1_encoder"] = "ffv1" in encoder_names
    report["nut_muxer"] = "nut" in muxer_names
    report["nut_demuxer"] = "nut" in demuxer_names
    report["filter_help"] = {
        name: run_command([executable, "-hide_banner", "-h", f"filter={name}"])
        for name in ("scale", "zscale", "tonemap")
    }
    return report


def pyav_diagnostics() -> dict[str, Any]:
    try:
        ffv1 = av.codec.Codec("ffv1", "w")
        ffv1_formats = sorted(fmt.name for fmt in (ffv1.video_formats or []))
        ffv1_error = None
    except Exception as exc:  # noqa: BLE001 -- codec availability is diagnostic information.
        ffv1_formats = []
        ffv1_error = str(exc)

    available_filters = sorted(getattr(av.filter, "filters_available", ()))
    return {
        "version": av.__version__,
        "library_versions": {
            name: version_tuple(value) for name, value in av.library_versions.items()
        },
        "filters": {
            name: name in available_filters
            for name in ("scale", "zscale", "tonemap", "format", "colorspace")
        },
        "ffv1_encoder_formats": ffv1_formats,
        "ffv1_encoder_error": ffv1_error,
        "nut_muxer_open_test": "not yet tested",
    }


def frame_metadata(frame: av.VideoFrame) -> dict[str, Any]:
    return {
        "pts": frame.pts,
        "time_base": str(Fraction(frame.time_base)) if frame.time_base else None,
        "width": frame.width,
        "height": frame.height,
        "pixel_format": frame.format.name,
        "color_range": str(frame.color_range),
        "colorspace": str(frame.colorspace),
        "color_primaries": str(frame.color_primaries),
        "color_trc": str(frame.color_trc),
    }


def select_frames(
    media_path: Path, timestamps: list[Fraction]
) -> tuple[list[av.VideoFrame], list[dict[str, Any]]]:
    frames: list[av.VideoFrame] = []
    selections: list[dict[str, Any]] = []
    with av.open(str(media_path), mode="r") as container:
        if not container.streams.video:
            raise RuntimeError("Input contains no video stream.")
        stream = container.streams.video[0]
        if stream.time_base is None:
            raise RuntimeError("Input video stream has no time base.")
        origin = (
            Fraction(container.start_time, av.time_base)
            if container.start_time is not None
            else Fraction(stream.start_time) * Fraction(stream.time_base)
            if stream.start_time is not None
            else Fraction(0)
        )
        seek_pts = int((timestamps[0] + origin) / Fraction(stream.time_base))
        if seek_pts > 0:
            container.seek(seek_pts, stream=stream, backward=True, any_frame=False)

        decoded = iter(container.decode(stream))
        for requested in timestamps:
            selected = None
            actual = None
            for frame in decoded:
                if frame.pts is None:
                    continue
                tb = Fraction(frame.time_base or stream.time_base)
                candidate = Fraction(frame.pts) * tb - origin
                if candidate >= requested:
                    selected, actual = frame, candidate
                    break
            if selected is None:
                raise RuntimeError(
                    f"Reached end of video before requested timestamp {float(requested):.6f}s."
                )
            frames.append(selected)
            selections.append(
                {
                    "requested_seconds": float(requested),
                    "actual_seconds": float(actual),
                    "source": frame_metadata(selected),
                }
            )
    return frames, selections


def nut_transport_test(media_path: Path, timestamps: list[Fraction]) -> dict[str, Any]:
    frames, selections = select_frames(media_path, timestamps)
    first = frames[0]
    pixel_format = first.format.name
    encoder = av.codec.Codec("ffv1", "w")
    supported = {fmt.name for fmt in (encoder.video_formats or [])}
    if pixel_format not in supported:
        raise RuntimeError(
            f"FFV1 encoder does not advertise source pixel format {pixel_format!r}. "
            f"No conversion was attempted. Supported formats: {sorted(supported)}"
        )
    if any(
        frame.width != first.width
        or frame.height != first.height
        or frame.format.name != pixel_format
        for frame in frames
    ):
        raise RuntimeError(
            "Selected frames change dimensions or pixel format; this diagnostic "
            "intentionally refuses implicit conversion."
        )

    with tempfile.TemporaryDirectory(prefix="aeyes-nut-diagnostic-") as temp_dir:
        nut_path = Path(temp_dir) / "selected-source-frames.nut"
        with av.open(str(nut_path), mode="w", format="nut") as output:
            output_stream = output.add_stream("ffv1", rate=Fraction(1, 1))
            output_stream.width = first.width
            output_stream.height = first.height
            output_stream.pix_fmt = pixel_format
            output_stream.time_base = Fraction(first.time_base)
            for frame in frames:
                for packet in output_stream.encode(frame):
                    output.mux(packet)
            for packet in output_stream.encode(None):
                output.mux(packet)

        roundtrip: list[dict[str, Any]] = []
        with av.open(str(nut_path), mode="r", format="nut") as reopened:
            if not reopened.streams.video:
                raise RuntimeError("NUT output contains no video stream.")
            for frame in reopened.decode(reopened.streams.video[0]):
                roundtrip.append(frame_metadata(frame))

        if len(roundtrip) != len(frames):
            raise RuntimeError(
                f"NUT frame-count mismatch: wrote {len(frames)}, read {len(roundtrip)}."
            )

        comparisons = []
        for index, (before, after) in enumerate(zip(frames, roundtrip)):
            source_time = Fraction(before.pts) * Fraction(before.time_base)
            output_time = Fraction(after["pts"]) * Fraction(after["time_base"])
            comparisons.append(
                {
                    "index": index,
                    "timestamp_exact": source_time == output_time,
                    "source_timestamp": str(source_time),
                    "nut_timestamp": str(output_time),
                    "pixel_format_preserved": before.format.name == after["pixel_format"],
                    "dimensions_preserved": (
                        before.width == after["width"] and before.height == after["height"]
                    ),
                    "color_metadata_before": {
                        key: selections[index]["source"][key]
                        for key in ("color_range", "colorspace", "color_primaries", "color_trc")
                    },
                    "color_metadata_after": {
                        key: after[key]
                        for key in ("color_range", "colorspace", "color_primaries", "color_trc")
                    },
                }
            )

        return {
            "media": str(media_path),
            "selected_frames": selections,
            "nut_frames": roundtrip,
            "comparisons": comparisons,
            "all_timestamps_exact": all(item["timestamp_exact"] for item in comparisons),
            "all_pixel_formats_preserved": all(
                item["pixel_format_preserved"] for item in comparisons
            ),
            "all_dimensions_preserved": all(item["dimensions_preserved"] for item in comparisons),
            "all_color_metadata_preserved": all(
                item["color_metadata_before"] == item["color_metadata_after"]
                for item in comparisons
            ),
            "temporary_file_removed": not nut_path.exists(),
        }


def parse_timestamps(value: str) -> list[Fraction]:
    try:
        result = [Fraction(item.strip()) for item in value.split(",") if item.strip()]
    except (ValueError, ZeroDivisionError) as exc:
        raise argparse.ArgumentTypeError(f"Invalid timestamp list: {exc}") from exc
    if not result or any(item < 0 for item in result):
        raise argparse.ArgumentTypeError("Provide one or more non-negative timestamps.")
    if result != sorted(set(result)):
        raise argparse.ArgumentTypeError("Timestamps must be unique and increasing.")
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--media", type=Path, help="Optional SDR or HDR test movie.")
    parser.add_argument(
        "--timestamps",
        type=parse_timestamps,
        default=parse_timestamps("10,20,30"),
        help="Comma-separated movie-relative seconds, e.g. 120,121.5,300 (default: 10,20,30).",
    )
    args = parser.parse_args()

    report: dict[str, Any] = {
        "python": sys.version,
        "pyav": pyav_diagnostics(),
        "system_ffmpeg": ffmpeg_diagnostics(),
    }
    if args.media:
        media = args.media.expanduser().resolve()
        if not media.is_file():
            parser.error(f"Media file does not exist: {media}")
        try:
            report["nut_transport"] = nut_transport_test(media, args.timestamps)
        except Exception as exc:  # noqa: BLE001 -- record transport-test failures and continue.
            report["nut_transport"] = {"passed": False, "error": f"{type(exc).__name__}: {exc}"}
    else:
        report["nut_transport"] = {
            "status": "not run",
            "instructions": "Pass --media and --timestamps to test real decoded frames.",
        }

    print(json.dumps(report, indent=2, default=str))
    ffmpeg = report["system_ffmpeg"]
    required = (
        bool(ffmpeg.get("executable"))
        and bool(ffmpeg.get("filters", {}).get("scale"))
        and bool(ffmpeg.get("filters", {}).get("zscale"))
        and bool(ffmpeg.get("filters", {}).get("tonemap"))
        and bool(ffmpeg.get("ffv1_encoder"))
        and bool(ffmpeg.get("nut_muxer"))
        and bool(ffmpeg.get("nut_demuxer"))
    )
    if not required:
        print(
            "\nDIAGNOSTIC RESULT: FAIL — one or more required system FFmpeg capabilities "
            "are unavailable. See the JSON report.",
            file=sys.stderr,
        )
        return 2
    if args.media:
        transport = report["nut_transport"]
        passed = (
            "error" not in transport
            and transport["all_timestamps_exact"]
            and transport["all_pixel_formats_preserved"]
            and transport["all_dimensions_preserved"]
            and transport["all_color_metadata_preserved"]
        )
        if not passed:
            print("\nDIAGNOSTIC RESULT: FAIL — NUT transport proof did not pass.", file=sys.stderr)
            return 3
    print("\nDIAGNOSTIC RESULT: PASS — required system FFmpeg capabilities are present.")
    if not args.media:
        print("NUT transport remains untested; rerun with --media to complete Phase 1.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
