from __future__ import annotations

import hashlib

import pytest

from aeyes.project.fingerprint import (
    SAMPLE_BLOCK_SIZE,
    SourceChangedError,
    _sample_offsets,
    fingerprint_file,
)
from aeyes.project.hashing import canonical_json_bytes, semantic_sha256


def test_sample_offsets_cover_boundaries_and_are_unique():
    assert _sample_offsets(10) == (0,)
    offsets = _sample_offsets(SAMPLE_BLOCK_SIZE + 1)
    assert offsets == (0, 1)
    offsets = _sample_offsets(10 * SAMPLE_BLOCK_SIZE)
    assert offsets[0] == 0
    assert offsets[-1] == 9 * SAMPLE_BLOCK_SIZE
    assert len(offsets) == len(set(offsets))


def test_empty_source_is_rejected(tmp_path):
    path = tmp_path / "empty.mkv"
    path.write_bytes(b"")
    with pytest.raises(ValueError, match="empty"):
        fingerprint_file(path)


def test_sampled_fingerprint_is_deterministic(tmp_path):
    path = tmp_path / "movie.bin"
    content = bytes(range(256)) * 1024
    path.write_bytes(content)
    first = fingerprint_file(path)
    second = fingerprint_file(path)
    assert first == second
    assert first.algorithm == "sampled-sha256-v1"
    assert first.file_size == len(content)


def test_full_digest_is_opt_in_and_matches_sha256(tmp_path):
    path = tmp_path / "movie.bin"
    content = b"movie-content" * 1000
    path.write_bytes(content)
    sampled = fingerprint_file(path)
    full = fingerprint_file(path, include_full_sha256=True)
    assert sampled.full_sha256 is None
    assert full.full_sha256 == hashlib.sha256(content).hexdigest()


def test_sampled_digest_changes_when_sampled_bytes_change(tmp_path):
    path = tmp_path / "movie.bin"
    path.write_bytes(b"A" * (SAMPLE_BLOCK_SIZE * 4))
    before = fingerprint_file(path)
    with path.open("r+b") as handle:
        handle.seek(0)
        handle.write(b"B")
    after = fingerprint_file(path)
    assert before.sampled_sha256 != after.sampled_sha256


def test_canonical_json_sorts_keys_but_preserves_array_order():
    assert canonical_json_bytes({"b": 2, "a": 1}) == b'{"a":1,"b":2}'
    assert semantic_sha256("frame-set:v1", [1, 2]) != semantic_sha256("frame-set:v1", [2, 1])


def test_semantic_hash_uses_domain_separation():
    assert semantic_sha256("frame-set:v1", {"x": 1}) != semantic_sha256("handoff:v1", {"x": 1})


def test_canonical_json_rejects_nan_and_non_json_values():
    with pytest.raises(ValueError):
        canonical_json_bytes({"value": float("nan")})
    with pytest.raises(ValueError):
        canonical_json_bytes({"value": object()})


def test_semantic_hash_rejects_invalid_domain():
    with pytest.raises(ValueError):
        semantic_sha256("", {"x": 1})
