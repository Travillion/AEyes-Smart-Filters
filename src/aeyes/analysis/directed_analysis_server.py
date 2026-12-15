from __future__ import annotations

import argparse
import json
import logging
import mimetypes
import secrets
import threading
import webbrowser
from collections import defaultdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlparse

from aeyes.analysis.directed_review import (
    DirectedReviewError,
    load_directed_review_session,
    load_human_decisions,
)

LOGGER = logging.getLogger(__name__)
IMAGE_TYPES = {"image/jpeg", "image/png", "image/webp"}


def _compatible_sessions(sessions):
    run_ids = [session.run_id for session in sessions]
    if len(run_ids) != len(set(run_ids)):
        raise DirectedReviewError("The same run cannot be loaded more than once.")
    primary = sessions[0]
    primary_frames = {
        frame.frame_key: (
            frame.requested_timestamp,
            frame.actual_timestamp,
            frame.pts,
            frame.time_base_numerator,
            frame.time_base_denominator,
        )
        for frame in primary.frames
    }
    for candidate in sessions[1:]:
        identity_fields = (
            "archive_id",
            "movie_fingerprint",
            "scene_id",
            "scene_start",
            "scene_end",
            "sampling_rate",
        )
        for field in identity_fields:
            if getattr(candidate, field) != getattr(primary, field):
                raise DirectedReviewError(
                    f"Run {candidate.run_id!r} does not match the primary run's {field}."
                )
        candidate_frames = {
            frame.frame_key: (
                frame.requested_timestamp,
                frame.actual_timestamp,
                frame.pts,
                frame.time_base_numerator,
                frame.time_base_denominator,
            )
            for frame in candidate.frames
        }
        if candidate_frames != primary_frames:
            raise DirectedReviewError(
                f"Run {candidate.run_id!r} does not contain the exact same canonical frames."
            )


def _merged_human_decisions(sessions):
    decisions_by_key = defaultdict(list)
    for session in sessions:
        for key, decision in load_human_decisions(session).items():
            decisions_by_key[key].append(
                {
                    "classification": decision.classification,
                    "updated_at": decision.updated_at,
                    "source_run_id": session.run_id,
                }
            )
    merged = {}
    for key, decisions in decisions_by_key.items():
        classifications = {item["classification"] for item in decisions}
        if len(classifications) > 1:
            merged[key] = {
                "classification": None,
                "conflict": True,
                "sources": decisions,
            }
        else:
            latest = max(decisions, key=lambda item: item["updated_at"])
            merged[key] = {
                "classification": latest["classification"],
                "conflict": False,
                "sources": decisions,
            }
    return merged


def _analysis_payload(sessions):
    _compatible_sessions(sessions)
    primary = sessions[0]
    decisions = _merged_human_decisions(sessions)
    run_frames = [
        {frame.frame_key: frame for frame in session.frames}
        for session in sessions
    ]
    frames = []
    for index, frame in enumerate(primary.frames):
        human = decisions.get(frame.frame_key)
        run_results = []
        for session, lookup in zip(sessions, run_frames, strict=True):
            result = lookup[frame.frame_key]
            previous_batch = (
                lookup[sessions[0].frames[index - 1].frame_key].batch_index
                if index > 0
                else None
            )
            run_results.append(
                {
                    "run_id": session.run_id,
                    "model_id": result.model_id,
                    "classification": result.model_classification,
                    "reason": result.reason,
                    "batch_index": result.batch_index,
                    "batch_start": index == 0 or result.batch_index != previous_batch,
                }
            )
        human_classification = human["classification"] if human else None
        human_conflict = bool(human and human["conflict"])
        for result in run_results:
            prediction = result["classification"]
            if human_conflict:
                result["comparison"] = "human_conflict"
            elif prediction == "unassessed":
                result["comparison"] = "unassessed"
            elif human_classification is None:
                result["comparison"] = "unreviewed"
            elif prediction == human_classification:
                result["comparison"] = "agreement"
            elif prediction == "flagged":
                result["comparison"] = "false_positive"
            else:
                result["comparison"] = "false_negative"
        frames.append(
            {
                "frame_id": frame.frame_id,
                "frame_key": frame.frame_key,
                "requested_timestamp": str(frame.requested_timestamp),
                "actual_timestamp": str(frame.actual_timestamp),
                "human_classification": human_classification,
                "human_conflict": human_conflict,
                "runs": run_results,
            }
        )
    return {
        "movie_path": primary.movie_path,
        "scene_id": primary.scene_id,
        "scene_title": primary.scene_title,
        "scene_start": str(primary.scene_start),
        "scene_end": str(primary.scene_end),
        "sampling_rate": primary.sampling_rate,
        "frame_count": len(primary.frames),
        "runs": [
            {
                "run_id": session.run_id,
                "model_id": session.model_id,
                "batch_size": session.batch_size,
            }
            for session in sessions
        ],
        "human_reviewed": sum(
            bool(item and not item["conflict"]) for item in decisions.values()
        ),
        "human_conflicts": sum(bool(item["conflict"]) for item in decisions.values()),
        "frames": frames,
    }


def _page(token: str) -> bytes:
    token_json = json.dumps(token)
    page = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>AEyes · Chronological Analysis</title>
<style>
:root{color-scheme:dark;--bg:#101318;--panel:#191e26;--panel2:#222936;--line:#343d4a;--text:#edf1f7;--muted:#a7b1c0;--accent:#85a9d7}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--text);font:14px/1.45 system-ui,Segoe UI,sans-serif}
header{position:sticky;top:0;z-index:5;background:#151a21;border-bottom:1px solid var(--line);padding:14px 20px}
h1{font-size:20px;margin:0 0 3px}header p{margin:0;color:var(--muted);overflow-wrap:anywhere}
main{max-width:1700px;margin:auto;padding:18px}.toolbar{display:flex;gap:10px;align-items:center;flex-wrap:wrap;margin-bottom:14px}
button,select{font:inherit;color:var(--text);background:var(--panel2);border:1px solid var(--line);border-radius:7px;padding:8px 12px}
button{cursor:pointer}.toolbar label{color:var(--muted)}select{min-width:180px}
.notice{background:#202b39;border:1px solid #3b536f;border-radius:8px;padding:10px 12px;margin-bottom:14px;color:#dce5f0}
.summary{margin-left:auto;color:var(--muted);font-size:13px}
.sequence{display:grid;grid-template-columns:repeat(auto-fill,minmax(250px,1fr));gap:12px;align-items:start}
.frame{background:var(--panel);border:1px solid var(--line);border-radius:9px;padding:9px;min-width:0}
.frame img{display:block;width:100%;aspect-ratio:16/9;object-fit:contain;background:#080a0d;border-radius:5px;cursor:zoom-in}
.frame.batch-start{border-left:5px solid var(--accent);padding-left:7px}
.batch-tags{display:flex;flex-wrap:wrap;gap:4px;margin:6px 0}
.batch-tag{font-size:10px;background:#30445d;color:#dce8f8;border-radius:4px;padding:2px 5px}
.time{font-weight:650;font-variant-numeric:tabular-nums;margin-top:7px}
.human{margin:6px 0;padding:5px 7px;border-radius:5px;background:#303b4b;font-size:12px}
.human.flagged{background:#563235}.human.cleared{background:#284638}.human.conflict{background:#60491f}
.run-result{border-top:1px solid var(--line);padding-top:7px;margin-top:7px}
.run-title{font-size:12px;font-weight:700;overflow-wrap:anywhere}
.pills{display:flex;gap:5px;flex-wrap:wrap;margin:4px 0}
.pill{font-size:10px;padding:2px 6px;border-radius:20px;background:#303a48}
.pill.flagged,.pill.false_positive{background:#563235}.pill.cleared,.pill.agreement{background:#284638}
.pill.false_negative{background:#68451f}.pill.unreviewed,.pill.unassessed,.pill.human_conflict{background:#454b56}
.reason{color:var(--muted);font-size:12px;margin:5px 0 0;max-height:5.4em;overflow:auto;white-space:pre-wrap}
.empty{padding:40px;text-align:center;color:var(--muted);background:var(--panel);border-radius:10px}
dialog{width:min(96vw,1500px);max-width:1500px;max-height:94vh;padding:14px;background:var(--panel);color:var(--text);border:1px solid var(--line);border-radius:10px}
dialog::backdrop{background:rgba(0,0,0,.86)}#largeImage{display:block;max-width:100%;max-height:76vh;margin:auto;object-fit:contain}
.dialogbar{display:flex;align-items:center;gap:10px;flex-wrap:wrap;margin-top:10px}#largeCaption{color:var(--muted);flex:1}
@media(max-width:650px){main{padding:10px}.summary{width:100%;margin-left:0}.sequence{grid-template-columns:repeat(2,minmax(0,1fr))}}
</style></head><body>
<header><h1>AEyes · Chronological Analysis</h1><p id="run">Loading analysis runs…</p></header>
<main>
<div class="notice">Read-only analysis view. Your existing flagged/cleared human-review workflow remains separate and unchanged. Human labels are read from the loaded runs; this view never edits model results or human decisions.</div>
<div class="toolbar">
<label for="errorFilter">Show</label><select id="errorFilter">
<option value="all">All frames</option><option value="false_positive">False positives</option>
<option value="false_negative">False negatives</option><option value="agreement">Agreements</option>
<option value="unreviewed">Unreviewed</option><option value="unassessed">Model unassessed</option>
<option value="human_conflict">Conflicting human labels</option>
</select>
<label for="runFilter">Compare against</label><select id="runFilter"><option value="any">Any loaded run</option></select>
<button id="refreshData" type="button">Refresh data</button>
<span class="summary" id="summary">Loading frames…</span>
</div>
<div id="sequence" class="sequence"></div></main>
<dialog id="imageDialog"><img id="largeImage" alt="Enlarged analysis frame"><div class="dialogbar">
<button id="previousImage">← Previous</button><span id="largeCaption"></span><button id="nextImage">Next →</button><button id="closeImage">Close</button>
</div></dialog>
<script>
const TOKEN=__TOKEN__;let data=null,visibleFrames=[],imageIndex=0;
const $=id=>document.getElementById(id);
function time(s){let n=Number(s);if(!Number.isFinite(n))return s;let h=Math.floor(n/3600),m=Math.floor(n%3600/60),v=(n%60).toFixed(3);return [h,m,v].map((x,i)=>String(x).padStart(i===2?6:2,'0')).join(':')}
async function api(path){let r=await fetch(path,{headers:{'X-AEyes-Token':TOKEN}});let b=await r.json().catch(()=>({error:'Invalid response'}));if(!r.ok)throw Error(b.error||'Request failed');return b}
function render(){
 if(!data)return;
 const errorFilter=$('errorFilter').value,runFilter=$('runFilter').value,host=$('sequence');
 visibleFrames=data.frames.filter(frame=>{
  const results=runFilter==='any'?frame.runs:frame.runs.filter(run=>run.run_id===runFilter);
  if(errorFilter==='all')return true;
  return results.some(run=>run.comparison===errorFilter);
 });
 $('summary').textContent=visibleFrames.length+' of '+data.frame_count+' frames · '+data.runs.length+' runs · '+data.human_reviewed+' human labels'+(data.human_conflicts?' · '+data.human_conflicts+' conflicts':'');
 host.replaceChildren();
 if(!visibleFrames.length){host.innerHTML='<div class="empty">No frames match this filter.</div>';return}
 for(const frame of visibleFrames){
  const card=document.createElement('article');
  card.className='frame'+(frame.runs.some(run=>run.batch_start)?' batch-start':'');
  const image=document.createElement('img');image.loading='lazy';image.alt='Frame '+frame.frame_id;
  image.src='/api/image/'+encodeURIComponent(frame.frame_key)+'?token='+encodeURIComponent(TOKEN);
  image.onclick=()=>openImage(frame.frame_key);
  const timeLabel=document.createElement('div');timeLabel.className='time';
  timeLabel.textContent=frame.frame_id+' · '+time(frame.requested_timestamp)+' · decoded '+time(frame.actual_timestamp);
  const tags=document.createElement('div');tags.className='batch-tags';
  for(const run of frame.runs.filter(item=>item.batch_start)){
   const tag=document.createElement('span');tag.className='batch-tag';
   tag.textContent=run.run_id+' · batch '+(run.batch_index+1);tags.append(tag);
  }
  const human=document.createElement('div');
  human.className='human'+(frame.human_conflict?' conflict':frame.human_classification?' '+frame.human_classification:'');
  human.textContent=frame.human_conflict?'Human: CONFLICTING LABELS':frame.human_classification?'Human: '+frame.human_classification:'Human: not reviewed';
  card.append(image,timeLabel,tags,human);
  for(const run of frame.runs){
   const section=document.createElement('section');section.className='run-result';
   const title=document.createElement('div');title.className='run-title';title.textContent=run.model_id+' · '+run.run_id;
   const pills=document.createElement('div');pills.className='pills';
   const decision=document.createElement('span');decision.className='pill '+run.classification;decision.textContent='Model: '+run.classification;pills.append(decision);
   const comparison=document.createElement('span');comparison.className='pill '+run.comparison;
   comparison.textContent=run.comparison.replaceAll('_',' ');pills.append(comparison);
   const batch=document.createElement('span');batch.className='pill';batch.textContent='Batch '+(run.batch_index+1);pills.append(batch);
   section.append(title,pills);
   if(run.reason){const reason=document.createElement('p');reason.className='reason';reason.textContent=run.reason;section.append(reason)}
   card.append(section);
  }
  host.append(card);
 }
}
function openImage(key){imageIndex=visibleFrames.findIndex(frame=>frame.frame_key===key);showImageAt(imageIndex);$('imageDialog').showModal()}
function showImageAt(index){
 if(!visibleFrames.length)return;imageIndex=(index+visibleFrames.length)%visibleFrames.length;
 const frame=visibleFrames[imageIndex];$('largeImage').src='/api/image/'+encodeURIComponent(frame.frame_key)+'?token='+encodeURIComponent(TOKEN);
 $('largeCaption').textContent=frame.frame_id+' · '+time(frame.requested_timestamp)+' · '+(imageIndex+1)+' of '+visibleFrames.length;
 $('previousImage').disabled=visibleFrames.length<2;$('nextImage').disabled=visibleFrames.length<2;
}
$('errorFilter').onchange=render;$('runFilter').onchange=render;
$('refreshData').onclick=()=>refresh().catch(error=>alert('Could not refresh analysis: '+error.message));
$('previousImage').onclick=()=>showImageAt(imageIndex-1);$('nextImage').onclick=()=>showImageAt(imageIndex+1);
$('closeImage').onclick=()=>$('imageDialog').close();
$('imageDialog').addEventListener('keydown',event=>{if(event.key==='ArrowLeft'){event.preventDefault();showImageAt(imageIndex-1)}if(event.key==='ArrowRight'){event.preventDefault();showImageAt(imageIndex+1)}});
async function refresh(){
 data=await api('/api/analysis');
 $('run').textContent=data.movie_path+' · '+data.scene_title+' · '+time(data.scene_start)+'–'+time(data.scene_end)+' · '+data.sampling_rate;
 $('runFilter').replaceChildren(new Option('Any loaded run','any'));
 for(const run of data.runs)$('runFilter').add(new Option(run.model_id+' · batch '+run.batch_size+' · '+run.run_id,run.run_id));
 render();
}
refresh().catch(error=>{$('sequence').innerHTML='<div class="empty">Unable to load analysis: '+String(error.message).replace(/[&<>]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;'}[c]))+'</div>'});
</script></body></html>"""
    return page.replace("__TOKEN__", token_json).encode("utf-8")


def create_directed_analysis_server(sessions, *, token=None):
    if not sessions:
        raise DirectedReviewError("At least one directed run is required.")
    _compatible_sessions(sessions)
    access_token = token or secrets.token_urlsafe(32)
    primary = sessions[0]

    class Handler(BaseHTTPRequestHandler):
        server_version = "AEyesDirectedAnalysis/1.0"

        def log_message(self, fmt, *args):
            LOGGER.info("directed analysis server: " + fmt, *args)

        def send_bytes(self, status, body, content_type, cache_control="no-store"):
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", cache_control)
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header(
                "Content-Security-Policy",
                "default-src 'none'; img-src 'self'; style-src 'unsafe-inline'; "
                "script-src 'unsafe-inline'; connect-src 'self'; base-uri 'none'; frame-ancestors 'none'",
            )
            self.end_headers()
            self.wfile.write(body)

        def send_json(self, status, payload):
            self.send_bytes(
                status,
                json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                "application/json; charset=utf-8",
            )

        def authorized(self, *, query=False):
            supplied = self.headers.get("X-AEyes-Token", "")
            if query and not supplied:
                supplied = parse_qs(urlparse(self.path).query).get("token", [""])[0]
            if not secrets.compare_digest(supplied, access_token):
                self.send_json(403, {"error": "Invalid or missing local analysis token."})
                return False
            return True

        def do_GET(self):
            parsed = urlparse(self.path)
            if parsed.path == "/":
                supplied = parse_qs(parsed.query).get("token", [""])[0]
                if not secrets.compare_digest(supplied, access_token):
                    self.send_bytes(403, b"Invalid local analysis token.", "text/plain")
                else:
                    self.send_bytes(200, _page(access_token), "text/html; charset=utf-8")
                return
            if not self.authorized(query=True):
                return
            if parsed.path == "/api/analysis":
                try:
                    self.send_json(200, _analysis_payload(sessions))
                except DirectedReviewError as exc:
                    self.send_json(409, {"error": str(exc)})
                return
            if parsed.path.startswith("/api/image/"):
                frame_key = unquote(parsed.path.removeprefix("/api/image/"))
                frame = next((item for item in primary.frames if item.frame_key == frame_key), None)
                if frame is None or not frame.image_path.is_file():
                    self.send_json(404, {"error": "Frame image not found."})
                    return
                kind = mimetypes.guess_type(frame.image_path.name)[0]
                if kind not in IMAGE_TYPES:
                    self.send_json(415, {"error": "Unsupported frame image type."})
                    return
                try:
                    self.send_bytes(
                        200,
                        frame.image_path.read_bytes(),
                        kind,
                        cache_control="private, max-age=3600",
                    )
                except OSError:
                    self.send_json(404, {"error": "Frame image is unavailable."})
                return
            self.send_json(404, {"error": "Not found."})

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    server.analysis_token = access_token
    return server


def serve_directed_analysis(
    run_directories: list[str | Path],
    *,
    open_browser: bool = True,
) -> None:
    sessions = [load_directed_review_session(path) for path in run_directories]
    _compatible_sessions(sessions)
    server = create_directed_analysis_server(sessions)
    url = f"http://127.0.0.1:{server.server_port}/?token={quote(server.analysis_token)}"
    print(f"AEyes Chronological Analysis — {sessions[0].movie_path}")
    print(f"Scene: {sessions[0].scene_title} [{sessions[0].scene_start}, {sessions[0].scene_end})")
    print(f"Frames: {len(sessions[0].frames)} | Compared runs: {len(sessions)}")
    print("Read-only local view; existing human review data and model results are not modified.")
    print("Local-only server; only this computer can connect.")
    print(f"Open: {url}")
    print("Press Ctrl+C here to stop the analysis server.")
    if open_browser:
        threading.Timer(0.4, webbrowser.open, args=(url,)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping AEyes Chronological Analysis…")
    finally:
        server.shutdown()
        server.server_close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Open a read-only chronological comparison view for directed-scene runs."
    )
    parser.add_argument(
        "run_directory",
        type=Path,
        help="Primary run directory; its canonical images provide the displayed snapshots.",
    )
    parser.add_argument(
        "--compare-run",
        action="append",
        type=Path,
        default=[],
        help="Additional compatible run directory. Repeat to compare multiple runs.",
    )
    args = parser.parse_args(argv)
    try:
        serve_directed_analysis([args.run_directory, *args.compare_run])
    except DirectedReviewError as exc:
        parser.error(str(exc))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
