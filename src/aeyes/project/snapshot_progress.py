"""Progress responses for explicit snapshot regeneration."""

import json
import sqlite3
from functools import cache
from importlib.resources import files
from subprocess import SubprocessError

from .progress import NativeOperationCancelled

PROGRESS_TYPE = "application/x-ndjson"


@cache
def snapshot_progress_script():
    return files("aeyes.project").joinpath("snapshot_progress.js").read_text(encoding="utf-8")


def snapshot_response(handler, action, update):
    """Stream view updates for browsers and keep the existing JSON response for API callers."""
    if action != "regenerate" or handler.headers.get("Accept") != PROGRESS_TYPE:
        return update(None)

    connected = True
    handler.close_connection = True
    try:
        handler.send_response(200)
        handler.send_header("Content-Type", PROGRESS_TYPE)
        handler.send_header("Cache-Control", "no-store")
        handler.send_header("X-Content-Type-Options", "nosniff")
        handler.send_header("Connection", "close")
        handler.end_headers()
    except ConnectionError:
        connected = False

    def send(event):
        nonlocal connected
        if connected:
            try:
                handler.wfile.write(json.dumps(event).encode("utf-8") + b"\n")
                handler.wfile.flush()
            except ConnectionError:
                # Finish the explicitly requested work even if the viewer navigates away.
                connected = False

    try:
        result = update(send)
    except NativeOperationCancelled:
        send({"type": "stopped"})
    except (KeyError, ValueError, TypeError, OSError, RuntimeError, sqlite3.Error, SubprocessError) as exc:
        send({"type": "error", "message": str(exc)})
    else:
        send({"type": "done", **result})
    return None
