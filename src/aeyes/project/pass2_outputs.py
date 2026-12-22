"""Explicit adapters from exact database Pass 2 intervals to derived outputs."""

from __future__ import annotations

import json
import os
from dataclasses import replace
from decimal import Decimal
from fractions import Fraction
from pathlib import Path
from tempfile import TemporaryDirectory

from aeyes.analysis.pass2_cut_preview import write_cut_preview
from aeyes.analysis.pass2_kodi_edl import render_kodi_edl
from aeyes.video.sampler import _fraction_to_decimal

from .fingerprint import fingerprint_file
from .pass2_editorial import export_pass2_editorial_result
from .pass2_evidence import _stream
from .source import _same_snapshot


def verify_pass2_source(db, stream_id, source_path):
    stream = _stream(db, stream_id)
    source = Path(source_path).resolve(strict=True)
    before = source.stat()
    fingerprint = fingerprint_file(source, include_full_sha256=True)
    if (
        stream["verification_status"] != "verified"
        or not stream["full_sha256"]
        or (fingerprint.file_size, fingerprint.algorithm, fingerprint.sampled_sha256,
            fingerprint.full_sha256) != (
                stream["file_size"], stream["fingerprint_algorithm"],
                stream["sampled_fingerprint"], stream["full_sha256"],
            )
        or not _same_snapshot(before, source.stat())
    ):
        raise ValueError("Source media differs from the pinned Pass 2 source revision")
    return source, before


def _load_intervals(db, result_id):
    result = json.loads(export_pass2_editorial_result(db, result_id))
    if result["schema_version"] != 2:
        raise ValueError("This adapter requires the movie timeline pin from a qualified Pass 2 run")
    pins = result["workflow"]["manifest"]["database_editorial"]["pins"]
    origin = Fraction(pins["movie_timeline_origin"])
    base = Fraction(*result["time_base"])
    intervals = [(item["start_pts"] * base - origin, item["end_pts"] * base - origin)
                 for item in result["intervals"]]
    if any(start < 0 for start, _ in intervals):
        raise ValueError("Qualified interval starts before the movie timeline")
    return result, origin, intervals


def reconstruct_pass2_edl(db, result_id):
    """Build Kodi EDL text directly from SQLite using exact half-up millisecond rounding."""
    _, _, intervals = _load_intervals(db, result_id)

    def milliseconds(value):
        return int(value * 1000 + Fraction(1, 2))

    quantized = [(milliseconds(start), milliseconds(end)) for start, end in intervals]
    visible = [(Decimal(start) / 1000, Decimal(end) / 1000)
               for start, end in quantized if end > start]
    return render_kodi_edl(visible) if visible else ""


def reconstruct_pass2_preview(db, result_id, source_path, destination, *, padding_seconds=None):
    """Render an approximate preview from the pinned source and publish to a new file."""
    result, origin, intervals = _load_intervals(db, result_id)
    source, before = verify_pass2_source(db, result["stream_id"], source_path)
    output = Path(destination).expanduser().absolute()
    if output.suffix.lower() != ".mp4":
        raise ValueError("Pass 2 preview destination must end in .mp4")
    if output.exists() or output.is_symlink():
        raise FileExistsError(f"Pass 2 preview destination already exists: {output}")
    if padding_seconds is None:
        padding_seconds = result["workflow"]["manifest"]["configuration"]["cut_preview"][
            "padding_seconds"
        ]
    with TemporaryDirectory(prefix=".pass2-preview-", dir=output.parent) as staging:
        preview = write_cut_preview(
            source, [(_fraction_to_decimal(start), _fraction_to_decimal(end))
                     for start, end in intervals], Path(staging) / "preview.mp4",
            padding_seconds=padding_seconds,
            source_timeline_origin_seconds=_fraction_to_decimal(origin),
        )
        if not _same_snapshot(before, source.stat()):
            raise ValueError("Source changed while rendering the Pass 2 preview")
        os.link(preview.path, output)
    return replace(preview, path=output)
