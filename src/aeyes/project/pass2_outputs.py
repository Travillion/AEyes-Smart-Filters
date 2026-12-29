"""Explicit adapters from exact database Pass 2 intervals to derived outputs."""

from __future__ import annotations

import json
from dataclasses import replace
from decimal import Decimal
from fractions import Fraction
from hashlib import file_digest
from pathlib import Path
from tempfile import TemporaryDirectory

from aeyes.analysis.pass2_cut_preview import write_cut_preview
from aeyes.analysis.pass2_kodi_edl import render_kodi_edl
from aeyes.video.sampler import _fraction_to_decimal

from .native_exports import export_file_snapshot, export_target, publish_export
from .pass2_editorial import export_pass2_editorial_result
from .pass2_evidence import _stream, verify_occurrence_source
from .source import _same_snapshot, verify_registered_source
from .staging_files import pinned_root


def verify_pass2_source(db, stream_id, source_path, *, native=False, establish=False):
    stream = _stream(db, stream_id)
    if native:
        source, before, _ = verify_registered_source(db, stream, source_path, establish=establish)
    else:
        source, before, _ = verify_occurrence_source(stream, source_path, require_full=True, db=db)
    return source, before


def _load_intervals(db, result_id, *, check_known_ambiguity=True):
    raw = (export_pass2_editorial_result(db, result_id) if check_known_ambiguity else
           export_pass2_editorial_result(db, result_id, check_known_ambiguity=False))
    result = json.loads(raw)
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


def reconstruct_pass2_preview(db, result_id, source_path, destination, *, padding_seconds=None,
                              overwrite=False, native=False, hash_output=False):
    """Render an approximate preview from the pinned source and publish to a new file."""
    result, origin, intervals = _load_intervals(db, result_id)
    source, before = verify_pass2_source(db, result["stream_id"], source_path, native=native)
    output = export_target(Path(destination).expanduser().absolute(), ".mp4", overwrite)
    if output.resolve() == source or (output.exists() and output.samefile(source)):
        raise ValueError("Export destination is the movie source")
    if padding_seconds is None:
        padding_seconds = result["workflow"]["manifest"]["configuration"]["cut_preview"][
            "padding_seconds"
        ]
    with pinned_root(output.parent) as tree:
        existing = export_file_snapshot(output) if overwrite else None
        with TemporaryDirectory(prefix=".pass2-preview-", dir=output.parent) as staging:
            preview = write_cut_preview(
                source, [(_fraction_to_decimal(start), _fraction_to_decimal(end))
                         for start, end in intervals], Path(staging) / "preview.mp4",
                padding_seconds=padding_seconds,
                source_timeline_origin_seconds=_fraction_to_decimal(origin),
            )
            if not _same_snapshot(before, source.stat()):
                raise ValueError("Source changed while rendering the Pass 2 preview")
            digest = None
            if hash_output:
                with preview.path.open("rb") as payload:
                    digest = file_digest(payload, "sha256").hexdigest()
            tree.check()
            if overwrite and export_file_snapshot(output) != existing:
                raise ValueError("File changed. Review the export destination again.")
            publish_export(preview.path, output, overwrite=existing is not None)
    return replace(preview, path=output, sha256=digest)
