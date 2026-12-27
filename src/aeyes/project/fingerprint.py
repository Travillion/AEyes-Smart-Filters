"""Deterministic source-media fingerprints for relocation and change detection."""
from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass
from pathlib import Path
from time import monotonic
from typing import BinaryIO

from .progress import check_cancelled, timed_phase

SAMPLE_BLOCK_SIZE = 65_536
SAMPLE_COUNT = 10
SAMPLED_ALGORITHM = "sampled-sha256-v1"


class SourceChangedError(OSError):
    """Raised when a source file changes while it is being fingerprinted."""


@dataclass(frozen=True, slots=True)
class SourceFingerprint:
    algorithm: str
    file_size: int
    sampled_sha256: str
    sample_offsets: tuple[int, ...]
    sample_block_size: int
    full_sha256: str | None = None


def _sample_offsets(file_size: int, block_size: int = SAMPLE_BLOCK_SIZE) -> tuple[int, ...]:
    if file_size <= 0:
        raise ValueError("Cannot fingerprint an empty source file")
    if file_size <= block_size:
        return (0,)
    span = file_size - block_size
    offsets = {0, span}
    offsets.update((index * span) // (SAMPLE_COUNT - 1) for index in range(1, SAMPLE_COUNT - 1))
    return tuple(sorted(offsets))


def _read_exact(handle: BinaryIO, length: int, *, offset: int) -> bytes:
    handle.seek(offset)
    data = handle.read(length)
    if len(data) != length:
        raise SourceChangedError(
            f"Source ended while reading sample at offset {offset}: expected {length}, got {len(data)}"
        )
    return data


def _stable_stat(handle: BinaryIO) -> os.stat_result:
    return os.fstat(handle.fileno())


def _same_file_snapshot(before: os.stat_result, after: os.stat_result) -> bool:
    return (
        before.st_size == after.st_size
        and before.st_mtime_ns == after.st_mtime_ns
        and before.st_dev == after.st_dev
        and before.st_ino == after.st_ino
        and before.st_ctime_ns == after.st_ctime_ns
    )


def fingerprint_file(
    path: str | Path,
    *,
    include_full_sha256: bool = False,
    block_size: int = SAMPLE_BLOCK_SIZE,
) -> SourceFingerprint:
    """Fingerprint one stable file handle; full SHA-256 is opt-in due to UHD I/O cost."""
    if block_size <= 0:
        raise ValueError("block_size must be positive")

    with Path(path).open("rb") as handle:
        before = _stable_stat(handle)
        size = before.st_size
        offsets = _sample_offsets(size, block_size)
        digest = hashlib.sha256()
        digest.update(b"aeyes:source:sampled-sha256-v1\0")
        digest.update(size.to_bytes(8, "big", signed=False))

        for offset in offsets:
            length = min(block_size, size - offset)
            sample = _read_exact(handle, length, offset=offset)
            digest.update(offset.to_bytes(8, "big", signed=False))
            digest.update(length.to_bytes(8, "big", signed=False))
            digest.update(sample)

        full_digest: str | None = None
        if include_full_sha256:
            full = hashlib.sha256()
            handle.seek(0)
            with timed_phase("Source verification (full SHA-256)", total_bytes=size) as progress:
                report_at = monotonic() + 1
                while chunk := handle.read(1024 * 1024):
                    check_cancelled()
                    full.update(chunk)
                    if monotonic() >= report_at:
                        progress(bytes_read=handle.tell())
                        report_at = monotonic() + 1
            full_digest = full.hexdigest()

        after = _stable_stat(handle)
        if not _same_file_snapshot(before, after):
            raise SourceChangedError("Source file changed while fingerprinting")

    return SourceFingerprint(
        algorithm=SAMPLED_ALGORITHM,
        file_size=size,
        sampled_sha256=digest.hexdigest(),
        sample_offsets=offsets,
        sample_block_size=block_size,
        full_sha256=full_digest,
    )
