from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from aeyes.analysis.directed_blocks import (
    BLOCK_SCHEMA_VERSION,
    BlockDraft,
    block_draft_payload,
    build_block_draft,
)
from aeyes.analysis.directed_review import (
    DirectedReviewSession,
    HumanFrameDecision,
    load_directed_review_session_from_archive,
    load_human_decisions,
)
from aeyes.analysis.pass2_models import MovieSourceIdentity, Pass2Error


@dataclass(frozen=True)
class Pass2Input:
    """Validated immutable Block Builder input for a Pass 2 run."""

    archive_directory: Path | None
    revision_path: Path | None
    revision: int
    revision_sha256: str
    session: DirectedReviewSession
    draft: BlockDraft
    movie: MovieSourceIdentity


def _read_object(path: Path, description: str) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise Pass2Error(f"Unable to read {description}: {exc}") from exc
    if not isinstance(value, Mapping):
        raise Pass2Error(f"{description} must contain a JSON object.")
    return dict(value)


def _movie_fingerprint(path: Path) -> str:
    """Match the quick source fingerprint used when the directed archive is created."""
    stat = path.stat()
    digest = hashlib.sha256()
    digest.update(str(stat.st_size).encode("ascii"))
    with path.open("rb") as stream:
        digest.update(stream.read(1024 * 1024))
        if stat.st_size > 1024 * 1024:
            stream.seek(max(0, stat.st_size - 1024 * 1024))
            digest.update(stream.read(1024 * 1024))
    return digest.hexdigest()


def _validate_movie_identity(archive: Mapping[str, Any]) -> MovieSourceIdentity:
    movie = archive.get("movie")
    if not isinstance(movie, Mapping):
        raise Pass2Error("Canonical archive is missing movie identity metadata.")
    raw_path = movie.get("source_path")
    expected_size = movie.get("file_size_bytes")
    expected_mtime = movie.get("modified_time_ns")
    expected_fingerprint = movie.get("fingerprint")
    if not isinstance(raw_path, str) or not raw_path.strip():
        raise Pass2Error("Canonical archive movie source_path is invalid.")
    if (
        isinstance(expected_size, bool)
        or not isinstance(expected_size, int)
        or expected_size < 0
        or isinstance(expected_mtime, bool)
        or not isinstance(expected_mtime, int)
        or expected_mtime < 0
        or not isinstance(expected_fingerprint, str)
        or not expected_fingerprint
    ):
        raise Pass2Error("Canonical archive does not contain complete movie identity metadata.")

    source = Path(raw_path).expanduser().resolve()
    if not source.is_file():
        raise Pass2Error(f"Pass 2 source movie is unavailable: {source}")
    stat = source.stat()
    if stat.st_size != expected_size:
        raise Pass2Error("Source movie size differs from the canonical archive identity.")
    if stat.st_mtime_ns != expected_mtime:
        raise Pass2Error(
            "Source movie modification time differs from the canonical archive identity."
        )
    fingerprint = _movie_fingerprint(source)
    if fingerprint != expected_fingerprint:
        raise Pass2Error("Source movie fingerprint differs from the canonical archive identity.")

    duration_value = movie.get("duration_seconds")
    try:
        duration = Decimal(str(duration_value)) if duration_value is not None else None
    except (InvalidOperation, TypeError, ValueError):
        raise Pass2Error("Canonical archive movie duration is invalid.") from None
    if duration is not None and (not duration.is_finite() or duration <= 0):
        raise Pass2Error("Canonical archive movie duration is invalid.")
    return MovieSourceIdentity(
        source_path=str(source),
        file_size_bytes=stat.st_size,
        modified_time_ns=stat.st_mtime_ns,
        fingerprint=fingerprint,
        duration_seconds=duration,
    )


def _validate_revision_payload(
    payload: Mapping[str, Any],
    *,
    revision: int,
    session: DirectedReviewSession,
    decisions: Mapping[str, HumanFrameDecision],
) -> BlockDraft:
    if payload.get("schema_version") != BLOCK_SCHEMA_VERSION:
        raise Pass2Error("Unsupported Block Builder revision schema.")
    if payload.get("revision") != revision:
        raise Pass2Error("Saved Block Builder revision number does not match its filename.")
    if (
        payload.get("archive_id") != session.archive_id
        or payload.get("source_run_id") != session.run_id
        or payload.get("scene_id") != session.scene_id
    ):
        raise Pass2Error("Saved Block Builder revision belongs to a different archive or run.")
    overrides = payload.get("editorial_overrides")
    if not isinstance(overrides, Mapping) or not all(
        isinstance(key, str) and isinstance(value, str) for key, value in overrides.items()
    ):
        raise Pass2Error("Saved Block Builder revision has invalid editorial overrides.")

    draft = build_block_draft(session, decisions, overrides)
    if payload.get("decision_fingerprint") != draft.decision_fingerprint:
        raise Pass2Error("Content decisions changed after this Block Builder revision was saved.")
    expected = json.loads(json.dumps(block_draft_payload(draft), allow_nan=False))
    for key in (
        "schema_version",
        "archive_id",
        "source_run_id",
        "scene_id",
        "decision_fingerprint",
        "frames",
        "sequences",
        "gaps",
        "blocks",
        "editorial_overrides",
        "cut_frame_keys",
        "keep_frame_keys",
    ):
        if payload.get(key) != expected.get(key):
            raise Pass2Error(f"Saved Block Builder revision has inconsistent {key!r} data.")
    return draft


def load_pass2_input(
    archive_directory: str | Path,
    revision: int,
    *,
    manifest_path: str | Path | None = None,
    allow_keep_only: bool = False,
    pinned_review: Mapping[str, HumanFrameDecision] | None = None,
) -> Pass2Input:
    """Load and validate one exact immutable Block Builder revision."""
    if isinstance(revision, bool) or not isinstance(revision, int) or revision < 1:
        raise Pass2Error("A positive Block Builder revision number is required.")
    root = Path(archive_directory).expanduser().resolve()
    archive = _read_object(root / "archive-manifest.json", "canonical archive manifest")
    if archive.get("database_sampling", {}).get("primary_video") is False:
        raise Pass2Error("Legacy Pass 2 requires a primary-video archive.")
    revision_path = root / "review" / "block-configurations" / f"revision-{revision:03d}.json"
    payload = _read_object(revision_path, f"Block Builder revision {revision:03d}")
    revision_hash = hashlib.sha256(revision_path.read_bytes()).hexdigest()

    source_run_id = payload.get("source_run_id")
    if not isinstance(source_run_id, str) or not source_run_id.strip():
        raise Pass2Error("Saved Block Builder revision is missing source_run_id.")
    run_manifest = (
        Path(manifest_path).expanduser().resolve()
        if manifest_path is not None
        else root / "runs" / source_run_id / "run-manifest.json"
    )
    try:
        run_manifest.relative_to(root)
    except ValueError:
        raise Pass2Error("Selected model run manifest is outside the archive.") from None
    session = load_directed_review_session_from_archive(root, run_manifest)
    if session.run_id != source_run_id:
        raise Pass2Error("Selected model manifest does not match the saved Block Builder revision.")
    movie = _validate_movie_identity(archive)
    if Path(session.movie_path).expanduser().resolve() != Path(movie.source_path):
        raise Pass2Error("Selected model run references a different source movie.")

    decisions = load_human_decisions(session) if pinned_review is None else pinned_review
    draft = _validate_revision_payload(
        payload,
        revision=revision,
        session=session,
        decisions=decisions,
    )
    if not draft.blocks and not allow_keep_only:
        raise Pass2Error("The selected Block Builder revision contains no CUT blocks.")
    return Pass2Input(
        archive_directory=root,
        revision_path=revision_path,
        revision=revision,
        revision_sha256=revision_hash,
        session=session,
        draft=draft,
        movie=movie,
    )
