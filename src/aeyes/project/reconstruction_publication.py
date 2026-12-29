"""Explicit no-replace publication of a verified Pass 2 export. No registration."""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import stat
import sys
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from pathlib import Path
from typing import BinaryIO

from .hashing import canonical_json_bytes
from .operations import OperationConflictError, OperationLease, advance_reconstruction_checkpoint
from .reconstruction_dispatch import ReconstructionContext, _dispatch_in_transaction
from .reconstruction_evidence import file_pin, origin_pin, validated_inputs
from .reconstruction_staging import (
    MAX_EXPORT_BYTES,
    VerifiedCheckpoint,
    _active,
    _transaction,
)
from .staging_files import _Directory, pinned_root


@contextmanager
def _diagnostics(lease: OperationLease, name: str) -> Iterator[None]:
    try:
        yield
    except BaseException as error:
        error.add_note(
            f"Operation {lease.operation_id} attempted publication of exports/pass2/{name}. "
            "Inspect the checkpoint, staging and destination before explicit recovery. "
            "An existing destination may belong to another writer."
        )
        raise


def _candidate(attempt: _Directory) -> BinaryIO:
    if os.name == "nt":
        from .windows_staging import publication_candidate

        return publication_candidate(attempt.path)
    if not sys.platform.startswith("linux") or not hasattr(os, "O_TMPFILE"):
        raise OSError("atomic publication is unavailable on this platform")
    # Keep this inode anonymous until linkat. No named source can be substituted.
    fd = os.open(".", os.O_RDWR | os.O_TMPFILE, 0o600, dir_fd=attempt.fd)
    return os.fdopen(fd, "w+b")


def _install(candidate: BinaryIO, target: _Directory, name: str) -> None:
    if os.name == "nt":
        from .windows_staging import rename_exclusive

        rename_exclusive(candidate, target.path / name)
    else:
        # dst_dir_fd forces linkat with AT_SYMLINK_FOLLOW for the procfs descriptor.
        # The kernel rejects an occupied name and cross-mount links atomically.
        os.link(
            f"/proc/self/fd/{candidate.fileno()}", name,
            dst_dir_fd=target.fd, follow_symlinks=True,
        )
        os.fsync(target.fd)


def _reopen(target: _Directory, name: str, *, publishing: bool = True) -> BinaryIO:
    if os.name == "nt" and publishing:
        from .windows_staging import reopen_published

        return reopen_published(target.path / name)
    return target.open_read(name)


def _verify(
    handle: BinaryIO, identity: os.stat_result, length: int, digest: str, *, links: int = 1,
) -> bytes:
    info = os.fstat(handle.fileno())
    if (
        not stat.S_ISREG(info.st_mode) or not info.st_ino
        or not os.path.samestat(info, identity) or info.st_nlink != links
        or info.st_size != length
    ):
        raise ValueError("publication file identity, link count or size mismatch")
    handle.seek(0)
    data = handle.read(length + 1)
    if len(data) != length or hashlib.sha256(data).hexdigest() != digest:
        raise ValueError("publication digest mismatch")
    return data


def publish_verified_sidecar(target: Path, payload: bytes, digest: str) -> None:
    """Publish deterministic bytes to a user-selected path using pinned handles."""
    with pinned_root(target.parent) as tree, ExitStack() as handles:
        directory = tree.root
        if os.name == "nt":
            from .backup import _staging_directory

            staging = handles.enter_context(_staging_directory(target.parent))
            directory = _Directory(staging, None)
        candidate = handles.enter_context(_candidate(directory))
        if candidate.write(payload) != len(payload):
            raise OSError("short publication write")
        candidate.flush()
        os.fsync(candidate.fileno())
        identity = os.fstat(candidate.fileno())
        _verify(candidate, identity, len(payload), digest, links=1 if os.name == "nt" else 0)
        tree.check()
        _install(candidate, tree.root, target.name)
        tree.check()
        tree.root.check_file(identity, target.name)
        published = handles.enter_context(_reopen(tree.root, target.name))
        _verify(published, identity, len(payload), digest)


class PublishedCheckpoint(dict[str, object]):
    """The persisted envelope plus live identities for explicit registration."""

    def __init__(
        self, state: dict[str, object], context: ReconstructionContext,
        directories: tuple[tuple[Path, int, int], ...], file: os.stat_result,
        configuration_json: str,
    ):
        super().__init__(state)
        self.snapshot = canonical_json_bytes(state)
        self.context = context
        self.directories = directories
        self.file = file
        self.configuration_json = configuration_json


def publish_reconstruction(
    connection: sqlite3.Connection,
    lease: OperationLease,
    verified: VerifiedCheckpoint,
    *,
    asset_root: str | Path,
) -> PublishedCheckpoint:
    """Install exactly once using the live result from stage_reconstruction.

    A checkpoint loaded after a restart lacks the original filesystem identities.
    Leave such attempts, collisions and partial failures for explicit recovery.
    """
    if not isinstance(verified, VerifiedCheckpoint):
        raise TypeError("publication requires the original staging result")
    state = json.loads(verified.snapshot)
    if state != verified or state["phase"] != "verified":
        raise OperationConflictError("verified checkpoint changed")
    length, digest = state["byte_length"], state["sha256"]
    if type(length) is not int or not 0 < length <= MAX_EXPORT_BYTES:
        raise ValueError("invalid verified output size")

    # Close handles only after COMMIT or ROLLBACK, including on a failed COMMIT.
    with ExitStack() as handles, _transaction(connection):
        project, original_id, _ = _active(connection, lease, state)
        output_id = state["output_artifact_id"]
        name = f"{output_id}.json"
        tree = handles.enter_context(pinned_root(asset_root))
        attempt_number = int(state["staging_path"].split("/")[2])
        attempt = tree.attempt(lease.operation_id, attempt_number, create=False)
        if tree.identity() != verified.directories:
            raise ValueError("staging directory identity changed")
        attempt.check_file(verified.file)
        source = handles.enter_context(attempt.payload(create=False))

        def guard() -> None:
            tree.check()
            attempt.check_file(verified.file)
            _active(connection, lease, state)

        def check_source() -> bytes:
            data = _verify(source, verified.file, length, digest)
            current = os.fstat(source.fileno())
            if (current.st_mtime_ns, current.st_ctime_ns) != (
                verified.file.st_mtime_ns, verified.file.st_ctime_ns
            ):
                raise ValueError("staging file changed since verification")
            return data

        data = check_source()
        if state["schema_version"] == 2:
            context, configuration = validated_inputs(connection, project, state)
            if state["origin_pin"] != origin_pin(
                connection, lease.operation_id, state, context, configuration, tree
            ) or state["stage_pin"] != file_pin(state, tree.identity(), verified.file, digest):
                raise ValueError("publication evidence changed")
        # Recompute from the pinned DB records under the same writer lock as
        # the checkpoint. Only the verified file supplies bytes for publication.
        output = _dispatch_in_transaction(
            connection, project, state["recipe_id"], original_id,
            asset_root=tree.root.path, before_generation=guard,
        )
        if output.context != verified.context or output.payload != data:
            raise ValueError("reconstruction inputs changed after verification")
        guard()
        target = tree.exports()
        if verified.file.st_dev != target.path.lstat().st_dev:
            raise OSError("publication requires the same filesystem")
        candidate = handles.enter_context(_candidate(attempt))
        if candidate.write(data) != length:
            raise OSError("short publication write")
        candidate.flush()
        os.fsync(candidate.fileno())
        identity = os.fstat(candidate.fileno())
        _verify(candidate, identity, length, digest, links=1 if os.name == "nt" else 0)
        check_source()
        guard()
        handles.enter_context(_diagnostics(lease, name))
        _install(candidate, target, name)

        tree.check()
        target.check_file(identity, name)
        published = handles.enter_context(_reopen(target, name))
        _verify(published, identity, length, digest)
        check_source()
        guard()
        target.check_file(identity, name)
        result = dict(state, phase="published")
        if state["schema_version"] == 2:
            result["publication_pin"] = file_pin(
                state, tree.export_identity(), os.fstat(published.fileno()), digest, published=True
            )
        advance_reconstruction_checkpoint(
            connection, lease.operation_id, lease.worker_id, state, result,
        )
        # The CAS remains uncommitted. Catch changes during the database write
        # while a rollback can still preserve the verified checkpoint.
        _verify(published, identity, length, digest)
        tree.check()
        target.check_file(identity, name)
        _active(connection, lease, result)
        configuration = connection.execute(
            "SELECT configuration_json FROM reconstruction_recipe WHERE recipe_id=?",
            (state["recipe_id"],),
        ).fetchone()[0]
        return PublishedCheckpoint(
            result, output.context, tree.export_identity(), os.fstat(published.fileno()), configuration
        )
