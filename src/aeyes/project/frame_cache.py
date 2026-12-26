"""Project-local JPEG cache keyed by source revision and exact JPEG digest."""

import logging
import os
import stat
from hashlib import file_digest, sha256
from tempfile import NamedTemporaryFile

from .paths import managed_asset_root
from .staging_files import pinned_root


def frame_locator(revision, digest):
    if (not isinstance(digest, str) or len(digest) != 64
            or any(character not in "0123456789abcdef" for character in digest)):
        raise ValueError("Invalid cached JPEG digest")
    return f"frames/{sha256(revision.encode()).hexdigest()}-{digest}.jpg"


def load_frame(root, revision, digest):
    if root is None:
        return None
    filename = frame_locator(revision, digest).split("/")[1]
    try:
        with pinned_root(root) as tree:
            frames = tree.child_for_read(tree.root, "frames")
            for name in (filename, "recovered-" + filename):
                try:
                    with frames.open_read(name) as handle:
                        data = handle.read()
                    tree.check()
                except OSError:
                    continue
                if sha256(data).hexdigest() == digest:
                    return data
    except (OSError, ValueError):
        pass
    return None


def save_frame(root, revision, data):
    if root is None:
        return
    digest = sha256(data).hexdigest()
    if load_frame(root, revision, digest) is not None:
        return
    if not root.exists():
        root.mkdir(exist_ok=True)
    filename = frame_locator(revision, digest).split("/")[1]
    with pinned_root(root) as tree:
        frames = tree.shared_child(tree.root, "frames")
        with NamedTemporaryFile(dir=frames.path, prefix=".jpeg-", delete=False) as temporary:
            temporary.write(data)
        try:
            tree.check()
            for name in (filename, "recovered-" + filename):
                try:
                    if frames.fd is None:
                        os.link(temporary.name, frames.path / name)
                    else:
                        os.link(os.path.basename(temporary.name), name, src_dir_fd=frames.fd,
                                dst_dir_fd=frames.fd, follow_symlinks=False)
                    break
                except FileExistsError:
                    if load_frame(root, revision, digest) is not None:
                        break
        finally:
            if frames.fd is None:
                os.unlink(temporary.name)
            else:
                os.unlink(os.path.basename(temporary.name), dir_fd=frames.fd)


def store_acquired_frame(db, revision, data):
    remember_frame(managed_asset_root(db), revision, data)


def remember_frame(root, revision, data):
    """Cache optional regenerated pixels without making availability authoritative."""
    try:
        save_frame(root, revision, data)
    except (OSError, ValueError) as exc:
        logging.getLogger(__name__).warning("Regenerated JPEG could not be cached: %s", exc)


def delete_frame(root, namespace, digest):
    """Delete a verified, uniquely linked display JPEG from the pinned assets directory."""
    filename = frame_locator(namespace, digest).split("/")[1]
    try:
        with pinned_root(root) as tree:
            frames = tree.child_for_read(tree.root, "frames")
            for name in (filename, "recovered-" + filename):
                delete_snapshot_file(tree, frames, name, digest)
    except FileNotFoundError:
        pass


def delete_snapshot_file(tree, frames, name, digest):
    """Delete one verified JPEG from a pinned directory and return its byte size."""
    try:
        if frames.fd is None:
            from .windows_staging import open_cleanup_payload

            handle = open_cleanup_payload(frames.path, name)
        else:
            handle = frames.open_read(name)
    except FileNotFoundError:
        return None
    with handle:
        info = os.fstat(handle.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                or file_digest(handle, 'sha256').hexdigest() != digest):
            raise ValueError("Snapshot file differs from the registered display copy")
        frames.check_file(info, name)
        tree.check()
        if frames.fd is None:
            from .windows_staging import delete_payload

            delete_payload(handle)
        else:
            os.unlink(name, dir_fd=frames.fd)
    return info.st_size
