"""Exclusive, attempt-local staging. Never clean up or publish from this module."""
from __future__ import annotations

import os
import stat
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from pathlib import Path
from typing import BinaryIO

from .operations import _safe_windows_path_component


class _Directory:
    def __init__(self, path: Path, fd: int | None):
        self.path = path
        self.fd = fd

    def payload(self, *, create: bool) -> BinaryIO:
        if os.name == "nt":
            from .windows_staging import open_payload

            return open_payload(self.path / "payload.tmp", create=create)
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL if create else os.O_RDONLY
        fd = os.open(
            "payload.tmp", flags | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600, dir_fd=self.fd
        )
        return os.fdopen(fd, "wb" if create else "rb")

    def open_read(self, name: str) -> BinaryIO:
        if not _safe_windows_path_component(name):
            raise ValueError("unsafe filename")
        if os.name == "nt":
            from .windows_staging import open_payload

            return open_payload(self.path / name, create=False)
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=self.fd)
        return os.fdopen(fd, "rb")

    def check_file(self, original: os.stat_result, name: str = "payload.tmp") -> os.stat_result:
        current = (self.path / name).lstat()
        if (
            not stat.S_ISREG(current.st_mode) or current.st_nlink != 1
            or getattr(current, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
            or not os.path.samestat(original, current)
        ):
            raise ValueError("payload identity changed")
        return current


class StagingTree:
    """Keep ancestors open and recheck the visible path before each checkpoint."""

    def __init__(self, stack: ExitStack):
        self._stack = stack
        self._inside_root = False
        self._chain: list[tuple[Path, os.stat_result]] = []

    def _open(
        self, path: Path, parent: _Directory | None, *, create: bool, shared: bool = False,
    ) -> _Directory:
        if os.name == "nt":
            from .windows_staging import pin_directory

            self._stack.enter_context(pin_directory(
                path, create=create, shared=shared, managed=self._inside_root
            ))
            fd = None
            info = path.lstat()
        else:
            parent_fd = parent.fd if parent else None
            name = path.name if parent else path.anchor
            if create:
                try:
                    os.mkdir(name, 0o700, dir_fd=parent_fd)
                except FileExistsError:
                    if not shared:
                        raise
            fd = os.open(name, os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent_fd)
            self._stack.callback(os.close, fd)
            info = os.fstat(fd)
            if self._inside_root:
                forbidden = 0o022 if shared and name != ".staging" else 0o077
                if info.st_uid != os.geteuid() or info.st_mode & forbidden:
                    raise ValueError("unsafe managed directory owner or permissions")
                if create:
                    os.fsync(parent_fd)
        if not info.st_ino or not stat.S_ISDIR(info.st_mode):
            raise ValueError("cannot establish staging directory identity")
        self._chain.append((path, info))
        return _Directory(path, fd)

    def shared_child(self, parent: _Directory, name: str) -> _Directory:
        if not _safe_windows_path_component(name):
            raise ValueError("unsafe directory component")
        return self._open(parent.path / name, parent, create=True, shared=True)

    def child_for_read(self, parent: _Directory, part: str) -> _Directory:
        if not _safe_windows_path_component(part):
            raise ValueError("unsafe directory component")
        return self._open(parent.path / part, parent, create=False, shared=True)

    def check(self) -> None:
        for path, original in self._chain:
            current = path.lstat()
            if (
                getattr(current, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
                or not os.path.samestat(original, current)
            ):
                raise ValueError("staging directory identity changed")

    def identity(self) -> tuple[tuple[Path, int, int], ...]:
        return tuple((path, info.st_dev, info.st_ino) for path, info in self._chain)

    def export_identity(self) -> tuple[tuple[Path, int, int], ...]:
        """Record only the destination chain, independently of staging retention."""
        destination = self.root.path / "exports" / "pass2"
        return tuple(entry for entry in self.identity() if destination.is_relative_to(entry[0]))

    def exports(self, *, create: bool = True) -> _Directory:
        directory = self.root
        for name in ("exports", "pass2"):
            self.check()
            directory = self._open(directory.path / name, directory, create=create, shared=True)
        self.check()
        return directory

    def require_absent(self, *parts: str) -> None:
        """Read-only collision check. Never authorize a later nonexclusive create."""
        directory = self.root
        for name in parts[:-1]:
            self.check()
            try:
                directory = self._open(directory.path / name, directory, create=False, shared=True)
            except FileNotFoundError:
                self.check()
                return
        self.check()
        try:
            (directory.path / parts[-1]).lstat()
        except FileNotFoundError:
            self.check()
            return
        raise FileExistsError("recovery requires an unoccupied path")

    def operation(self, operation_id: str, *, create: bool) -> _Directory:
        self.check()
        directory = self.root
        for name in (".staging", operation_id):
            if not _safe_windows_path_component(name) or "/" in name:
                raise ValueError("unsafe staging component")
            self.check()
            directory = self._open(
                directory.path / name, directory, create=create, shared=name == ".staging"
            )
        self.check()
        return directory

    def attempt(self, operation_id: str, attempt: int, *, create: bool) -> _Directory:
        directory = self.operation(operation_id, create=create)
        return self.attempt_directory(directory, attempt, create=create)

    def attempt_directory(self, operation: _Directory, attempt: int, *, create: bool) -> _Directory:
        if type(attempt) is not int or attempt < 1:
            raise ValueError("unsafe staging attempt")
        self.check()
        directory = self._open(operation.path / str(attempt), operation, create=create)
        self.check()
        return directory


@contextmanager
def pinned_root(asset_root: str | Path) -> Iterator[StagingTree]:
    if not isinstance(asset_root, (str, Path)) or not str(asset_root).strip():
        raise ValueError("an existing asset root is required")
    path = Path(asset_root)
    if ".." in path.parts or (os.name == "nt" and (
        path.drive.startswith("\\\\") or (path.drive and not path.is_absolute())
    )):
        raise ValueError("unsafe asset root")
    path = path.absolute()
    if not path.name or (os.name == "nt" and any(
        not _safe_windows_path_component(part) for part in path.parts[1:]
    )):
        raise ValueError("unsafe asset root")
    with ExitStack() as stack:
        tree = StagingTree(stack)
        parent = None
        for component in (*reversed(path.parents), path):
            parent = tree._open(component, parent, create=False)
        tree.root = parent
        tree._inside_root = True
        tree.check()
        yield tree
