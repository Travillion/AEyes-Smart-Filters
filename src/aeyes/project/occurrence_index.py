"""Standalone access to the source-level indexes used by the native workflows."""

import os
import subprocess
from contextlib import nullcontext
from functools import cache
from pathlib import Path

from aeyes.video.d3d11va_occurrences import ffmpeg_build
from aeyes.video.probe import FFprobeError, probe_media

from .dsa_writer import qualify_native_occurrences
from .native_worker import native_worker
from .pass2_evidence import (
    _find_occurrence_index,
    _read_decode,
    _stream,
    check_pass2_editorial_schema,
    install_pass2_editorial_schema,
)
from .progress import check_cancelled, timed_phase
from .source import verify_registered_source


def _registered_movie(db, revision_id):
    row = db.execute("""
        SELECT path FROM source_media_location WHERE source_revision_id=? AND is_current=1
    """, (revision_id,)).fetchone()
    if row is None:
        raise ValueError("Register a current location for this movie revision")
    return Path(row[0]).resolve(strict=True)


def _registered_streams(db, revision_id):
    streams = dict(db.execute("""
        SELECT stream_index, stream_id FROM video_stream WHERE source_revision_id=?
        ORDER BY stream_index
    """, (revision_id,)))
    if not streams:
        raise ValueError("This movie revision has no registered video streams")
    return streams


def _primary_index(movie):
    try:
        primary = probe_media(movie).primary_video
    except FFprobeError as exc:
        raise ValueError(str(exc)) from exc
    return primary.index if primary is not None else None


@cache
def _intel_available(build):
    if os.name != "nt" or build is None:
        return False
    try:
        result = subprocess.run([
            "ffmpeg", "-nostdin", "-v", "error", "-init_hw_device", "d3d11va=igpu:,vendor_id=0x8086",
            "-f", "lavfi", "-i", "nullsrc=s=16x16", "-frames:v", "1", "-f", "null", "-",
        ], capture_output=True, timeout=10, check=False)
    except (OSError, subprocess.SubprocessError):
        return False
    return result.returncode == 0


def occurrence_index_choices(db, revision_id):
    """Report decoder compatibility without decoding or changing the source."""
    streams = _registered_streams(db, revision_id)
    try:
        primary = _primary_index(_registered_movie(db, revision_id))
    except (OSError, ValueError, subprocess.SubprocessError):
        primary = None
    installed = check_pass2_editorial_schema(db)
    try:
        build = ffmpeg_build() if os.name == "nt" else None
    except (OSError, ValueError, subprocess.SubprocessError):
        build = None
    rows = []
    for index, stream_id in streams.items():
        stream = _stream(db, stream_id)
        availability = {}
        for decoder in ("software", "d3d11va"):
            if decoder == "d3d11va" and (index != primary or build is None):
                availability[decoder] = {"status": "unavailable"}
                continue
            try:
                prior = _find_occurrence_index(db, stream, decoder, build=build) if installed else None
                availability[decoder] = (
                    {"status": "compatible", "occurrences": len(prior[1]["pts"])}
                    if prior else {"status": "missing"}
                )
            except ValueError as exc:
                availability[decoder] = {"status": "unavailable", "error": str(exc)}
        rows.append({"index": index, "decoders": availability})
    return {
        "streams": rows, "primary_stream": primary,
        "suggested_decoder": "d3d11va" if primary in streams and _intel_available(build) else "software",
    }


@native_worker("operation_id")
def build_occurrence_index(db, revision_id, stream_index, decoder, *, operation_id):
    """Verify and index one registered video stream without creating scene evidence."""
    if decoder not in ("software", "d3d11va"):
        raise ValueError("Select software or Intel D3D11VA occurrence indexing")
    streams = _registered_streams(db, revision_id)
    movie = _registered_movie(db, revision_id)
    if os.name == "nt":
        from .windows_staging import open_payload

        guard = open_payload(movie, create=False)
    else:
        guard = nullcontext()
    with guard:
        with timed_phase("Verify registered source", decoder=decoder):
            check_cancelled()
            primary = _primary_index(movie) if stream_index is None or decoder == "d3d11va" else None
            if stream_index is None:
                stream_index = primary
            if type(stream_index) is not int or stream_index not in streams:
                raise ValueError("Select a registered video stream")
            if decoder == "d3d11va" and stream_index != primary:
                raise ValueError("Intel D3D11VA indexing requires the primary video stream")
            stream = _stream(db, streams[stream_index])
            movie, before, _ = verify_registered_source(db, stream, movie, establish=True)
        check_cancelled()
        qualification = {"primary_video": True, "ffmpeg_build": ffmpeg_build()} if decoder == "d3d11va" else None
        install_pass2_editorial_schema(db)
        decode = qualify_native_occurrences(db, stream, movie, before, decoder, qualification)
        _, evidence = _read_decode(db, decode)
        return {"decode_id": decode, "stream_index": stream_index, "occurrences": len(evidence["pts"])}
