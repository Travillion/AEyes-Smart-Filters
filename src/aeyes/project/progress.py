"""Phase timings for native project operations and the local dashboard."""

import logging
import subprocess
from contextlib import contextmanager
from contextvars import ContextVar
from time import monotonic

_LOG = logging.getLogger(__name__)
listener = ContextVar("project_progress_listener", default=None)
cancellation_signal = ContextVar("native_worker_cancel_signal", default=None)


class NativeOperationCancelled(RuntimeError):
    """A worker reached a safe stopping point after a cancellation request."""


def check_cancelled():
    signal = cancellation_signal.get()
    if signal is not None and signal.is_set():
        raise NativeOperationCancelled("Operation cancelled")


def run_cancellable(command, *, timeout=None, check=False, capture_output=False, **kwargs):
    """Run a child process, stopping and reaping it if the native worker cancels."""
    if cancellation_signal.get() is None:
        return subprocess.run(command, timeout=timeout, check=check, capture_output=capture_output, **kwargs)
    check_cancelled()
    if capture_output:
        kwargs.update(stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    deadline = monotonic() + timeout if timeout is not None else None
    with subprocess.Popen(command, **kwargs) as process:
        try:
            while True:
                check_cancelled()
                remaining = deadline - monotonic() if deadline is not None else 0.5
                if remaining <= 0:
                    raise subprocess.TimeoutExpired(command, timeout)
                try:
                    stdout, stderr = process.communicate(timeout=min(0.5, remaining))
                except subprocess.TimeoutExpired:
                    continue
                result = subprocess.CompletedProcess(command, process.returncode, stdout, stderr)
                if check:
                    result.check_returncode()
                return result
        except (KeyboardInterrupt, NativeOperationCancelled, subprocess.TimeoutExpired):
            if process.poll() is None:
                process.kill()
            process.communicate()
            raise


def phase_event(phase, **details):
    callback = listener.get()
    if callback is not None:
        callback({"phase": phase, **details})


@contextmanager
def timed_phase(phase, **details):
    started = monotonic()
    _LOG.info("%s started %s", phase, details)
    phase_event(phase, state="started", **details)

    def progress(**position):
        phase_event(phase, state="running", elapsed_seconds=monotonic() - started,
                    **details, **position)

    outcome = "completed"
    try:
        yield progress
    except BaseException:
        outcome = "failed"
        raise
    finally:
        elapsed = monotonic() - started
        _LOG.info("%s %s in %.3f s %s", phase, outcome, elapsed, details)
        phase_event(phase, state=outcome, elapsed_seconds=elapsed, **details)
