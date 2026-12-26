"""Pinned inspection and removal of registered project asset files."""

import os
import stat
from hashlib import file_digest


def file_identity(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def delete_asset_file(tree, directory, name, *, digest, expected=None):
    """Delete a checked asset through its pinned directory and return its byte size."""
    try:
        if directory.fd is None:
            from .windows_staging import open_cleanup_payload

            handle = open_cleanup_payload(directory.path, name)
        else:
            handle = directory.open_read(name)
    except FileNotFoundError:
        return None
    with handle:
        info = os.fstat(handle.fileno())
        before = file_identity(info)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or (expected is not None and before != expected):
            raise ValueError("Asset identity changed")
        if digest is not None and file_digest(handle, "sha256").hexdigest() != digest:
            raise ValueError("Asset differs from the registered copy")
        if file_identity(os.fstat(handle.fileno())) != before:
            raise ValueError("Asset changed during verification")
        directory.check_file(info, name)
        tree.check()
        if directory.fd is None:
            from .windows_staging import delete_payload

            delete_payload(handle)
        else:
            os.unlink(name, dir_fd=directory.fd)
    return info.st_size
