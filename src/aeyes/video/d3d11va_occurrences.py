"""Intel D3D11VA occurrence census before any selection or pixel download."""

from __future__ import annotations

import json
import re
import subprocess
from collections import Counter, defaultdict
from fractions import Fraction
from itertools import pairwise, zip_longest
from pathlib import Path
from tempfile import TemporaryFile
from threading import Thread
from time import monotonic

from aeyes.project.fingerprint import fingerprint_file
from aeyes.project.pass2_evidence import _software_decode_timing
from aeyes.project.progress import check_cancelled, run_cancellable, timed_phase
from aeyes.project.source import _same_snapshot
from aeyes.video.d3d11va_metadata import _SHOWINFO_TIME_BASE
from aeyes.video.probe import probe_media
from aeyes.video.sampler import _d3d11va_decoder_options

_FRAME = re.compile(r"showinfo.*?\bn:\s*(\d+)\s+pts:\s*(\S+).*?\bfmt:(\S+)")


def parse_d3d11va_occurrences(lines, source_time_base):
    """Require ordered source PTS, contiguous ordinals and hardware surfaces."""
    ticks = []
    saw_time_base = False
    for line in lines:
        timing = _SHOWINFO_TIME_BASE.search(line)
        if timing:
            if Fraction(int(timing[1]), int(timing[2])) != source_time_base:
                raise ValueError("D3D11VA occurrence census changed the source time base")
            saw_time_base = True
        frame = _FRAME.search(line)
        if frame:
            ordinal, pts, surface = frame.groups()
            if int(ordinal) != len(ticks) or surface != "d3d11":
                raise ValueError("D3D11VA occurrence census lost ordinal or surface identity")
            try:
                ticks.append(int(pts))
            except ValueError:
                raise ValueError("D3D11VA occurrence census contains a missing PTS") from None
    if not saw_time_base or not ticks or any(a > b for a, b in pairwise(ticks)):
        raise ValueError("D3D11VA occurrence census is missing or out of presentation order")
    return ticks


def compare_occurrences(decoded, packet_ticks):
    """Compare presentation PTS multiplicities while retaining distinct repeat ordinals."""
    hardware = Counter(decoded)
    packets = Counter(packet_ticks)
    repeated = defaultdict(list)
    for ordinal, pts in enumerate(decoded):
        if hardware[pts] > 1:
            repeated[pts].append(ordinal)
    differences = [
        {"pts": pts, "hardware_occurrences": hardware[pts], "source_packets": packets[pts]}
        for pts in sorted(hardware.keys() | packets.keys(), key=lambda pts: (pts is None, pts))
        if pts is None or hardware[pts] != packets[pts]
    ]
    return {
        "status": "unsupported" if (differences or repeated) else "compatible",
        "decoded_frame_count": len(decoded),
        "source_packet_count": len(packet_ticks),
        "ambiguous_pts": [
            {"pts": pts, "decode_ordinals": ordinals} for pts, ordinals in repeated.items()
        ],
        "packet_census_differences": differences,
    }


def ffmpeg_build(executable="ffmpeg"):
    result = subprocess.run(
        [executable, "-version"], capture_output=True, text=True, encoding="utf-8",
        check=True, timeout=15,
    )
    return result.stdout.strip()


def observe_d3d11va_occurrences(
    source_path, *, ffmpeg="ffmpeg", ffprobe="ffprobe", timeout=900, short_software_reference=False,
):
    """Use one hardware metadata pass and a compressed packet scan on primary video."""
    source = Path(source_path).resolve(strict=True)
    before = source.stat()
    fingerprint = fingerprint_file(source)
    media = probe_media(source, ffprobe_path=ffprobe)
    stream = media.primary_video
    if stream is None:
        raise ValueError("Occurrence census requires a primary video stream")

    with timed_phase("Read compressed packet metadata", decoder="d3d11va"):
        packet_run = run_cancellable([
            ffprobe, "-v", "error", "-select_streams", str(stream.index),
            "-show_entries", "stream=index,time_base:packet=pts", "-show_packets",
            "-of", "json", str(source),
        ], capture_output=True, text=True, encoding="utf-8", timeout=timeout, check=True)
    if packet_run.stderr.strip():
        raise ValueError(f"FFprobe packet census reported errors: {packet_run.stderr.strip()}")
    packet_metadata = json.loads(packet_run.stdout)
    [packet_stream] = packet_metadata["streams"]
    if packet_stream["index"] != stream.index:
        raise ValueError("Packet census selected a different stream")
    base = Fraction(packet_stream["time_base"])
    packets = [int(item["pts"]) if item.get("pts") is not None else None
               for item in packet_metadata["packets"]]

    frame_limit = 1000
    if short_software_reference and len(packets) > frame_limit:
        raise ValueError("Software occurrence reference is limited to short fixtures (1000 packets)")

    build = ffmpeg_build(ffmpeg)
    command = [
        ffmpeg, "-hide_banner", "-nostdin", "-nostats", "-xerror", "-loglevel", "info",
        "-progress", "pipe:1",
        "-init_hw_device", "d3d11va=igpu:,vendor_id=0x8086", "-filter_hw_device", "igpu",
        "-hwaccel", "d3d11va", "-hwaccel_output_format", "d3d11",
        *_d3d11va_decoder_options(stream.codec),
        "-copyts", "-i", str(source), "-map", f"0:{stream.index}",
        "-an", "-sn", "-dn", "-vf", "showinfo=checksum=0", "-fps_mode", "passthrough",
        "-f", "null", "-",
    ]
    with (timed_phase("Index decoded occurrences to EOF", decoder="d3d11va",
                      packet_count=len(packets)) as progress, TemporaryFile() as log):
        with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=log) as process:
            latest = [0]

            def read_progress():
                for line in process.stdout:
                    key, _, value = line.strip().partition(b"=")
                    if key == b"frame" and value.strip().isdigit():
                        latest[0] = int(value)

            reader = Thread(target=read_progress, daemon=True)
            reader.start()
            deadline = monotonic() + timeout
            try:
                while process.poll() is None:
                    check_cancelled()
                    remaining = deadline - monotonic()
                    if remaining <= 0:
                        raise subprocess.TimeoutExpired(command, timeout)
                    try:
                        process.wait(timeout=min(1, remaining))
                    except subprocess.TimeoutExpired:
                        progress(decoded_frames=latest[0])
            finally:
                if process.poll() is None:
                    process.kill()
                process.wait()
                reader.join()
        log.seek(0)
        if process.returncode:
            log.seek(max(0, log.seek(0, 2) - 4000))
            raise ValueError(f"D3D11VA occurrence census failed: {log.read().decode(errors='replace')}")
        decoded = parse_d3d11va_occurrences(
            (line.decode("utf-8", errors="replace") for line in log), base,
        )
        progress(decoded_frames=len(decoded))
    report = compare_occurrences(decoded, packets)
    if short_software_reference:
        reference = _software_decode_timing(source, stream.index, base, frame_limit=frame_limit)
        differences = [
            {"ordinal": ordinal, "hardware_pts": hw, "software_pts": sw}
            for ordinal, (hw, sw) in enumerate(zip_longest(decoded, reference["pts"]))
            if hw != sw
        ]
        report["short_software_reference"] = {
            "pyav_version": reference["pyav_version"],
            "decoded_frame_count": len(reference["pts"]),
            "ordinal_differences": differences,
            "ambiguous_pts": compare_occurrences(reference["pts"], packets)["ambiguous_pts"],
        }
        if differences:
            report["status"] = "unsupported"
    if not _same_snapshot(before, source.stat()):
        raise ValueError("Source changed during D3D11VA occurrence qualification")
    return decoded, {
        "schema_version": 2,
        "source_sampled_sha256": fingerprint.sampled_sha256,
        "source_size": fingerprint.file_size,
        "stream_index": stream.index,
        "codec": stream.codec,
        "container": media.format_name,
        "dimensions": [stream.width, stream.height],
        "pixel_format": stream.pixel_format,
        "color_transfer": stream.color_transfer,
        "color_primaries": stream.color_primaries,
        "color_space": stream.color_space,
        "start_pts": stream.start_pts,
        "variable_pts_spacing": len({b - a for a, b in pairwise(decoded)}) > 1,
        "ffmpeg_build": build,
        "device_selection": "d3d11va=igpu:,vendor_id=0x8086",
        "time_base": [base.numerator, base.denominator],
        **report,
    }


def diagnose_d3d11va_occurrences(source_path, **options):
    """Return a summary without publishing the full ordered occurrence list."""
    return observe_d3d11va_occurrences(source_path, **options)[1]
