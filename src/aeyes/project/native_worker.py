"""Exclusive ownership and live progress for native workflow execution."""

import errno
import os
import stat
from contextlib import contextmanager
from functools import wraps
from hashlib import sha256
from inspect import signature
from pathlib import Path
from threading import Event, Lock
from time import monotonic

from .operations import OperationConflictError
from .progress import cancellation_signal, listener

_running = {}
_lock = Lock()

def _identity(db, operation_id):
    filename = db.execute("PRAGMA database_list").fetchone()[2]
    path = Path(filename).resolve() if filename else None
    return (path if path else id(db), operation_id), path


def worker_lock_directory(path):
    return path.with_name(f".{path.name}-workers")


def _lock_path(path, operation_id):
    digest = sha256(operation_id.encode()).hexdigest()
    return worker_lock_directory(path) / f"{digest}.lock"


@contextmanager
def _exclusive(path, *, create):
    flags = os.O_RDWR | getattr(os, "O_NOFOLLOW", 0)
    if create:
        flags |= os.O_CREAT
    try:
        fd = os.open(path, flags, 0o600)
    except FileNotFoundError:
        if create:
            raise
        yield False
        return
    try:
        named = path.lstat()
        if (not stat.S_ISREG(named.st_mode)
                or getattr(named, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
                or not os.path.samestat(named, os.fstat(fd))):
            raise ValueError("Unsafe worker lock file")
        try:
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            if exc.errno not in (errno.EACCES, errno.EAGAIN):
                raise
            yield False
        else:
            yield True
    finally:
        os.close(fd)


def worker_status(db, operation_id, stored_status):
    """Determine whether a running checkpoint still has a live owner."""
    key, path = _identity(db, operation_id)
    with _lock:
        worker = _running.get(key)
        if worker is not None:
            signal, state, _ = worker
            progress = state.copy()
            if "phase_started" in progress:
                progress["elapsed_seconds"] = monotonic() - progress.pop("phase_started")
            return "running", dict(progress, cancellation_requested=signal.is_set())
    if stored_status in {"pending", "queued", "running", "interrupted"} and path is not None:
        lock_path = _lock_path(path, operation_id)
        if lock_path.exists():
            with _exclusive(lock_path, create=False) as available:
                if not available and lock_path.exists():
                    return "running", {}
    if stored_status == "running":
        return "interrupted", {}
    return stored_status, {}


def request_cancellation(db, operation_id, *, request_id=None):
    key, _ = _identity(db, operation_id)
    with _lock:
        worker = _running.get(key)
        if worker is None or worker[2] != request_id:
            raise OperationConflictError("This application has no active worker for the operation")
        worker[0].set()


@contextmanager
def native_operation_lock(db, operation_id, *, request_id=None):
    """Reserve an operation across dashboard servers and local processes."""
    key, path = _identity(db, operation_id)
    with _lock:
        if key in _running:
            raise OperationConflictError("This operation is already running")
        worker = Event(), {}, request_id
        _running[key] = worker
    try:
        if path is None:
            yield worker
            return
        lock_path = _lock_path(path, operation_id)
        lock_path.parent.mkdir(mode=0o700, exist_ok=True)
        from .staging_files import pinned_root

        with pinned_root(lock_path.parent), _exclusive(lock_path, create=True) as available:
            if not available:
                raise OperationConflictError("This operation is already running")
            yield worker
    finally:
        with _lock:
            del _running[key]


def native_worker(identity_name, *, request_name=None):
    """Fence all entry points, including CLI and distinct review servers."""
    def decorate(execute):
        parameters = signature(execute)

        @wraps(execute)
        def owned(db, *args, **kwargs):
            arguments = parameters.bind(db, *args, **kwargs).arguments
            operation_id = arguments[identity_name]
            with native_operation_lock(db, operation_id, request_id=arguments.get(request_name)) as worker:
                return _execute(execute, db, args, kwargs, worker)
        return owned
    return decorate


def _execute(execute, db, args, kwargs, worker):
    signal, state, _ = worker
    downstream = listener.get()

    def report(event):
        with _lock:
            if "remaining_windows" in event:
                state["remaining_windows"] = event["remaining_windows"]
            else:
                if event.get("state") == "started":
                    remaining = state.get("remaining_windows")
                    state.clear()
                    if remaining is not None:
                        state["remaining_windows"] = remaining
                    state["phase_started"] = monotonic()
                state.update(event)
                if event.get("state") in {"completed", "failed"}:
                    state.pop("phase_started", None)
        if downstream is not None:
            downstream(event)

    progress_token = listener.set(report)
    cancellation_token = cancellation_signal.set(signal)
    try:
        return execute(db, *args, **kwargs)
    finally:
        cancellation_signal.reset(cancellation_token)
        listener.reset(progress_token)
