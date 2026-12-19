"""Canonical, versioned semantic hashing helpers."""
from __future__ import annotations

import hashlib
import json
from typing import Any


def canonical_json_bytes(value: Any) -> bytes:
    """Serialize JSON-compatible semantic data deterministically as UTF-8."""
    try:
        text = json.dumps(
            value,
            ensure_ascii=False,
            allow_nan=False,
            sort_keys=True,
            separators=(",", ":"),
        )
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Value is not valid canonical JSON data: {exc}") from exc
    return text.encode("utf-8")


def semantic_sha256(domain: str, value: Any) -> str:
    """Hash a semantic payload with a versioned domain separator."""
    if not domain or "\0" in domain or domain.strip() != domain:
        raise ValueError("domain must be a non-empty, trimmed string without NUL")
    prefix = f"aeyes:{domain}\0".encode("utf-8")
    return hashlib.sha256(prefix + canonical_json_bytes(value)).hexdigest()
