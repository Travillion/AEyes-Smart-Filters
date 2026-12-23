"""Phase timings for native project operations and the local dashboard."""

import logging
from contextlib import contextmanager
from contextvars import ContextVar
from time import monotonic

_LOG = logging.getLogger(__name__)
listener = ContextVar("project_progress_listener", default=None)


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
