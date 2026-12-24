"""Explicit, transient review images from qualified acquisition evidence."""

import io
import json
import os
from base64 import b64decode
from contextlib import closing
from dataclasses import dataclass
from decimal import Decimal
from fractions import Fraction
from hashlib import sha256
from pathlib import Path
from threading import Lock

from aeyes.analysis.directed_scene import _archive_image
from aeyes.analysis.ollama import _encode_image
from aeyes.video.d3d11va_occurrences import ffmpeg_build
from aeyes.video.sampler import (
    MediaSamplingError,
    iter_scheduled_frames,
    movie_relative_timestamp,
    scheduled_source_timing,
)
from aeyes.video.sampling import SamplingSchedule
from aeyes.video.timestamps import TimeRange

from .database import read_snapshot
from .frame_cache import load_frame, remember_frame
from .pass2_evidence import _read_decode, _stream, require_census_selection
from .pass2_outputs import verify_pass2_source
from .paths import managed_asset_root
from .reconstruction import _query_one
from .source import _same_snapshot, source_verification_policy


@dataclass(frozen=True, slots=True)
class RegeneratedImage:
    acquisition_id: str
    frame_id: str
    pts: int
    time_base: Fraction
    original_sha256: str | None
    sha256: str
    payload: bytes

    @property
    def matches_original(self):
        return self.sha256 == self.original_sha256 if self.original_sha256 else None


class ReviewSourceVerifier:
    """Reuse one full source verification while a review server sees the same file snapshot."""

    def __init__(self):
        self._lock = Lock()
        self._key = None
        self._verified = None
        self._pin_windows_source = False
        self._held_source = None

    def __enter__(self):
        self._pin_windows_source = os.name == "nt"
        return self

    def __exit__(self, *_):
        if self._held_source is not None:
            self._held_source.close()
            self._held_source = None
        self._key = self._verified = None
        self._pin_windows_source = False

    def verify(self, db, stream_id, source_path):
        source = Path(source_path).resolve(strict=True)
        stream = _stream(db, stream_id)
        key = (stream_id, source, stream["source_revision_id"], stream["full_sha256"],
               source_verification_policy(db, stream["project_id"]))
        with self._lock:
            if self._key != key or not _same_snapshot(self._verified, source.stat()):
                if self._pin_windows_source and (self._held_source is None or self._key != key):
                    from .windows_staging import open_payload

                    if self._held_source is not None:
                        self._held_source.close()
                    self._held_source = open_payload(source, create=False)
                source, before = verify_pass2_source(db, stream_id, source, native=True)
                self._key, self._verified = key, before
            return source, self._verified


def frame_image_identity(db, acquisition_id):
    row = _query_one(db, """
        SELECT a.*,f.stream_id,f.pts,t.sha256 AS original_sha256,l.path AS current_path
        FROM frame_acquisition a JOIN canonical_frame f USING(frame_id)
        LEFT JOIN artifact t USING(artifact_id)
        LEFT JOIN source_media_location l ON l.source_revision_id=f.source_revision_id
                                             AND l.is_current=1
        WHERE a.acquisition_id=? AND a.status='acquired'
    """, (acquisition_id,))
    if row is None or row["actual_pts"] != row["pts"]:
        raise ValueError("Acquisition has no qualified canonical frame")
    provenance = json.loads(row["normalization_json"])
    if not provenance.get("decode_id") or row["requested_time_num"] is None:
        raise ValueError("Acquisition lacks a qualified decoder or requested time")
    native_pass1 = provenance.get("pass1_native_image")
    original_sha256 = row["original_sha256"]
    if native_pass1:
        invocation = _query_one(db, """
            SELECT i.request_json FROM invocation_frame f JOIN model_invocation i USING(invocation_id)
            WHERE acquisition_id=?
        """, (acquisition_id,))
        if invocation:
            attempt = json.loads(invocation["request_json"])
            if submission := attempt.get("submission"):
                for frame, digest in zip(attempt["submitted_frames"], submission["image_sha256"], strict=True):
                    if frame["frame_id"] == provenance["frame_id"]:
                        original_sha256 = digest
                        break

    return row, provenance, original_sha256


@read_snapshot
def regenerate_frame_image(db, acquisition_id, source_path=None, *, review_source=None, decoder_override=None):
    """Render the pinned frame, with an optional separate presentation decoder."""
    row, provenance, original_sha256 = frame_image_identity(db, acquisition_id)
    stream = _stream(db, row["stream_id"])
    base = Fraction(stream["time_base_num"], stream["time_base_den"])
    native_pass1 = provenance.get("pass1_native_image")
    if db.execute("SELECT 1 FROM pass2_ambiguous_pts WHERE stream_id=? AND pts=?",
                  (row["stream_id"], row["pts"])).fetchone():
        raise ValueError("Frame occurrence is ambiguous")

    source_path = source_path or row["current_path"]
    if not source_path:
        raise ValueError("Select a verified source location for this revision")
    verify_source = review_source.verify if review_source is not None else verify_pass2_source
    source, before = verify_source(db, row["stream_id"], Path(source_path))
    root = managed_asset_root(db) if review_source is not None and decoder_override is None else None
    if original_sha256 and (cached := load_frame(root, stream["source_revision_id"], original_sha256)):
        return RegeneratedImage(acquisition_id, row["frame_id"], row["pts"], base,
                                original_sha256, original_sha256, cached)
    decode_stream, decode = _read_decode(db, provenance["decode_id"])
    if (decode_stream != row["stream_id"]
            or decode["source_full_sha256"] != stream["full_sha256"]
            or decode["pts"].count(row["pts"]) != 1):
        raise ValueError("Frame occurrence is absent, ambiguous or from a different source")

    decoder = decoder_override or row["decoder"]
    index = stream["stream_index"]
    if decoder not in {"d3d11va", "software"} or decode["decoder"] not in {"pyav-software", "ffmpeg-d3d11va"}:
        raise ValueError("Unsupported frame regeneration decoder")
    if decoder == "d3d11va":
        build = ffmpeg_build()
        census = decode.get("census", {})
        if decoder_override is None and (
            decode["decoder"] != "ffmpeg-d3d11va" or census.get("status") != "compatible"
            or index != census.get("stream_index") or build != census.get("ffmpeg_build")
        ):
            raise ValueError("D3D11VA regeneration requires the qualified FFmpeg route")
        if decoder_override is not None and scheduled_source_timing(source)[0] != index:
            raise ValueError("Hardware snapshot regeneration requires the primary video stream. Choose software for this frame.")
    actual_index, base, origin = scheduled_source_timing(source, index)
    if actual_index != index or [base.numerator, base.denominator] != decode["time_base"]:
        raise ValueError("Source stream timing differs from the acquisition")

    target = Fraction(row["requested_time_num"], row["requested_time_den"])
    target_decimal = Decimal(target.numerator) / Decimal(target.denominator)
    options = {"stream_index": index} if decoder == "software" else {}
    if decoder == "software" and decode["decoder"] == "ffmpeg-d3d11va":
        if decode["census"].get("status") != "compatible":
            raise ValueError("Software regeneration requires a qualified hardware occurrence index")
        require_census_selection(decode["pts"], base, origin, target, row["pts"])
        options["qualified_pts"] = decode["pts"]
    sampling = provenance.get("sampling")
    if sampling:
        bounds = sampling["time_range"]
        time_range = TimeRange(Decimal(bounds["start_seconds"]), Decimal(bounds["end_seconds"]))
        pin = provenance.get("database_sampling") or {}
        if Decimal(pin.get("movie_timeline_origin_seconds", "0")) != origin:
            raise ValueError("Movie timeline origin differs from the archive")
    else:
        # The submitted image mapping retains both the requested time and selected PTS.
        time_range = (
            TimeRange(Decimal(native_pass1["start"]), Decimal(native_pass1["end"]))
            if native_pass1 else TimeRange(max(Decimal(0), target_decimal - 1), target_decimal + 1)
        )
        if Decimal(provenance["actual_timestamp"]) != movie_relative_timestamp(row["pts"], base, origin):
            raise ValueError("Movie timeline origin differs from the submitted frame")

    actual = movie_relative_timestamp(row["pts"], base, origin)
    bounded = TimeRange(max(time_range.start, min(target_decimal, actual) - 1),
                        min(time_range.end, max(target_decimal, actual) + 1))
    windows = (bounded, time_range) if review_source is not None and bounded != time_range else (time_range,)
    for window in windows:
        schedule = SamplingSchedule(window, (target,), "explicit_timestamps")
        try:
            with closing(iter_scheduled_frames(source, schedule, decoder, **options)) as samples:
                sample = next(samples, None)
        except MediaSamplingError:
            if window == time_range:
                raise
            continue
        if sample is not None and (sample.pts, sample.time_base) == (row["pts"], base):
            payload = _review_jpeg(sample, native_pass1, sampling)
            digest = sha256(payload).hexdigest()
            if original_sha256 is None or original_sha256 == digest or window == time_range:
                break
    else:
        raise ValueError("Regeneration did not select the acquired frame")
    if not _same_snapshot(before, source.stat()):
        raise ValueError("Source changed during image regeneration")
    if decoder == "d3d11va" and ffmpeg_build() != build:
        raise ValueError("FFmpeg build changed during image regeneration")

    flagged = native_pass1 is None or db.execute("""
        SELECT 1 FROM invocation_frame f JOIN model_assessment a USING(invocation_frame_id)
        WHERE f.acquisition_id=? AND a.assessment_type='pass1'
    """, (acquisition_id,)).fetchone()
    if original_sha256 == digest and flagged:
        remember_frame(root, stream["source_revision_id"], payload)
    return RegeneratedImage(acquisition_id, row["frame_id"], row["pts"], base,
                            original_sha256, digest, payload)



def _review_jpeg(sample, native_pass1, sampling):
    if native_pass1:
        return b64decode(_encode_image(sample.image, native_pass1["max_side"], native_pass1["jpeg_quality"]))
    image = _archive_image(sample.image, sampling["image_max_side"] if sampling else 960)
    encoded = io.BytesIO()
    image.save(encoded, format="JPEG", quality=sampling["jpeg_quality"] if sampling else 90,
               optimize=False)
    return encoded.getvalue()
