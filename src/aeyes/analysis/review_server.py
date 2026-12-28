from __future__ import annotations

import argparse
import json
import logging
import mimetypes
import queue
import secrets
import threading
import time
import webbrowser
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import files
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlparse

from aeyes.analysis.review import (
    ReviewDataError,
    ReviewOutcome,
    clear_review_decision,
    load_review_decisions,
    load_review_session,
    rebuild_review_evidence,
    save_review_decision,
)
from aeyes.analysis.review_v3 import (
    rebuild_review_evidence_v3,
    rebuild_review_evidence_v3_batch,
)
from aeyes.analysis.taxonomy import normalize_category
from aeyes.project.snapshot_progress import snapshot_progress_script, snapshot_response

LOGGER = logging.getLogger(__name__)
MAX_BODY = 64 * 1024
EVIDENCE_BATCH_SIZE = 12
IMAGE_TYPES = {"image/jpeg", "image/png", "image/webp", "image/gif"}


def _default(value):
    if isinstance(value, Decimal):
        return format(value, "f")
    raise TypeError(type(value).__name__)


class _V3EvidenceManager:
    """Manage v3 review evidence; reconstruction occurs only after explicit user action."""

    def __init__(self, session, *, decoder=None):
        self._session = session
        self._decoder_options = {"decoder": decoder} if decoder is not None else {}
        self._lock = threading.RLock()
        self._work_lock = threading.Lock()
        self._queue = queue.Queue()
        self._generation = 0
        self._pending = {}
        self._building = set()
        self._failed = {}
        self._worker_state = "idle"
        self._current_batch = None
        self._current_timestamp = None
        self._last_progress_at = time.monotonic()
        self._last_error = None
        self._thread = threading.Thread(target=self._worker, daemon=True)
        self._thread.start()
        self.update_session(session)

    @staticmethod
    def _path(item):
        return item.evidence_path.resolve()

    @staticmethod
    def _eligible_items(session):
        decisions = load_review_decisions(session)
        return tuple(
            item
            for item in session.items
            if decisions.get(item.observation_id) is None
            or decisions[item.observation_id].outcome != ReviewOutcome.REJECT
        )

    def update_session(self, session):
        """Refresh review data without implicitly rebuilding missing evidence."""
        with self._lock:
            self._session = session

    def _enqueue(self, items, *, generation, retry_failed):
        queued = 0
        with self._lock:
            if generation != self._generation:
                return 0
            for item in items:
                path = self._path(item)
                if path.is_file() or path in self._pending or path in self._building:
                    continue
                if path in self._failed and not retry_failed:
                    continue
                if retry_failed:
                    self._failed.pop(path, None)
                self._pending[path] = item.observation_id
                self._queue.put((generation, path, item.observation_id))
                queued += 1
        return queued

    def build_all(self, *, qualifying_only=False):
        with self._lock:
            session = self._session
            generation = self._generation
        return self._enqueue(
            (item for item in self._eligible_items(session) if not qualifying_only or item.status == "qualifying"),
            generation=generation,
            retry_failed=True,
        )

    def build_group(self, observation_ids):
        """Queue missing snapshots for the selected review group."""
        with self._lock:
            session = self._session
            generation = self._generation
        known_ids = {item.observation_id for item in session.items}
        requested = set(observation_ids)
        if not requested or not requested <= known_ids:
            raise ReviewDataError("The selected group contains unknown or missing observations.")
        items = tuple(
            item for item in self._eligible_items(session) if item.observation_id in requested
        )
        return self._enqueue(items, generation=generation, retry_failed=True)

    def delete_group(self, observation_ids):
        """Delete group snapshots unless any observation outside the group shares them."""
        requested = set(observation_ids)
        with self._work_lock:
            with self._lock:
                session = self._session
                known_ids = {item.observation_id for item in session.items}
                if not requested or not requested <= known_ids:
                    raise ReviewDataError(
                        "The selected group contains unknown or missing observations."
                    )
                pending_paths = set(self._pending)
                pending_items = tuple(
                    item for item in session.items if self._path(item) in pending_paths
                )
                self._generation += 1
                generation = self._generation
                self._pending.clear()
            while True:
                try:
                    self._queue.get_nowait()
                    self._queue.task_done()
                except queue.Empty:
                    break

            by_path = {}
            for item in session.items:
                by_path.setdefault(self._path(item), []).append(item)
            group_paths = {
                self._path(item) for item in session.items if item.observation_id in requested
            }
            evidence_root = (session.run_directory / "review" / "evidence").resolve()
            deleted = 0
            preserved = 0
            deleted_ids = []
            excluded_paths = set()
            for path in group_paths:
                references = by_path[path]
                if path.parent != evidence_root or path.suffix.lower() != ".png":
                    continue
                if any(item.observation_id not in requested for item in references):
                    if path.is_file():
                        preserved += 1
                    continue
                excluded_paths.add(path)
                try:
                    if path.is_file():
                        path.unlink()
                        deleted += 1
                        deleted_ids.extend(item.observation_id for item in references)
                except OSError:
                    LOGGER.exception("Unable to delete group review evidence snapshot %s", path)
                    raise

            with self._lock:
                self._failed = {
                    path: error for path, error in self._failed.items() if path not in group_paths
                }
                # Preserve only work that was already explicitly queued by the
                # user; do not enqueue any other missing evidence after deletion.
                self._enqueue(
                    tuple(item for item in pending_items if self._path(item) not in excluded_paths),
                    generation=generation,
                    retry_failed=False,
                )
            return {
                "deleted": deleted,
                "deleted_observation_ids": deleted_ids,
                "preserved": preserved,
            }

    def delete_all(self):
        """Delete only snapshots whose every finding has been rejected.

        A snapshot is shared evidence, not owned by an individual category group.
        Unreviewed and kept findings both retain their shared image.
        """
        with self._work_lock:
            with self._lock:
                self._generation += 1
                self._pending.clear()
                session = self._session
            while True:
                try:
                    self._queue.get_nowait()
                    self._queue.task_done()
                except queue.Empty:
                    break

            decisions = load_review_decisions(session)
            by_path = {}
            for item in session.items:
                by_path.setdefault(self._path(item), []).append(item)

            evidence_root = (session.run_directory / "review" / "evidence").resolve()
            deleted = 0
            deleted_observation_ids = []
            preserved = 0
            for path, items in by_path.items():
                if path.parent != evidence_root or path.suffix.lower() != ".png":
                    continue
                # Pending/unreviewed findings are retained just like explicit keeps.
                if any(
                    decisions.get(item.observation_id) is None
                    or decisions[item.observation_id].outcome != ReviewOutcome.REJECT
                    for item in items
                ):
                    if path.is_file():
                        preserved += 1
                    continue
                try:
                    if path.is_file():
                        path.unlink()
                        deleted += 1
                        deleted_observation_ids.extend(item.observation_id for item in items)
                except OSError:
                    LOGGER.exception("Unable to delete review evidence snapshot %s", path)
                    raise
            with self._lock:
                self._failed.clear()
            return {
                "deleted": deleted,
                "deleted_observation_ids": deleted_observation_ids,
                "preserved": preserved,
            }

    def rebuild(self, observation_id):
        with self._work_lock:
            with self._lock:
                session = self._session
            path = rebuild_review_evidence_v3(session, observation_id, **self._decoder_options)
            with self._lock:
                self._failed.pop(path.resolve(), None)
                self._pending.pop(path.resolve(), None)
            return path

    def status(self):
        with self._lock:
            session = self._session
            eligible_items = self._eligible_items(session)
            eligible_paths = {self._path(item) for item in eligible_items}
            all_paths = {self._path(item) for item in session.items}
            ready = sum(path.is_file() for path in eligible_paths)
            return {
                "enabled": True,
                "total": len(eligible_paths),
                "ready": ready,
                "completed": ready,
                "pending": len(self._pending.keys() & eligible_paths),
                "building": len(self._building & eligible_paths),
                "failed": len(self._failed.keys() & eligible_paths),
                "not_needed": len(all_paths - eligible_paths),
                "worker_alive": self._thread.is_alive(),
                "worker_state": self._worker_state,
                "current_batch": self._current_batch,
                "current_timestamp": self._current_timestamp,
                "last_progress_seconds_ago": round(time.monotonic() - self._last_progress_at, 1),
                "last_error": self._last_error,
            }

    def _worker(self):
        while True:
            first_task = self._queue.get()
            if first_task is None:
                self._queue.task_done()
                with self._lock:
                    self._worker_state = "stopped"
                    self._current_batch = None
                    self._current_timestamp = None
                return
            tasks = [first_task]
            try:
                with self._lock:
                    self._worker_state = "waiting"
                    self._last_progress_at = time.monotonic()
                with self._work_lock:
                    with self._lock:
                        if first_task[0] != self._generation:
                            self._pending.pop(first_task[1], None)
                            self._worker_state = "idle"
                            self._current_batch = None
                            continue
                        while len(tasks) < EVIDENCE_BATCH_SIZE:
                            try:
                                tasks.append(self._queue.get_nowait())
                            except queue.Empty:
                                break

                        active = []
                        session = self._session
                        eligible_paths = {
                            self._path(item) for item in self._eligible_items(session)
                        }
                        for generation, path, observation_id in tasks:
                            self._pending.pop(path, None)
                            if (
                                generation != self._generation
                                or path.is_file()
                                or path not in eligible_paths
                            ):
                                self._failed.pop(path, None)
                                continue
                            self._building.add(path)
                            active.append((path, observation_id))

                    if active:
                        active_items = {item.observation_id: item for item in session.items}
                        batch_total = len(
                            {active_items[observation_id].timestamp for _, observation_id in active}
                        )
                        with self._lock:
                            self._worker_state = "building"
                            self._current_batch = {"completed": 0, "total": batch_total}
                            self._current_timestamp = None
                            self._last_progress_at = time.monotonic()
                            self._last_error = None

                        def report_progress(timestamp, completed, total):
                            with self._lock:
                                self._current_timestamp = format(timestamp, "f")
                                self._current_batch = {"completed": completed, "total": total}
                                self._last_progress_at = time.monotonic()

                        try:
                            rebuild_review_evidence_v3_batch(
                                session,
                                tuple(observation_id for _, observation_id in active),
                                progress_callback=report_progress,
                                **self._decoder_options,
                            )
                        # Keep the worker alive for unexpected third-party decoder errors.
                        except Exception as exc:  # noqa: BLE001
                            with self._lock:
                                for path, _ in active:
                                    if path.is_file():
                                        self._failed.pop(path, None)
                                    else:
                                        self._failed[path] = str(exc)
                                self._last_error = str(exc)
                            LOGGER.warning(
                                "Unable to build batch of %s review snapshots: %s",
                                len(active),
                                exc,
                            )
                        else:
                            with self._lock:
                                for path, _ in active:
                                    self._failed.pop(path, None)
                        finally:
                            with self._lock:
                                for path, _ in active:
                                    self._building.discard(path)
                                self._worker_state = "idle"
                                self._current_batch = None
                                self._current_timestamp = None
                                self._last_progress_at = time.monotonic()
            finally:
                for _ in tasks:
                    self._queue.task_done()

    def close(self):
        # Stop after any in-flight extraction and discard work that has not started.
        with self._work_lock:
            with self._lock:
                self._generation += 1
                self._pending.clear()
                self._worker_state = "stopping"
            while True:
                try:
                    self._queue.get_nowait()
                    self._queue.task_done()
                except queue.Empty:
                    break
            self._queue.put(None)


def _group_items(items):
    """Group adjacent same-category findings with no missing analyzed target frames."""
    groups = []
    current = None
    for item in sorted(items, key=lambda value: Decimal(value["timestamp"])):
        decision = item.get("decision")
        if decision and decision.get("outcome") == ReviewOutcome.REJECT.value:
            if current is not None:
                groups.append(current)
                current = None
            continue

        category = item.get("category")
        sequence_index = item.get("frame_sequence_index")
        window_index = item.get("window_index")
        discontinuous = current is not None and (
            current["category"] != category
            or (
                sequence_index is not None
                and current["_last_sequence_index"] is not None
                and sequence_index > current["_last_sequence_index"] + 1
            )
            or (
                window_index is not None
                and current["_last_window_index"] is not None
                and window_index > current["_last_window_index"] + 1
            )
        )
        if current is None or discontinuous:
            if current is not None:
                groups.append(current)
            current = {
                "id": item["id"],
                "category": category,
                "start_timestamp": item["timestamp"],
                "end_timestamp": item["timestamp"],
                "item_ids": [],
                "_last_sequence_index": None,
                "_last_window_index": None,
            }
        current["end_timestamp"] = item["timestamp"]
        current["item_ids"].append(item["id"])
        if sequence_index is not None:
            current["_last_sequence_index"] = sequence_index
        if window_index is not None:
            current["_last_window_index"] = window_index

    if current is not None:
        groups.append(current)
    for group in groups:
        group["item_count"] = len(group["item_ids"])
        group.pop("_last_sequence_index")
        group.pop("_last_window_index")
    return groups


def _payload(session, decisions, evidence_manager=None):
    shared_categories = {}
    if hasattr(session, "completed_window_indices"):
        by_path = {}
        for candidate in session.items:
            if candidate.evidence_path is not None:
                by_path.setdefault(candidate.evidence_path.resolve(), []).append(candidate)
        for candidates in by_path.values():
            active = {
                candidate.category
                for candidate in candidates
                if decisions.get(candidate.observation_id) is None
                or decisions[candidate.observation_id].outcome != ReviewOutcome.REJECT
            }
            for candidate in candidates:
                shared_categories[candidate.observation_id] = sorted(active - {candidate.category})

    items = []
    for item in session.items:
        is_v3 = getattr(item, "frame_metadata", None) is not None
        obs = None if is_v3 else item.observation
        decision = decisions.get(item.observation_id)
        items.append(
            {
                "id": item.observation_id,
                "timestamp": format(item.timestamp, "f"),
                "status": item.status if is_v3 else obs.status.value,
                "category": item.category if is_v3 else obs.category,
                "subcategory": None if is_v3 else obs.subcategory,
                "reason": item.reason if is_v3 else obs.reason,
                "model_id": item.model_id if is_v3 else obs.model_id,
                "window_index": item.window_index if is_v3 else obs.source_window_index,
                "frame_index": item.frame_index if is_v3 else obs.source_frame_index,
                "frame_sequence_index": item.frame_sequence_index if is_v3 else None,
                "request_round": None if is_v3 else obs.request_round,
                "window_start": format(item.window_start, "f"),
                "window_end": format(item.window_end, "f"),
                "artifact_path": item.artifact_path,
                "has_evidence": bool(item.evidence_path and item.evidence_path.is_file()),
                "can_rebuild_evidence": item.evidence_path is not None,
                "shared_categories": shared_categories.get(item.observation_id, []),
                "decision": (
                    {
                        "outcome": decision.outcome.value,
                        "note": decision.note,
                        "corrected_category": decision.corrected_category,
                        "updated_at": decision.updated_at,
                    }
                    if decision
                    else None
                ),
            }
        )
    return {
        "run_id": session.run_id,
        "run_status": session.run_status,
        "movie_path": session.movie_path,
        "movie_duration": format(session.movie_duration, "f")
        if session.movie_duration is not None
        else None,
        "item_count": len(items),
        "completed_window_count": getattr(session, "completed_window_count", 0),
        "total_window_count": getattr(session, "total_window_count", 0),
        "evidence_management": (
            evidence_manager.status() if evidence_manager is not None else {"enabled": False}
        ),
        "items": items,
        "groups": _group_items(items),
    }


def _html(token):
    token_json = json.dumps(token)
    page = r"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>AEyes · Pass 1 Review</title>
<style>
:root{color-scheme:dark;--bg:#101318;--panel:#191f28;--panel2:#202936;--line:#303b49;--text:#edf2f7;--muted:#9ba9b9}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--text);font:14px/1.5 Segoe UI,system-ui,sans-serif}
header{padding:16px 22px;border-bottom:1px solid var(--line)}h1{font-size:18px;margin:0}header p{color:var(--muted);font-size:12px;margin:3px 0 0}
main{display:grid;grid-template-columns:minmax(280px,360px) 1fr;min-height:calc(100vh - 68px)}aside{border-right:1px solid var(--line);min-height:0}
.toolbar{padding:13px;border-bottom:1px solid var(--line)}.counts{display:flex;gap:8px;margin-bottom:10px;flex-wrap:wrap}
.pill,.tag{border:1px solid var(--line);border-radius:16px;padding:3px 8px;color:var(--muted);font-size:11px}
select,input,textarea{background:#111720;border:1px solid var(--line);border-radius:7px;color:var(--text);padding:9px;font:inherit}select{width:100%}
.filters{display:grid;grid-template-columns:1fr 1fr;gap:7px;margin-top:7px}#items{overflow:auto;max-height:calc(100vh - 200px)}
.item{padding:11px 13px;border-bottom:1px solid var(--line);cursor:pointer;border-left:3px solid transparent}.item:hover{background:var(--panel)}.item.active{background:var(--panel2);border-left-color:#78aef7}
.itemtop{display:flex;justify-content:space-between;gap:8px}.time{font-weight:650;font-variant-numeric:tabular-nums}.meta,.reason{font-size:12px;color:var(--muted);margin-top:4px}.reason{color:#c6d0dc}.group-count{font-size:11px;color:var(--muted);margin-top:5px}.snapshot-controls{display:flex;flex-wrap:wrap;align-items:center;gap:7px;margin-top:14px}.snapshot-controls button{padding:7px 11px}.snapshot-controls .snapshot-toggle{margin-top:0}.snapshot-controls .spacer{flex:1}.frame-overview{margin:14px 0 16px;border:1px solid var(--line);border-radius:8px;overflow-y:auto;overflow-x:hidden;max-height:42vh}.frame-overview h3{font-size:14px;margin:0;padding:11px 13px;background:var(--panel);position:sticky;top:0;z-index:1}.frame-row{display:block;width:100%;text-align:left;border:0;border-top:1px solid var(--line);border-radius:0;background:transparent;padding:10px 13px;font-weight:400}.frame-row:hover,.frame-row.active{background:var(--panel2)}.frame-heading{display:flex;justify-content:space-between;gap:10px;font-size:12px}.frame-reason{white-space:pre-wrap;overflow-wrap:anywhere;color:#d1dae5;font-size:12px;margin-top:5px}.group-thumb{display:block;max-width:100%;max-height:180px;object-fit:contain;margin:9px auto 2px;border-radius:5px}.group-evidence-actions{padding:8px 10px;flex-wrap:wrap;background:var(--panel);border-bottom:1px solid var(--line)}.group-evidence-actions button{font-size:11px;padding:6px 8px}.group-actions{padding:10px 0 0;color:var(--muted);font-size:11px}
.tag.keep{color:#ffaaaa;background:#48292d}.tag.reject{color:#82dfb9;background:#173a30}
.detail{padding:22px;max-width:1100px;width:100%;margin:0 auto;align-self:start;min-width:0}.empty{padding:50px 15px;text-align:center;color:var(--muted)}
h2{font-size:21px;margin:0}.sub{color:var(--muted);font-size:12px}.snapshot-toggle{margin-top:14px}.bulk-actions{display:flex;gap:6px;flex-wrap:wrap;margin-top:12px}.bulk-actions button{font-size:11px;padding:6px 8px}.bulk-actions[hidden]{display:none}.bulk-status{font-size:11px;color:var(--muted);margin-top:7px}.thumb{display:block;max-width:100%;max-height:110px;object-fit:contain;margin:8px auto 2px;border-radius:5px}.shared-note{margin:0 0 12px;padding:9px 11px;border:1px solid #465b75;border-radius:7px;color:#c7d9ef;background:#172333;font-size:12px}.evidence{margin:10px 0 16px;background:#090c10;border:1px solid var(--line);border-radius:9px;min-height:170px;max-height:52vh;display:flex;flex-direction:column;align-items:center;justify-content:center;overflow:auto}.evidence[hidden]{display:none}.evidence img{max-width:100%;max-height:52vh;object-fit:contain}.evidence .shared-note{width:100%;flex:none}.missing{color:var(--muted);padding:38px;text-align:center}.decision-state{display:inline-flex;align-items:center;border:1px solid var(--line);border-radius:7px;padding:9px 12px;font-weight:700}.decision-state.keep{color:#ffaaaa;background:#48292d}.decision-state.reject{color:#82dfb9;background:#173a30}
.grid{display:grid;grid-template-columns:1fr 1fr;gap:10px}.field,.review{background:var(--panel);border:1px solid var(--line);border-radius:8px;padding:11px;min-width:0}.field.wide{grid-column:1/-1}.field label,.review label{display:block;color:var(--muted);font-size:11px;text-transform:uppercase;margin-bottom:4px}.field p{margin:0;white-space:pre-wrap;overflow-wrap:anywhere}
.review{margin-top:8px;padding:12px}.reviewgrid{margin-top:10px}.review h3{font-size:14px;margin:0 0 10px}.reviewgrid{display:grid;grid-template-columns:1fr 1fr;gap:10px}textarea{width:100%;min-height:70px;resize:vertical}
.actions{display:flex;gap:8px;flex-wrap:wrap;margin-top:10px;align-items:center}button{border:1px solid var(--line);background:#293545;color:var(--text);padding:9px 14px;border-radius:7px;font:inherit;font-weight:600;cursor:pointer}button.review-clear{background:#244d39;border-color:#397b5b}button.review-flag{background:#572d30;border-color:#a84e4e}button.reject{background:#512d32}button.clear{background:transparent}#status{font-size:12px;color:var(--muted);margin-left:auto}
@media(max-width:780px){main{grid-template-columns:1fr}aside{border-right:0;border-bottom:1px solid var(--line)}#items{max-height:32vh}.detail{padding:14px}.grid,.reviewgrid{grid-template-columns:1fr}.field.wide{grid-column:auto}}
.finding-thumbnail{position:relative}.finding-thumbnail>.individual-visibility{margin:3px 0 8px}.individual-visibility{font-size:11px;padding:4px 7px}
</style></head><body><header><h1>AEyes · Pass 1 Review</h1><p id="movie">Loading run…</p></header>
<main><aside><div class="toolbar"><div class="counts"><span class="pill" id="total">0 observations</span><span class="pill" id="progress">0 reviewed</span></div>
<select id="filter"><option value="all">All active groups</option><option value="unreviewed">Unreviewed</option><option value="keep">Flagged</option><option value="reject">Cleared</option></select>
<div class="filters"><select id="category"><option value="all">All categories</option></select><select id="statusfilter"><option value="all">All assessments</option><option>qualifying</option><option>suspicious</option></select></div><div class="bulk-actions"><button id="buildAll">Build all</button><label id="bulkDecoderSetting" hidden>Snapshot decoder <select id="bulkDecoder"><option value="d3d11va">Hardware (D3D11VA)</option><option value="software">Software</option></select></label><button id="deleteAll" class="reject">Delete all</button><button id="showAll">Show all</button><button id="hideAll">Hide all</button></div><div class="bulk-status" id="evidenceStatus"></div></div><div id="items"></div></aside>
<section class="detail" id="detail"><div class="empty">Select an observation to review.</div></section></main>
<script>
__SNAPSHOT_PROGRESS__
__REVIEW_SHORTCUTS__
const TOKEN=__TOKEN__;let data=null,selected=null,selectedGroup=null,pinnedGroup=null,decisionPending=false,showFrameSnapshot=true,showAllSnapshots=false,shownEvidenceGroups=new Set();const $=id=>document.getElementById(id);
const snapshotOverrides=new Map();
const isSnapshotVisible=(id,defaultValue)=>snapshotOverrides.get(id)??defaultValue;
const reviewStyle={keep:'review-flag',reject:'review-clear'};
const reviewLabel=decision=>decision?.outcome==='keep'?'Flagged':decision?'Cleared':'Unreviewed';
function setFindingSnapshotVisibility(id,visible){
 snapshotOverrides.set(id,visible);
 list();
 $('detail').querySelectorAll('[data-snapshot-observation]').forEach(node=>{
  if(node.dataset.snapshotObservation===id)node.syncSnapshotVisibility(visible);
 });
}
function snapshotVisibilityButton(id,visible){
 const button=document.createElement('button');button.type='button';
 button.className='individual-visibility';
 button.syncSnapshotLabel=open=>{
  visible=open;
  button.textContent=open?'Conceal':'Reveal';
  const label=button.textContent+' snapshot';
  button.setAttribute('aria-label',label+' for '+id);
  if(id===selected)shortcutHint(button,'V',label);
 };
 button.syncSnapshotLabel(visible);
 button.onclick=event=>{
  event.stopPropagation();
  setFindingSnapshotVisibility(id,!visible);
 };
 return button;
}
const time=s=>{let n=Number(s);if(!Number.isFinite(n))return s;let h=Math.floor(n/3600),m=Math.floor(n%3600/60),v=(n%60).toFixed(3);return [h,m,v].map((x,i)=>String(x).padStart(i===2?6:2,'0')).join(':')};
async function api(path,opt={}){let r=await fetch(path,{...opt,headers:{'X-AEyes-Token':TOKEN,'Content-Type':'application/json',...(opt.headers||{})}});let b=await r.json().catch(()=>({error:'Invalid response'}));if(!r.ok)throw Error(b.error||'Request failed');return b}
function current(){return data.items.find(x=>x.id===selected)}
function groupItems(group){let byId=new Map(data.items.map(x=>[x.id,x]));return group.item_ids.map(id=>byId.get(id)).filter(Boolean)}
function currentGroup(){
 const current=filteredGroups().find(g=>g.id===selectedGroup);
 if(!pinnedGroup)return current||null;
 return {...pinnedGroup,visible_items:groupItems(pinnedGroup).filter(matchesFinding)};
}
function matchesFinding(item){
 return ($('category').value==='all'||item.category===$('category').value)&&
  ($('statusfilter').value==='all'||item.status===$('statusfilter').value);
}
function filteredGroups(){
 let f=$('filter').value;
 const matches=x=>matchesFinding(x)&&
  (f==='all'||(f==='unreviewed'&&!x.decision)||(x.decision&&x.decision.outcome===f));
 if(f==='reject')return data.items.filter(x=>x.decision?.outcome==='reject'&&matches(x)).map(x=>({id:'rejected:'+x.id,category:x.category,start_timestamp:x.timestamp,end_timestamp:x.timestamp,item_ids:[x.id],item_count:1,rejected_only:true}));
 return data.groups.map(g=>({...g,visible_items:groupItems(g).filter(matches)})).filter(g=>g.visible_items.length);
}
function normalizeSelection(){
 if(pinnedGroup&&current())return;
 const groups=filteredGroups();
 if(!groups.some(g=>g.id===selectedGroup)){
  const containing=groups.find(g=>(g.visible_items||groupItems(g)).some(item=>item.id===selected));
  const next=containing||groups[0]||null;selectedGroup=next?.id||null;
  selected=next?.visible_items?.some(x=>x.id===selected)?selected:(next?.visible_items?.[0]?.id||next?.item_ids?.[0]||null);
 }else if(!(currentGroup()?.visible_items||groupItems(currentGroup()||{item_ids:[]})).some(x=>x.id===selected)){
  const group=groups.find(g=>g.id===selectedGroup);selected=group?.visible_items?.[0]?.id||group?.item_ids?.[0]||null;
 }
}
function list(){
 let host=$('items');host.replaceChildren();
 for(let g of filteredGroups()){
  let members=groupItems(g),visible=g.visible_items||members;
  let el=document.createElement('div');el.className='item'+(g.id===selectedGroup?' active':'');
  el.onclick=()=>{pinnedGroup=null;selectedGroup=g.id;selected=visible[0]?.id||members[0]?.id||null;list();detail()};
  let top=document.createElement('div');top.className='itemtop';
  let t=document.createElement('span');t.className='time';t.textContent=time(g.start_timestamp)+(g.end_timestamp!==g.start_timestamp?' – '+time(g.end_timestamp):'');
  let tag=document.createElement('span');tag.className='tag';let kept=members.filter(x=>x.decision?.outcome==='keep').length,remaining=members.filter(x=>!x.decision).length;
  tag.textContent=g.rejected_only?'cleared':(remaining?remaining+' pending':kept+' flagged');
  top.append(t,tag);let meta=document.createElement('div');meta.className='meta';meta.textContent=(g.category||'Uncategorized')+' · '+members.length+' frame'+(members.length===1?'':'s');
  let count=document.createElement('div');count.className='group-count';count.textContent=kept+' flagged · '+remaining+' unreviewed';
  el.append(top,meta,count);
  let preview=visible[0]||members[0];
  if(preview)el.append(snapshotVisibilityButton(preview.id,isSnapshotVisible(preview.id,showAllSnapshots)));
  if(preview?.has_evidence&&isSnapshotVisible(preview.id,showAllSnapshots)){let img=document.createElement('img');img.className='thumb';img.dataset.previewObservation=preview.id;img.loading='lazy';img.alt='Evidence preview for '+g.category+' group';img.src='/api/evidence/'+encodeURIComponent(preview.id)+'?token='+encodeURIComponent(TOKEN);el.append(img)}
  host.append(el);
 }}
function field(label,value,wide=false){let d=document.createElement('div');d.className='field'+(wide?' wide':'');let l=document.createElement('label');l.textContent=label;let p=document.createElement('p');p.textContent=value??'—';d.append(l,p);return d}
function detail(){let x=current(),host=$('detail');if(!x){host.innerHTML='<div class="empty">No observations match these filters.</div>';return}let root=document.createElement('div');
let h=document.createElement('h2');h.textContent=time(x.timestamp);let sub=document.createElement('div');sub.className='sub';sub.textContent=(x.category||'Uncategorized')+(x.subcategory?' / '+x.subcategory:'')+' · '+x.status+' · '+x.id;root.append(h,sub);
const controls=document.createElement('div');controls.className='snapshot-controls';
const group=currentGroup(),members=group?(group.visible_items||groupItems(group)):[];
const currentIndex=members.findIndex(frame=>frame.id===x.id);
const previous=document.createElement('button');previous.type='button';previous.textContent='‹';
previous.setAttribute('aria-label','Previous frame');previous.title='Previous frame';
previous.disabled=currentIndex<=0;previous.onclick=()=>navigateFrame(-1);
const next=document.createElement('button');next.type='button';next.textContent='›';
next.setAttribute('aria-label','Next frame');next.title='Next frame';
next.disabled=currentIndex<0||currentIndex>=members.length-1;next.onclick=()=>navigateFrame(1);
const spacer=document.createElement('span');spacer.className='spacer';
const reveal=document.createElement('button');reveal.className='snapshot-toggle';
const ev=document.createElement('div');ev.className='evidence';ev.dataset.snapshotObservation=x.id;
const loadSnapshot=()=>{
 if(ev.hasChildNodes())return;
 if(x.has_evidence){
  const img=document.createElement('img');
  img.alt='Pass 1 evidence frame';img.src='/api/evidence/'+encodeURIComponent(x.id)+'?token='+encodeURIComponent(TOKEN);
  ev.append(img);
  if(x.shared_categories?.length){
   const note=document.createElement('div');note.className='shared-note';
   note.textContent='This image is also flagged for other content: '+x.shared_categories.join(', ')+
    (data.native_snapshots?'. Snapshot changes apply to all findings on this frame.':
     '. It is retained because another finding still references it.');
   ev.append(note);
  }
 }else{
  const missing=document.createElement('div');missing.className='missing';
  missing.textContent=data.native_snapshots?'Snapshot missing. Use Regenerate frame.':'Evidence snapshot is being prepared or is missing.';
  ev.append(missing);
  if(x.can_rebuild_evidence){
   const button=document.createElement('button');button.textContent='Rebuild snapshot';
   button.onclick=()=>rebuildSnapshot(x,button,ev);ev.append(button);
  }
 }
};
ev.syncSnapshotVisibility=visible=>{
 ev.hidden=!visible;
 reveal.textContent=visible?'Conceal snapshot':'Reveal snapshot';
 reveal.setAttribute('aria-expanded',String(visible));
 shortcutHint(reveal,'V');
 if(visible)loadSnapshot();
};
ev.syncSnapshotVisibility(isSnapshotVisible(x.id,showFrameSnapshot));
reveal.onclick=()=>setFindingSnapshotVisibility(x.id,ev.hidden);
controls.append(previous,next,spacer,reveal);root.append(controls,ev);
 if(data.native_snapshots){
  ev.addEventListener('snapshot-ready',()=>{
   if(!ev.hidden){ev.replaceChildren();loadSnapshot()}
  });
  nativeSnapshotControls(controls,[x.id],()=>{
   if(ev.hidden)reveal.click();
  },{singleFrame:true});
 }
let scrollTarget=null;
let overview=null;
if(group){
 overview=document.createElement('section');overview.className='frame-overview';let selectedRow=null;
 let heading=document.createElement('h3');heading.textContent='Frame overview · '+group.item_count+' frame'+(group.item_count===1?'':'s');overview.append(heading);
 for(let frame of members){
  const card=document.createElement('div');card.className='finding-thumbnail';
  let row=document.createElement('button');row.className='frame-row'+(frame.id===x.id?' active':'');row.type='button';card.dataset.snapshotObservation=frame.id;
  row.onclick=()=>{pinnedGroup=null;selected=frame.id;list();detail()};
  let line=document.createElement('div');line.className='frame-heading';
  let left=document.createElement('strong');left.textContent=time(frame.timestamp)+' · Frame '+(frame.frame_index??'—')+' · Window '+(frame.window_index??'—');
  let right=document.createElement('span');right.textContent=(frame.category||'Uncategorized')+' · '+frame.status+' · '+reviewLabel(frame.decision);
  line.append(left,right);let reason=document.createElement('div');reason.className='frame-reason';reason.textContent=frame.reason||'No model explanation supplied.';
  row.append(line,reason);
  const toggle=snapshotVisibilityButton(frame.id,isSnapshotVisible(frame.id,shownEvidenceGroups.has(group.id)));
  card.append(row,toggle);
  card.syncSnapshotVisibility=visible=>{
   toggle.syncSnapshotLabel(visible);
   const thumb=row.querySelector('.group-thumb');
   if(!visible)thumb?.remove();
   else if(!thumb&&frame.has_evidence)appendGroupSnapshot(row,frame);
  };
  card.syncSnapshotVisibility(isSnapshotVisible(frame.id,shownEvidenceGroups.has(group.id)));
  overview.append(card);
  if(frame.id===x.id)selectedRow=row;
 }
 let evidenceActions=document.createElement('div');evidenceActions.className='actions group-evidence-actions';
 if(data.native_snapshots)nativeSnapshotControls(evidenceActions,members.map(frame=>frame.id),()=>{
  shownEvidenceGroups.add(group.id);
 });
 const groupActionsList=data.native_snapshots?[]:[['Build missing','build'],['Delete snapshots','delete']];
 groupActionsList.push(['Show snapshots','show'],['Hide snapshots','hide']);
 for(let [label,action] of groupActionsList){
  let b=document.createElement('button');b.textContent=label;b.disabled=group.rejected_only&&action==='build';b.onclick=()=>groupEvidenceAction(action,group);evidenceActions.append(b);
 }
 overview.insertBefore(evidenceActions,overview.children[1]||null);
 if(selectedRow)scrollTarget={overview,row:selectedRow,heading};
}
let g=document.createElement('div');g.className='grid';g.append(field('Model explanation',x.reason,true),field('Model',x.model_id),field('Source window','Window '+x.window_index+' · '+x.window_start+'s–'+x.window_end+'s'),field('Source frame',x.request_round===null?x.frame_index:x.frame_index+' · request round '+x.request_round),field('Artifact',x.artifact_path,true));
let box=document.createElement('div');box.className='review';let title=document.createElement('h3');title.textContent='Human review';box.append(title);
const keys=document.createElement('div');keys.className='sub';
keys.innerHTML='<kbd>F</kbd> Flag finding · <kbd>C</kbd> Clear finding · <kbd>R</kbd> Reset review · <kbd>V</kbd> Toggle snapshot';
box.append(keys);
let rg=document.createElement('div');rg.className='reviewgrid';
let nw=document.createElement('div'),nl=document.createElement('label'),note=document.createElement('textarea');nl.textContent='Reviewer note';note.id='note';note.placeholder='Optional context or reason…';note.value=x.decision?.note||'';nw.append(nl,note);
let cw=document.createElement('div'),cl=document.createElement('label'),cat=document.createElement('select');cl.textContent='Corrected category (optional)';cat.id='corrected';let blank=document.createElement('option');blank.value='';blank.textContent='Keep model category';cat.append(blank);for(let c of ['nudity','sexual_activity','violence','gore']){let o=document.createElement('option');o.value=c;o.textContent=c;cat.append(o)}cat.value=x.decision?.corrected_category||'';cw.append(cl,cat);rg.append(nw,cw);
let actions=document.createElement('div');actions.className='actions';if(x.decision){let state=document.createElement('span');state.className='decision-state '+x.decision.outcome;state.textContent=reviewLabel(x.decision)+' finding';actions.append(state)}
for(let [outcome,label] of [['keep','Flag finding'],['reject','Clear finding']]){let b=document.createElement('button');b.className=reviewStyle[outcome];b.textContent=label;shortcutHint(b,outcome==='keep'?'F':'C');b.onclick=()=>save(outcome);actions.append(b)}
if(x.decision){let b=document.createElement('button');b.className='clear';b.textContent='Reset review';shortcutHint(b,'R');b.onclick=clearDecision;actions.append(b)}
let status=document.createElement('span');status.id='status';status.textContent=x.decision?'Saved '+new Date(x.decision.updated_at).toLocaleString():'Not yet reviewed';actions.append(status);box.append(actions,rg);
if(data.dashboard_url&&Number.isInteger(x.window_index)){
 const url=new URL(data.dashboard_url);
 url.searchParams.set('scan',data.run_id);url.searchParams.set('window',x.window_index);
 const link=document.createElement('a');link.textContent='Open Block Builder for window '+(x.window_index+1);
 link.href=url.href;link.target='_blank';link.rel='noopener noreferrer';actions.append(link);
}
if(overview&&!group.rejected_only){
 let pending=members.filter(frame=>!frame.decision).length;
 let groupActions=document.createElement('div');groupActions.className='actions';
 for(let [outcome,label] of [['keep','Flag remaining findings'],['reject','Clear remaining findings']]){
  let b=document.createElement('button');b.className=reviewStyle[outcome];b.textContent=label+' ('+pending+')';b.disabled=pending===0;b.onclick=()=>saveGroup(outcome);groupActions.append(b);
 }
 let hint=document.createElement('div');hint.className='group-actions';hint.textContent='Group actions affect only unreviewed frames; existing individual decisions are preserved.';
 overview.append(groupActions,hint);
}
root.append(box);
if(overview)root.append(overview);
root.append(g);host.replaceChildren(root);if(scrollTarget)scrollFrameRowToTop(scrollTarget.overview,scrollTarget.row,scrollTarget.heading)}
function scrollFrameRowToTop(container,row,stickyHeading){
 if(!container||!row)return;
 const containerRect=container.getBoundingClientRect();
 const rowRect=row.getBoundingClientRect();
 const headingHeight=stickyHeading?stickyHeading.getBoundingClientRect().height:0;
 container.scrollTop+=rowRect.top-containerRect.top-headingHeight;
}
function navigateFrame(direction){let group=currentGroup();if(!group)return;let members=group.visible_items||groupItems(group);let index=members.findIndex(frame=>frame.id===selected);let next=members[index+direction];if(!next)return;pinnedGroup=null;selected=next.id;list();detail()}
async function rebuildSnapshot(x,button,host){button.disabled=true;button.textContent='Rebuilding…';try{await api('/api/evidence/'+encodeURIComponent(x.id)+'/rebuild',{method:'POST'});x.has_evidence=true;host.replaceChildren();let img=document.createElement('img');img.alt='Rebuilt Pass 1 evidence frame';img.src='/api/evidence/'+encodeURIComponent(x.id)+'?token='+encodeURIComponent(TOKEN);host.append(img);if(x.shared_categories?.length){let note=document.createElement('div');note.className='shared-note';note.textContent='This image is also flagged for other content: '+x.shared_categories.join(', ')+(data.native_snapshots?'. Snapshot changes apply to all findings on this frame.':'. It is retained because another finding still references it.');host.append(note)}}catch(e){button.disabled=false;button.textContent='Rebuild snapshot';alert('Could not rebuild snapshot: '+e.message)}}
let nativeSnapshotRequests=0;
function appendGroupSnapshot(row,frame){
 const img=document.createElement('img');img.className='group-thumb';img.loading='lazy';
 img.alt='Evidence snapshot at '+time(frame.timestamp);
 img.src='/api/evidence/'+encodeURIComponent(frame.id)+'?token='+encodeURIComponent(TOKEN);
 row.append(img);
}
function revealNativeSnapshots(ids){
 const items=new Map(data.items.filter(item=>ids.includes(item.id)).map(item=>[item.id,item]));
 for(const item of items.values())item.has_evidence=true;
 if(showAllSnapshots)list();
 const group=currentGroup();
 document.querySelectorAll('#detail [data-snapshot-observation]').forEach(node=>{
  const item=items.get(node.dataset.snapshotObservation);
  if(!item)return;
  if(node.classList.contains('evidence'))node.dispatchEvent(new Event('snapshot-ready'));
  else if(group&&isSnapshotVisible(item.id,shownEvidenceGroups.has(group.id))&&!node.querySelector('.group-thumb')){
   appendGroupSnapshot(node.querySelector('.frame-row'),item);
  }
 });
}
function nativeSnapshotControls(host,ids,reveal,{singleFrame=false}={}){
 const decoder=document.createElement('select');decoder.setAttribute('aria-label','Snapshot decoder');
 const setting=document.createElement('label');setting.textContent='Snapshot decoder ';setting.append(decoder);
 for(const [value,label] of [['d3d11va','Hardware (D3D11VA)'],['software','Software']]){
  const option=document.createElement('option');option.value=value;option.textContent=label;decoder.append(option);
 }
 host.append(setting);
 const status=document.createElement('span');status.setAttribute('role','status');
 for(const [action,title] of [['regenerate','Regenerate'],['delete','Delete']]){
  const button=document.createElement('button');button.textContent=title+(singleFrame?' frame':' frames');
  button.disabled=!ids.length;host.append(button);
  button.onclick=async()=>{
   if(action==='delete'&&!confirm('Delete these frame snapshots from all project views, including other findings on the same frames?'))return;
   if(nativeSnapshotRequests)return;
   button.disabled=true;
   nativeSnapshotRequests++;
   try{
    const body={observation_ids:ids,action,decoder:decoder.value,confirmed:action==='delete'};
    if(action==='regenerate'){
     reveal();
     await regenerateWithProgress('/api/snapshots',TOKEN,body,status,revealNativeSnapshots);
    }else{
     status.textContent='Deleting snapshots…';
     const result=await api('/api/snapshots',{method:'POST',body:JSON.stringify(body)});
     data=await api('/api/session');normalizeSelection();list();detail();
     $('evidenceStatus').hidden=false;
     $('evidenceStatus').textContent=result.changed+' frame snapshots deleted across all project views.';
    }
   }catch(error){showSourceFailure(status,error.message,data.dashboard_url)}
   finally{nativeSnapshotRequests--;button.disabled=false}
  };
 }
 host.append(status);
}
async function groupEvidenceAction(action,group){
 const ids=group.item_ids.slice();
 if(action==='show'||action==='hide'){
  if(action==='show')shownEvidenceGroups.add(group.id);else shownEvidenceGroups.delete(group.id);
  for(const id of ids)snapshotOverrides.delete(id);
  list();detail();return;
 }
 if(action==='delete'&&!confirm('Delete snapshots for this group? Images shared with findings outside this group will be preserved. Findings and review decisions will not be changed.'))return;
 try{
  if(action==='build'){
   let r=await api('/api/evidence/group/build',{method:'POST',body:JSON.stringify({observation_ids:ids})});
   data.evidence_management=r.evidence_management;
   $('evidenceStatus').textContent='Queued '+r.queued+' missing snapshots for this group.';
  }else{
   let r=await api('/api/evidence/group/delete',{method:'POST',body:JSON.stringify({observation_ids:ids})});
   for(let x of data.items)if(r.deleted_observation_ids.includes(x.id))x.has_evidence=false;
   data.evidence_management=r.evidence_management;
   $('evidenceStatus').textContent='Deleted '+r.deleted+' group snapshots; preserved '+r.preserved+' shared outside the group.';
  }
  list();detail();updateEvidenceStatus();
 }catch(e){alert('Could not '+action+' group snapshots: '+e.message)}
}
async function buildAllSnapshots(){
 if(data.native_snapshots){
  if(nativeSnapshotRequests)return;
  nativeSnapshotRequests++;$('buildAll').disabled=true;
  try{
   await regenerateWithProgress('/api/snapshots',TOKEN,{qualifying_only:true,decoder:$('bulkDecoder').value},
    $('evidenceStatus'),revealNativeSnapshots);
  }catch(error){showSourceFailure($('evidenceStatus'),error.message,data.dashboard_url)}
  finally{nativeSnapshotRequests--;$('buildAll').disabled=false}
  return;
 }
 try{let r=await api('/api/evidence/build-all?qualifying_only=1',{method:'POST'});data.evidence_management=r.evidence_management;updateEvidenceStatus();$('evidenceStatus').textContent='Queued '+r.queued+' missing snapshots for building.'}catch(e){alert('Could not queue snapshots: '+e.message)}}
async function deleteAllSnapshots(){
 if(nativeSnapshotRequests||!confirm(data.native_snapshots?'Delete rejected-only snapshots in this scan from all project views?':'Delete snapshots only when every finding that references them has been rejected?'))return;
 nativeSnapshotRequests++;$('deleteAll').disabled=true;
 try{
  let result;
  if(data.native_snapshots){
   result=await api('/api/snapshots',{method:'POST',body:JSON.stringify({
    action:'delete',rejected_only:true,confirmed:true,
   })});
   data=await api('/api/session');
  }else{
   result=await api('/api/evidence/delete-all',{method:'POST'});
   for(const item of data.items)if(result.deleted_observation_ids.includes(item.id))item.has_evidence=false;
   data.evidence_management=result.evidence_management;
  }
  normalizeSelection();list();detail();updateEvidenceStatus();
  $('evidenceStatus').textContent='Deleted '+(result.changed??result.deleted)+' snapshots · '+
   result.preserved+' retained for kept or unreviewed findings.';
 }catch(error){$('evidenceStatus').textContent='Could not delete snapshots: '+error.message}
 finally{nativeSnapshotRequests--;$('deleteAll').disabled=false}
}
function laterFindings(group, id){
 const index=data.groups.findIndex(row=>row.id===group?.id);
 if(index<0)return [];
 const after=group.item_ids.indexOf(id)+1;
 return [...group.item_ids.slice(after),...data.groups.slice(index+1).flatMap(row=>row.item_ids)];
}
function applyDecisionResult(fresh, anchor, group, successors){
 data=fresh;
 if(selected===anchor){
  const byId=new Map(data.items.map(item=>[item.id,item]));
  const next=successors.map(id=>byId.get(id)).find(item=>item&&!item.decision&&matchesFinding(item));
  if(next){
   pinnedGroup=null;
   selected=next.id;
   selectedGroup=data.groups.find(row=>row.item_ids.includes(selected))?.id||null;
  }else if(group){
   pinnedGroup=group;
  }
 }
 normalizeSelection();updateSummary();updateHeader();updateCategories();list();detail();
}
async function saveGroup(outcome){
 const group=currentGroup();
 if(!group||decisionPending)return;
 const pending=(group.visible_items||groupItems(group)).filter(frame=>!frame.decision);
 if(!pending.length)return;
 if(!confirm((outcome==='keep'?'Flag ':'Clear ')+pending.length+' unreviewed findings in this '+group.category+' group?'))return;
 const anchor=selected,successors=laterFindings(group,group.item_ids.at(-1));
 decisionPending=true;
 let saved=0;
 try{
  for(const frame of pending){await api('/api/decisions/'+encodeURIComponent(frame.id),{method:'PUT',body:JSON.stringify({outcome,note:'',corrected_category:null}),headers:{'X-AEyes-Review-Head':frame.review_head||''}});saved++}
  applyDecisionResult(await api('/api/session'),anchor,group,successors);
 }catch(e){
  try{applyDecisionResult(await api('/api/session'),anchor,group,successors)}catch{}
  alert(saved+' of '+pending.length+' group updates confirmed. '+e.message);
 }
 finally{decisionPending=false}
}
async function save(outcome){
 const item=current(),group=currentGroup();
 if(!item||decisionPending)return;
 const successors=laterFindings(group,item.id);
 decisionPending=true;
 try{
  await api('/api/decisions/'+encodeURIComponent(item.id),{method:'PUT',body:JSON.stringify({outcome,note:$('note').value,corrected_category:$('corrected').value||null}),headers:{'X-AEyes-Review-Head':item.review_head||''}});
  applyDecisionResult(await api('/api/session'),item.id,group,successors);
 }catch(e){alert('Could not save decision: '+e.message)}
 finally{decisionPending=false}
}
async function clearDecision(){
 const item=current();
 if(!item?.decision||decisionPending)return;
 decisionPending=true;
 try{
  await api('/api/decisions/'+encodeURIComponent(item.id),{method:'DELETE',headers:{'X-AEyes-Review-Head':item.review_head||''}});
  data=await api('/api/session');pinnedGroup=null;normalizeSelection();updateSummary();updateHeader();list();detail();
 }catch(e){alert('Could not reset review: '+e.message)}
 finally{decisionPending=false}
}
function updateSummary(){let kept=data.items.filter(x=>x.decision?.outcome==='keep').length,rejected=data.items.filter(x=>x.decision?.outcome==='reject').length;$('total').textContent=data.item_count+' observations';$('progress').textContent=(kept+rejected)+' reviewed · '+(data.item_count-kept-rejected)+' remaining · '+data.completed_window_count+'/'+data.total_window_count+' windows';updateEvidenceStatus()}
function updateEvidenceStatus(){
 if(data.native_snapshots){
  document.querySelector('.bulk-actions').hidden=false;
  $('bulkDecoderSetting').hidden=false;
  $('evidenceStatus').hidden=false;
  return;
 }
 let e=data.evidence_management||{enabled:false};document.querySelector('.bulk-actions').hidden=!e.enabled;$('evidenceStatus').hidden=!e.enabled;if(!e.enabled)return;$('buildAll').disabled=false;$('deleteAll').disabled=false;$('showAll').disabled=false;$('hideAll').disabled=false;let worker=e.worker_alive?(e.worker_state||'unknown'):'not running';let batch=e.current_batch?(' · batch '+e.current_batch.completed+'/'+e.current_batch.total):'';let current=e.current_timestamp?(' · current '+time(e.current_timestamp)) : '';let stale=typeof e.last_progress_seconds_ago==='number'?(' · last progress '+e.last_progress_seconds_ago+'s ago'):'';let error=e.last_error?(' · last error: '+e.last_error):'';$('evidenceStatus').textContent=(e.completed??e.ready)+'/'+e.total+' needed snapshots completed · '+e.pending+' queued · '+e.building+' building · '+e.failed+' failed · '+e.not_needed+' rejected-only not needed · worker '+worker+batch+current+stale+error}
function updateCategories(){for(let c of [...new Set(data.items.map(x=>x.category).filter(Boolean))]){if(![...$('category').options].some(o=>o.value===c)){let o=document.createElement('option');o.value=c;o.textContent=c;$('category').append(o)}}}
function updateHeader(){$('movie').textContent=data.movie_path+' · '+data.run_status}
function init(){updateSummary();updateHeader();updateCategories();normalizeSelection();list();detail();for(let id of ['filter','category','statusfilter'])$(id).onchange=()=>{pinnedGroup=null;normalizeSelection();list();detail()};$('buildAll').onclick=buildAllSnapshots;$('deleteAll').onclick=deleteAllSnapshots;$('showAll').onclick=()=>{showFrameSnapshot=showAllSnapshots=true;shownEvidenceGroups=new Set(data.groups.map(group=>group.id));snapshotOverrides.clear();list();detail()};$('hideAll').onclick=()=>{showFrameSnapshot=showAllSnapshots=false;shownEvidenceGroups.clear();snapshotOverrides.clear();list();detail()}}
async function refreshSession(){
 if(document.hidden||!data||nativeSnapshotRequests||decisionPending)return;
 const previous=data;
 try{
  const fresh=await api('/api/session');
  if(nativeSnapshotRequests||decisionPending||data!==previous)return;
  const oldItem=current();
  data=fresh;normalizeSelection();updateSummary();updateHeader();updateCategories();list();
  if(JSON.stringify(current())!==JSON.stringify(oldItem))detail();
 }catch(e){console.warn('Review refresh failed:',e.message)}
}
document.addEventListener('keydown',event=>{
 const key=reviewShortcut(event);
 if(!key||key==='x'||!data)return;
 const item=current();
 if(!item)return;
 if(key==='v'){
  event.preventDefault();
  const visible=isSnapshotVisible(item.id,showFrameSnapshot)||
   [...document.querySelectorAll('img[data-preview-observation], .finding-thumbnail:has(.group-thumb)')]
    .some(node=>(node.dataset.previewObservation??node.dataset.snapshotObservation)===item.id);
  setFindingSnapshotVisibility(item.id,!visible);
 }else if(!decisionPending){
  event.preventDefault();
  if(key==='r')clearDecision();
  else save(key==='f'?'keep':'reject');
 }
});
async function start(){try{data=await api('/api/session');init();setInterval(refreshSession,5000)}catch(e){$('detail').textContent='Unable to load review session: '+e.message}}start();
</script></body></html>"""
    return (
        page.replace("__TOKEN__", token_json)
        .replace("__SNAPSHOT_PROGRESS__", snapshot_progress_script())
        .replace(
            "__REVIEW_SHORTCUTS__",
            files("aeyes.analysis").joinpath("review_shortcuts.js").read_text(encoding="utf-8"),
        )
        .encode("utf-8")
    )


def create_review_server(session=None, *, token=None, project_database=None, native=None, dashboard_url=None):
    """Create a loopback-only server for one validated review session."""
    access_token = token or secrets.token_urlsafe(32)
    if native is not None:
        session, _, _ = native.read()
    session_state = {"value": session}
    known = {item.observation_id: item for item in session.items}
    manifest_path = session.run_directory / "run-manifest.json" if native is None else None
    initial_stat = manifest_path.stat() if manifest_path is not None else None
    manifest_signature = (initial_stat.st_mtime_ns, initial_stat.st_size) if initial_stat else None
    refresh_lock = threading.RLock()
    evidence_manager = (
        _V3EvidenceManager(session, decoder="d3d11va" if project_database is not None else None)
        if native is None and hasattr(session, "completed_window_indices") else None
    )

    def refresh_session():
        nonlocal manifest_signature
        with refresh_lock:
            stat = manifest_path.stat()
            signature = (stat.st_mtime_ns, stat.st_size)
            if signature != manifest_signature:
                latest = load_review_session(
                    session.run_directory,
                    previous_session=session_state["value"],
                )
                session_state["value"] = latest
                if evidence_manager is not None:
                    evidence_manager.update_session(latest)
                known.clear()
                known.update({item.observation_id: item for item in latest.items})
                manifest_signature = signature
            return session_state["value"]

    def checkpoint_review_change(active_session):
        if project_database is not None:
            from aeyes.project.pass1_v3 import checkpoint_pass1_v3

            checkpoint_pass1_v3(project_database, active_session.run_directory)
        if evidence_manager is not None:
            evidence_manager.update_session(active_session)

    class Handler(BaseHTTPRequestHandler):
        server_version = "AEyesReview/1.0"

        def log_message(self, fmt, *args):
            LOGGER.info("review server: " + fmt, *args)

        def send_bytes(self, status, body, content_type):
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header(
                "Content-Security-Policy",
                "default-src 'none'; img-src 'self'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; connect-src 'self'; base-uri 'none'; frame-ancestors 'none'",
            )
            try:
                self.end_headers()
                self.wfile.write(body)
            except ConnectionError:
                self.close_connection = True

        def send_json(self, status, payload):
            self.send_bytes(
                status,
                json.dumps(payload, ensure_ascii=False, default=_default).encode(),
                "application/json; charset=utf-8",
            )

        def authorized(self, query=False):
            supplied = self.headers.get("X-AEyes-Token", "")
            if query and not supplied:
                supplied = parse_qs(urlparse(self.path).query).get("token", [""])[0]
            if not secrets.compare_digest(supplied, access_token):
                self.send_json(403, {"error": "Invalid or missing local review token."})
                return False
            return True

        def do_GET(self):
            parsed = urlparse(self.path)
            if parsed.path == "/":
                supplied = parse_qs(parsed.query).get("token", [""])[0]
                if not secrets.compare_digest(supplied, access_token):
                    self.send_bytes(403, b"Invalid local review token.", "text/plain")
                else:
                    self.send_bytes(200, _html(access_token), "text/html; charset=utf-8")
                return
            if not self.authorized(query=True):
                return
            if parsed.path == "/api/session":
                try:
                    if native is not None:
                        active_session, heads, decisions, snapshots = native.read(include_snapshots=True)
                        data = _payload(active_session, decisions)
                        data["native_snapshots"] = True
                        if dashboard_url:
                            data["dashboard_url"] = dashboard_url
                        for item in data["items"]:
                            item.update(review_head=heads[item["id"]], has_evidence=snapshots[item["id"]])
                        self.send_json(200, data)
                        return
                    active_session = refresh_session()
                    self.send_json(
                        200,
                        _payload(
                            active_session,
                            load_review_decisions(active_session),
                            evidence_manager,
                        ),
                    )
                except (ReviewDataError, OSError) as exc:
                    self.send_json(409, {"error": str(exc)})
                return
            if parsed.path.startswith("/api/evidence/"):
                if native is not None:
                    observation_id = unquote(parsed.path.removeprefix("/api/evidence/"))
                    try:
                        image = native.image(observation_id)
                        if image is None:
                            self.send_json(404, {"error": "Snapshot missing. Use Regenerate frames."})
                        else:
                            self.send_bytes(200, image.payload, "image/jpeg")
                    except (ValueError, OSError, RuntimeError) as exc:
                        self.send_json(409, {"error": str(exc)})
                    return
                try:
                    refresh_session()
                except (ReviewDataError, OSError) as exc:
                    self.send_json(409, {"error": str(exc)})
                    return
                observation_id = unquote(parsed.path.removeprefix("/api/evidence/"))
                item = known.get(observation_id)
                path = item.evidence_path if item else None
                if path is None or not path.is_file():
                    self.send_json(404, {"error": "Evidence image not found."})
                    return
                kind = mimetypes.guess_type(path.name)[0]
                if kind not in IMAGE_TYPES:
                    self.send_json(415, {"error": "Unsupported evidence image type."})
                    return
                try:
                    self.send_bytes(200, path.read_bytes(), kind)
                except OSError:
                    self.send_json(404, {"error": "Evidence image is unavailable."})
                return
            self.send_json(404, {"error": "Not found."})

        def do_POST(self):
            if not self.authorized():
                return
            parsed = urlparse(self.path)
            path = parsed.path
            if native is not None:
                try:
                    if path != "/api/snapshots":
                        self.send_json(404, {"error": "Unknown native snapshot action"})
                        return
                    length = int(self.headers.get("Content-Length", "0"))
                    if not 0 < length <= MAX_BODY:
                        raise ValueError("Expected a snapshot action")
                    body = json.loads(self.rfile.read(length))
                    if body["action"] == "delete" and body.get("confirmed") is not True:
                        raise ValueError("Confirm deletion of the selected snapshots")
                    result = snapshot_response(self, body["action"], lambda progress: native.snapshots(
                        body.get("observation_ids"), body["action"], body.get("decoder", "d3d11va"),
                        progress=progress, request_id=body.get("request_id"),
                        qualifying_only=body.get("qualifying_only") is True,
                        rejected_only=body.get("rejected_only") is True,
                    ))
                    if result is not None:
                        self.send_json(200, result)
                except (KeyError, TypeError, ValueError, OSError, RuntimeError) as exc:
                    self.send_json(400, {"error": str(exc)})
                return
            try:
                if path == "/api/evidence/build-all":
                    if evidence_manager is None:
                        self.send_json(
                            409,
                            {"error": "Bulk evidence management is available for Pass 1 v3 runs."},
                        )
                        return
                    refresh_session()
                    queued = evidence_manager.build_all(
                        qualifying_only=parse_qs(parsed.query).get("qualifying_only") == ["1"],
                    )
                    self.send_json(
                        202,
                        {
                            "queued": queued,
                            "evidence_management": evidence_manager.status(),
                        },
                    )
                    return
                if path == "/api/evidence/delete-all":
                    if evidence_manager is None:
                        self.send_json(
                            409,
                            {"error": "Bulk evidence management is available for Pass 1 v3 runs."},
                        )
                        return
                    refresh_session()
                    result = evidence_manager.delete_all()
                    self.send_json(
                        200,
                        {**result, "evidence_management": evidence_manager.status()},
                    )
                    return
                if path in {"/api/evidence/group/build", "/api/evidence/group/delete"}:
                    if evidence_manager is None:
                        self.send_json(
                            409,
                            {"error": "Group evidence management is available for Pass 1 v3 runs."},
                        )
                        return
                    length = int(self.headers.get("Content-Length", "0"))
                    if length <= 0 or length > MAX_BODY:
                        raise ValueError("Request body must be between 1 byte and 64 KiB.")
                    body = json.loads(self.rfile.read(length))
                    if not isinstance(body, dict) or not isinstance(
                        body.get("observation_ids"), list
                    ):
                        raise TypeError("Request body must contain an observation_ids array.")
                    refresh_session()
                    if path.endswith("/build"):
                        queued = evidence_manager.build_group(body["observation_ids"])
                        self.send_json(
                            202,
                            {
                                "queued": queued,
                                "evidence_management": evidence_manager.status(),
                            },
                        )
                    else:
                        result = evidence_manager.delete_group(body["observation_ids"])
                        self.send_json(
                            200,
                            {**result, "evidence_management": evidence_manager.status()},
                        )
                    return
                prefix = "/api/evidence/"
                suffix = "/rebuild"
                if not path.startswith(prefix) or not path.endswith(suffix):
                    self.send_json(404, {"error": "Not found."})
                    return
                observation_id = unquote(path.removeprefix(prefix).removesuffix(suffix))
                rebuilt = (
                    evidence_manager.rebuild(observation_id)
                    if evidence_manager is not None
                    else rebuild_review_evidence(refresh_session(), observation_id)
                )
                self.send_json(200, {"rebuilt": True, "filename": rebuilt.name})
            except (ValueError, TypeError) as exc:
                self.send_json(400, {"error": str(exc)})
            except ReviewDataError as exc:
                self.send_json(409, {"error": str(exc)})
            except OSError as exc:
                LOGGER.exception("Unable to update review evidence")
                self.send_json(500, {"error": f"Unable to update snapshot: {exc}"})

        def do_PUT(self):
            if not self.authorized():
                return
            prefix = "/api/decisions/"
            if not urlparse(self.path).path.startswith(prefix):
                self.send_json(404, {"error": "Not found."})
                return
            observation_id = unquote(urlparse(self.path).path.removeprefix(prefix))
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if length <= 0 or length > MAX_BODY:
                    raise ValueError("Request body must be between 1 byte and 64 KiB.")
                body = json.loads(self.rfile.read(length))
                if not isinstance(body, dict):
                    raise TypeError("Request body must be a JSON object.")
                category = body.get("corrected_category")
                if category is not None:
                    category = normalize_category(category).value
                outcome = ReviewOutcome(body.get("outcome"))
                note = body.get("note", "")
                if native is not None:
                    decision = native.save(observation_id, self.headers.get("X-AEyes-Review-Head"),
                                           outcome, note, category)
                else:
                    active_session = refresh_session()
                    decision = save_review_decision(
                        active_session, observation_id, outcome, note=note, corrected_category=category,
                    )
                    checkpoint_review_change(active_session)
                self.send_json(
                    200,
                    {
                        "decision": {
                            "outcome": decision.outcome.value,
                            "note": decision.note,
                            "corrected_category": decision.corrected_category,
                            "updated_at": decision.updated_at,
                        }
                    },
                )
            except (ValueError, TypeError, ReviewDataError) as exc:
                self.send_json(400, {"error": str(exc)})
            except OSError as exc:
                LOGGER.exception("Unable to persist review decision")
                self.send_json(500, {"error": f"Unable to save decision: {exc}"})

        def do_DELETE(self):
            if not self.authorized():
                return
            prefix = "/api/decisions/"
            if not urlparse(self.path).path.startswith(prefix):
                self.send_json(404, {"error": "Not found."})
                return
            observation_id = unquote(urlparse(self.path).path.removeprefix(prefix))
            try:
                if native is not None:
                    native.save(observation_id, self.headers.get("X-AEyes-Review-Head"))
                else:
                    active_session = refresh_session()
                    clear_review_decision(active_session, observation_id)
                    checkpoint_review_change(active_session)
                self.send_json(200, {"cleared": True})
            except ReviewDataError as exc:
                self.send_json(400, {"error": str(exc)})
            except OSError as exc:
                LOGGER.exception("Unable to clear review decision")
                self.send_json(500, {"error": f"Unable to clear decision: {exc}"})

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    server.review_token = access_token
    server.evidence_manager = evidence_manager
    return server


def serve_review_session(run_directory, *, open_browser=True, project_database=None):
    """Launch the local browser review UI for a Pass 1 run."""
    session = load_review_session(run_directory)
    if not session.items and session.run_status == "completed":
        print("This Pass 1 run has no qualifying or suspicious observations to review.")
        return
    decisions = load_review_decisions(session)
    server = create_review_server(session, project_database=project_database)
    url = f"http://127.0.0.1:{server.server_port}/?token={quote(server.review_token)}"
    print(f"AEyes Pass 1 Review — {session.movie_path}")
    print(
        f"Observations: {len(session.items)} | Already reviewed: {len(decisions)} | "
        f"Windows: {session.completed_window_count}/{session.total_window_count}"
    )
    if not session.items:
        print("No reviewable observations yet; the page will refresh as windows complete.")
    print("Local-only server; only this computer can connect.")
    print(f"Open: {url}")
    print("Press Ctrl+C here to stop the review server.")
    if open_browser:
        threading.Timer(0.4, webbrowser.open, args=(url,)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping AEyes review server…")
    finally:
        server.shutdown()
        server.server_close()
        if server.evidence_manager is not None:
            server.evidence_manager.close()


def main():
    parser = argparse.ArgumentParser(
        description="Open the local browser interface for a Pass 1 run."
    )
    parser.add_argument(
        "run_directory", type=Path, help="Run directory containing run-manifest.json"
    )
    parser.add_argument("--project-database", type=Path, help="Mirror review for an opted-in Pass 1 v3 run")
    args = parser.parse_args()
    try:
        serve_review_session(args.run_directory, project_database=args.project_database)
    except ReviewDataError as exc:
        parser.error(str(exc))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
