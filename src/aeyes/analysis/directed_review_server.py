from __future__ import annotations

import argparse
import json
import logging
import mimetypes
import secrets
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlparse

from aeyes.analysis.directed_review import (
    DEFAULT_REVIEW_GROUP_SIZE,
    DirectedReviewError,
    clear_human_classification,
    export_human_reference,
    load_directed_review_session,
    load_human_decisions,
    review_groups,
    save_human_classification,
    save_human_classifications,
    write_human_reference,
)

LOGGER = logging.getLogger(__name__)
MAX_BODY = 64 * 1024
IMAGE_TYPES = {"image/jpeg", "image/png", "image/webp"}


def _page(token: str) -> bytes:
    token_json = json.dumps(token)
    page = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>AEyes · Directed Scene Review</title>
<style>
:root{color-scheme:dark;--bg:#101318;--panel:#191e26;--panel2:#222936;--line:#343d4a;--text:#edf1f7;--muted:#a7b1c0}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--text);font:14px/1.45 system-ui,Segoe UI,sans-serif}
header{position:sticky;top:0;z-index:5;background:#151a21;border-bottom:1px solid var(--line);padding:14px 20px}
h1{font-size:20px;margin:0 0 3px}
header p{margin:0;color:var(--muted);overflow-wrap:anywhere}
main{max-width:1500px;margin:auto;padding:18px}
.toolbar{display:flex;flex-wrap:wrap;gap:10px;align-items:center;margin-bottom:16px}
.tabs{display:flex;gap:8px}
button{font:inherit;color:var(--text);background:var(--panel2);border:1px solid var(--line);border-radius:7px;padding:8px 12px;cursor:pointer}
button:disabled{opacity:.45;cursor:not-allowed}
.tab.active{border-color:#85a9d7;background:#263c56}
button.confirm{background:#244d39;border-color:#397b5b}
button.reject{background:#572d30;border-color:#a84e4e}
button.clear{background:transparent}
dialog#imageDialog{width:min(96vw,1500px);max-width:1500px;max-height:94vh;padding:14px;background:var(--panel);color:var(--text);border:1px solid var(--line);border-radius:10px}
dialog#imageDialog::backdrop{background:rgba(0,0,0,.86)}
#largeImage{display:block;max-width:100%;max-height:76vh;margin:auto;object-fit:contain}
.dialogbar{display:flex;align-items:center;gap:10px;flex-wrap:wrap;margin-top:10px}
#largeCaption{color:var(--muted);flex:1;min-width:220px}
.summary{margin-left:auto;color:var(--muted);font-size:13px}
.group{background:var(--panel);border:1px solid var(--line);border-radius:10px;margin:14px 0;padding:14px}
.grouphead{display:flex;align-items:center;gap:10px;flex-wrap:wrap;margin-bottom:12px}
.grouphead h2{font-size:15px;margin:0}
.groupmeta{color:var(--muted);font-size:12px}
.groupactions{display:flex;gap:8px;margin-left:auto}
.frames{display:grid;grid-template-columns:repeat(auto-fill,minmax(190px,1fr));gap:12px}
.frame{background:#11161d;border:1px solid var(--line);border-radius:8px;padding:8px;min-width:0}
.frame.human{border-color:#7396c5}
.frame.error{border-color:#b75b5b;box-shadow:inset 0 0 0 1px #b75b5b}
.frame img{display:block;width:100%;aspect-ratio:16/9;object-fit:contain;background:#080a0d;border-radius:5px}
.time{font-variant-numeric:tabular-nums;font-weight:650;margin-top:7px}
.labels{display:flex;gap:6px;flex-wrap:wrap;margin:5px 0 8px}
.pill{font-size:11px;padding:2px 7px;border-radius:20px;background:#303a48;color:#dce5f0}
.pill.flagged{background:#563235}
.pill.cleared{background:#284638}
.pill.human{background:#344d6b}
.actions{display:flex;gap:6px}
.actions button{flex:1;padding:6px 5px;font-size:12px}
.reason{color:var(--muted);font-size:12px;margin:7px 0 0;max-height:3.6em;overflow:auto}
.empty{padding:40px;text-align:center;color:var(--muted);background:var(--panel);border-radius:10px}
@media(max-width:650px){main{padding:10px}.summary{width:100%;margin-left:0}.frames{grid-template-columns:repeat(2,minmax(0,1fr))}.groupactions{width:100%;margin-left:0}.groupactions button{flex:1}}
</style></head><body>
<header><h1>AEyes · Directed Scene Review</h1><p id="run">Loading directed run…</p></header>
<main><div class="toolbar"><div class="tabs">
<button class="tab active" id="flaggedTab" data-filter="flagged">All flagged</button>
<button class="tab" id="clearedTab" data-filter="cleared">All cleared</button>
<button class="tab" id="unassessedTab" data-filter="unassessed">Unassessed</button>
<button class="tab" id="errorsTab" data-filter="errors">Errors</button>
</div><button id="exportReference" disabled>Export ground truth</button><span class="summary" id="summary">Loading classifications…</span></div>
<div id="groups"></div></main>
<dialog id="imageDialog">
 <img id="largeImage" alt="Enlarged review frame">
 <div class="dialogbar">
  <button id="previousImage">← Previous</button>
  <span id="largeCaption"></span>
  <button id="nextImage">Next →</button>
  <button id="closeImage">Close</button>
 </div>
</dialog>
<script>
const TOKEN=__TOKEN__;let data=null,filter='flagged',imageIndex=0;
const $=id=>document.getElementById(id);
const esc=s=>String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
function time(s){let n=Number(s);if(!Number.isFinite(n))return s;let h=Math.floor(n/3600),m=Math.floor(n%3600/60),v=(n%60).toFixed(3);return [h,m,v].map((x,i)=>String(x).padStart(i===2?6:2,'0')).join(':')}
async function api(path,opt={}){let r=await fetch(path,{...opt,headers:{'X-AEyes-Token':TOKEN,'Content-Type':'application/json',...(opt.headers||{})}});let b=await r.json().catch(()=>({error:'Invalid response'}));if(!r.ok)throw Error(b.error||'Request failed');return b}
function setFilter(next){filter=next;document.querySelectorAll('.tab').forEach(x=>x.classList.toggle('active',x.dataset.filter===filter));render()}
function render(){
 if(!data)return;
 const counts=data.counts;
 $('exportReference').disabled=counts.human_reviewed!==counts.total;
 $('summary').textContent=counts.flagged+' flagged · '+counts.cleared+' cleared · '+counts.human_reviewed+' human reviewed · '+counts.unassessed+' unassessed · '+counts.errors+' errors';
 const host=$('groups');host.replaceChildren();
 const groups=data.groups[filter]||[];
 if(!groups.length){host.innerHTML='<div class="empty">No '+filter+' frames in this run.</div>';return}
 for(const group of groups){
  const section=document.createElement('section');section.className='group';
  const head=document.createElement('div');head.className='grouphead';
  const title=document.createElement('h2');title.textContent=(filter==='flagged'?'Flagged':filter==='cleared'?'Cleared':filter==='errors'?'Disagreements':'Unassessed')+' group '+(group.index+1);
  const meta=document.createElement('span');meta.className='groupmeta';
  meta.textContent=group.frame_count+' frames · '+group.reviewed_count+' reviewed';
  const controls=document.createElement('div');controls.className='groupactions';
  const confirmButton=document.createElement('button');confirmButton.className='confirm';
  const rejectButton=document.createElement('button');rejectButton.className='reject';
  if(filter==='unassessed'){
   confirmButton.textContent='Mark remaining flagged';
   rejectButton.textContent='Mark remaining cleared';
   confirmButton.onclick=()=>groupDecision(group.id,'mark_flagged');
   rejectButton.onclick=()=>groupDecision(group.id,'mark_cleared');
  }else{
   confirmButton.textContent='Confirm remaining';
   rejectButton.textContent='Reject remaining';
   confirmButton.onclick=()=>groupDecision(group.id,'confirm');
   rejectButton.onclick=()=>groupDecision(group.id,'reject');
  }
  confirmButton.disabled=group.reviewed_count===group.frame_count;
  rejectButton.disabled=group.reviewed_count===group.frame_count;
  controls.append(confirmButton,rejectButton);head.append(title,meta,controls);section.append(head);
  const grid=document.createElement('div');grid.className='frames';
  for(const frame of group.frames){
   const disagreement=Boolean(frame.human_classification && frame.human_classification!==frame.model_classification);
   const card=document.createElement('article');card.className='frame'+(frame.human_classification?' human':'')+(disagreement?' error':'');
   const image=document.createElement('img');image.loading='lazy';image.alt='Frame '+frame.frame_id;
   image.src='/api/image/'+encodeURIComponent(frame.frame_key)+'?token='+encodeURIComponent(TOKEN);
   image.tabIndex=0;image.style.cursor='zoom-in';
   image.onclick=()=>openImage(frame.frame_key);
   image.onkeydown=e=>{if(e.key==='Enter'||e.key===' '){e.preventDefault();openImage(frame.frame_key)}};
   const timestamp=document.createElement('div');timestamp.className='time';
   timestamp.textContent='Requested '+time(frame.requested_timestamp)+' · decoded '+time(frame.actual_timestamp);
   const labels=document.createElement('div');labels.className='labels';
   const model=document.createElement('span');model.className='pill '+frame.model_classification;
   model.textContent='Model: '+frame.model_classification;labels.append(model);
   if(frame.human_classification){
    const human=document.createElement('span');human.className='pill human';
    human.textContent='Human: '+frame.human_classification;labels.append(human);
    if(disagreement){const error=document.createElement('span');error.className='pill flagged';error.textContent='Disagreement';labels.append(error)}
   }
   const actions=document.createElement('div');actions.className='actions';
   const confirmFrame=document.createElement('button');confirmFrame.className='confirm';
   const rejectFrame=document.createElement('button');rejectFrame.className='reject';
   if(filter==='unassessed'){
    confirmFrame.textContent='Mark flagged';
    rejectFrame.textContent='Mark cleared';
    confirmFrame.onclick=()=>frameDecision(frame.frame_key,'mark_flagged');
    rejectFrame.onclick=()=>frameDecision(frame.frame_key,'mark_cleared');
   }else{
    confirmFrame.textContent='Confirm';
    rejectFrame.textContent='Reject';
    confirmFrame.onclick=()=>frameDecision(frame.frame_key,'confirm');
    rejectFrame.onclick=()=>frameDecision(frame.frame_key,'reject');
   }
   actions.append(confirmFrame,rejectFrame);
   if(frame.human_classification){
    const clear=document.createElement('button');clear.className='clear';clear.textContent='Clear';
    clear.title='Remove human decision';clear.onclick=()=>clearDecision(frame.frame_key);actions.append(clear);
   }
   card.append(image,timestamp,labels,actions);
   if(frame.reason){const reason=document.createElement('p');reason.className='reason';reason.textContent=frame.reason;card.append(reason)}
   grid.append(card);
  }
  section.append(grid);host.append(section);
 }
}
async function refresh(){
 const previousScroll=window.scrollY;
 data=await api('/api/session');
 $('run').textContent=data.movie_path+' · '+data.scene_title+' · '+time(data.scene_start)+'–'+time(data.scene_end)+' · '+data.model_id+' · '+data.sampling_rate+' · batch '+data.batch_size;
 render();
 window.scrollTo(0,previousScroll);
}
async function frameDecision(key,action){
 try{await api('/api/decisions/'+encodeURIComponent(key),{method:'PUT',body:JSON.stringify({action})});await refresh()}
 catch(e){alert('Could not save human decision: '+e.message)}
}
async function clearDecision(key){
 try{await api('/api/decisions/'+encodeURIComponent(key),{method:'DELETE'});await refresh()}
 catch(e){alert('Could not clear human decision: '+e.message)}
}
async function groupDecision(groupId,action){
 const label=action==='confirm'?'confirm':action==='reject'?'reject':action==='mark_flagged'?'mark flagged':'mark cleared';
 if(!window.confirm(label.toUpperCase()+' all remaining frames in this group? Existing human decisions will be preserved.'))return;
 try{await api('/api/group-decisions',{method:'POST',body:JSON.stringify({group_id:groupId,action})});await refresh()}
 catch(e){alert('Could not save group decision: '+e.message)}
}
$('flaggedTab').onclick=()=>setFilter('flagged');
$('clearedTab').onclick=()=>setFilter('cleared');
$('unassessedTab').onclick=()=>setFilter('unassessed');
$('errorsTab').onclick=()=>setFilter('errors');
function activeFrames(){return (data?.groups?.[filter]||[]).flatMap(group=>group.frames)}
function showImageAt(index){
 const frames=activeFrames();if(!frames.length)return;
 imageIndex=(index+frames.length)%frames.length;
 const frame=frames[imageIndex];
 $('largeImage').src='/api/image/'+encodeURIComponent(frame.frame_key)+'?token='+encodeURIComponent(TOKEN);
 $('largeCaption').textContent=frame.frame_id+' · requested '+time(frame.requested_timestamp)+' · decoded '+time(frame.actual_timestamp)+' · '+(imageIndex+1)+' of '+frames.length;
 $('previousImage').disabled=frames.length<2;$('nextImage').disabled=frames.length<2;
}
function openImage(frameKey){
 const frames=activeFrames();const index=frames.findIndex(frame=>frame.frame_key===frameKey);
 if(index<0)return;showImageAt(index);$('imageDialog').showModal();
}
$('previousImage').onclick=()=>showImageAt(imageIndex-1);
$('nextImage').onclick=()=>showImageAt(imageIndex+1);
$('closeImage').onclick=()=>$('imageDialog').close();
$('imageDialog').addEventListener('keydown',event=>{
 if(event.key==='ArrowLeft'){event.preventDefault();showImageAt(imageIndex-1)}
 if(event.key==='ArrowRight'){event.preventDefault();showImageAt(imageIndex+1)}
});
$('exportReference').onclick=async()=>{
 try{
  const reference=await api('/api/reference');
  const blob=new Blob([JSON.stringify(reference,null,2)],{type:'application/json'});
  const url=URL.createObjectURL(blob);const anchor=document.createElement('a');
  anchor.href=url;anchor.download='human-reference.json';document.body.append(anchor);anchor.click();anchor.remove();
  window.setTimeout(()=>URL.revokeObjectURL(url),1000);
 }catch(e){alert('Could not export ground truth: '+e.message)}
};
refresh().catch(e=>{$('groups').innerHTML='<div class="empty">Unable to load review session: '+esc(e.message)+'</div>'});
</script></body></html>"""
    return page.replace("__TOKEN__", token_json).encode("utf-8")


def create_directed_review_server(session, *, token=None):
    access_token = token or secrets.token_urlsafe(32)
    lock = threading.RLock()

    class Handler(BaseHTTPRequestHandler):
        server_version = "AEyesDirectedReview/1.0"

        def log_message(self, fmt, *args):
            LOGGER.info("directed review server: " + fmt, *args)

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
                    self.send_bytes(200, _page(access_token), "text/html; charset=utf-8")
                return
            if not self.authorized(query=True):
                return
            if parsed.path == "/api/session":
                try:
                    with lock:
                        active = session
                        decisions = load_human_decisions(active)
                        groups = {}
                        for classification in ("flagged", "cleared", "unassessed"):
                            records = review_groups(
                                active,
                                decisions,
                                model_filter=classification,
                                group_size=DEFAULT_REVIEW_GROUP_SIZE,
                            )
                            enriched = []
                            for record in records:
                                members = [
                                    frame for frame in active.frames
                                    if frame.frame_key in record["frame_keys"]
                                ]
                                record["index"] = len(enriched)
                                record["frames"] = [
                                    {
                                        "frame_id": frame.frame_id,
                                        "frame_key": frame.frame_key,
                                        "requested_timestamp": str(frame.requested_timestamp),
                                        "actual_timestamp": str(frame.actual_timestamp),
                                        "model_classification": frame.model_classification,
                                        "human_classification": (
                                            decisions[frame.frame_key].classification
                                            if frame.frame_key in decisions else None
                                        ),
                                        "reason": frame.reason,
                                    }
                                    for frame in members
                                ]
                                enriched.append(record)
                            groups[classification] = enriched
                        error_frames = [
                            frame for frame in active.frames
                            if frame.model_classification in {"flagged", "cleared"}
                            and frame.frame_key in decisions
                            and decisions[frame.frame_key].classification != frame.model_classification
                        ]
                        groups["errors"] = []
                        if error_frames:
                            groups["errors"].append(
                                {
                                    "id": "errors:0",
                                    "index": 0,
                                    "frame_count": len(error_frames),
                                    "reviewed_count": len(error_frames),
                                    "frames": [
                                        {
                                            "frame_id": frame.frame_id,
                                            "frame_key": frame.frame_key,
                                            "requested_timestamp": str(frame.requested_timestamp),
                                            "actual_timestamp": str(frame.actual_timestamp),
                                            "model_classification": frame.model_classification,
                                            "human_classification": decisions[frame.frame_key].classification,
                                            "reason": frame.reason,
                                        }
                                        for frame in error_frames
                                    ],
                                }
                            )
                        counts = {
                            "total": len(active.frames),
                            "flagged": sum(
                                frame.model_classification == "flagged" for frame in active.frames
                            ),
                            "cleared": sum(
                                frame.model_classification == "cleared" for frame in active.frames
                            ),
                            "unassessed": sum(
                                frame.model_classification == "unassessed" for frame in active.frames
                            ),
                            "human_reviewed": len(decisions),
                            "errors": len(error_frames),
                        }
                        self.send_json(
                            200,
                            {
                                "run_id": active.run_id,
                                "movie_path": active.movie_path,
                                "scene_id": active.scene_id,
                                "scene_title": active.scene_title,
                                "scene_start": str(active.scene_start),
                                "scene_end": str(active.scene_end),
                                "model_id": active.model_id,
                                "sampling_rate": active.sampling_rate,
                                "batch_size": active.batch_size,
                                "groups": groups,
                                "counts": counts,
                            },
                        )
                except DirectedReviewError as exc:
                    self.send_json(409, {"error": str(exc)})
                return
            if parsed.path == "/api/reference":
                try:
                    with lock:
                        reference = export_human_reference(session)
                        write_human_reference(session)
                        self.send_json(200, reference)
                except DirectedReviewError as exc:
                    self.send_json(409, {"error": str(exc)})
                return
            if parsed.path.startswith("/api/image/"):
                frame_key = unquote(parsed.path.removeprefix("/api/image/"))
                frame = next((item for item in session.frames if item.frame_key == frame_key), None)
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

        def _read_body(self):
            length = int(self.headers.get("Content-Length", "0"))
            if length <= 0 or length > MAX_BODY:
                raise ValueError("Request body must be between 1 byte and 64 KiB.")
            body = json.loads(self.rfile.read(length))
            if not isinstance(body, dict):
                raise TypeError("Request body must be a JSON object.")
            return body

        def do_PUT(self):
            if not self.authorized():
                return
            path = urlparse(self.path).path
            prefix = "/api/decisions/"
            if not path.startswith(prefix):
                self.send_json(404, {"error": "Not found."})
                return
            frame_key = unquote(path.removeprefix(prefix))
            try:
                body = self._read_body()
                action = body.get("action")
                if action not in {"confirm", "reject", "mark_flagged", "mark_cleared"}:
                    raise ValueError("Action must be confirm, reject, mark_flagged, or mark_cleared.")
                with lock:
                    frame = next((item for item in session.frames if item.frame_key == frame_key), None)
                    if frame is None:
                        raise DirectedReviewError(f"Unknown frame key: {frame_key!r}.")
                    if frame.model_classification == "unassessed":
                        if action not in {"mark_flagged", "mark_cleared"}:
                            raise DirectedReviewError(
                                "Unassessed frames require an explicit Mark flagged or Mark cleared decision."
                            )
                        classification = "flagged" if action == "mark_flagged" else "cleared"
                    else:
                        if action not in {"confirm", "reject"}:
                            raise DirectedReviewError(
                                "Mark flagged/cleared actions are reserved for unassessed frames."
                            )
                        classification = frame.model_classification
                        if action == "reject":
                            classification = "cleared" if classification == "flagged" else "flagged"
                    decision = save_human_classification(session, frame_key, classification)
                self.send_json(
                    200,
                    {
                        "human_classification": decision.classification,
                        "updated_at": decision.updated_at,
                    },
                )
            except (ValueError, TypeError, DirectedReviewError, json.JSONDecodeError) as exc:
                self.send_json(400, {"error": str(exc)})

        def do_POST(self):
            if not self.authorized():
                return
            if urlparse(self.path).path != "/api/group-decisions":
                self.send_json(404, {"error": "Not found."})
                return
            try:
                body = self._read_body()
                group_id = body.get("group_id")
                action = body.get("action")
                if not isinstance(group_id, str) or action not in {
                    "confirm", "reject", "mark_flagged", "mark_cleared"
                }:
                    raise ValueError("A group_id and valid review action are required.")
                with lock:
                    decisions = load_human_decisions(session)
                    records = {
                        record["id"]: record
                        for classification in ("flagged", "cleared", "unassessed")
                        for record in review_groups(
                            session,
                            decisions,
                            model_filter=classification,
                            group_size=DEFAULT_REVIEW_GROUP_SIZE,
                        )
                    }
                    record = records.get(group_id)
                    if record is None:
                        raise DirectedReviewError(f"Unknown review group: {group_id!r}.")
                    is_unassessed_group = record["model_classification"] == "unassessed"
                    if is_unassessed_group and action not in {"mark_flagged", "mark_cleared"}:
                        raise DirectedReviewError(
                            "Unassessed groups require Mark flagged or Mark cleared."
                        )
                    if not is_unassessed_group and action not in {"confirm", "reject"}:
                        raise DirectedReviewError(
                            "Mark flagged/cleared actions are reserved for unassessed groups."
                        )
                    frames_by_key = {frame.frame_key: frame for frame in session.frames}
                    classifications = {}
                    for frame_key in record["frame_keys"]:
                        if frame_key in decisions:
                            continue
                        frame = frames_by_key[frame_key]
                        if is_unassessed_group:
                            classification = "flagged" if action == "mark_flagged" else "cleared"
                        else:
                            classification = frame.model_classification
                            if action == "reject":
                                classification = "cleared" if classification == "flagged" else "flagged"
                        classifications[frame_key] = classification
                    updated = (
                        save_human_classifications(session, classifications)
                        if classifications else {}
                    )
                self.send_json(
                    200,
                    {"updated": len(updated), "preserved_existing_human_decisions": True},
                )
            except (ValueError, TypeError, DirectedReviewError, json.JSONDecodeError) as exc:
                self.send_json(400, {"error": str(exc)})

        def do_DELETE(self):
            if not self.authorized():
                return
            path = urlparse(self.path).path
            prefix = "/api/decisions/"
            if not path.startswith(prefix):
                self.send_json(404, {"error": "Not found."})
                return
            frame_key = unquote(path.removeprefix(prefix))
            try:
                with lock:
                    clear_human_classification(session, frame_key)
                self.send_json(200, {"cleared": True})
            except DirectedReviewError as exc:
                self.send_json(400, {"error": str(exc)})

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    server.review_token = access_token
    return server


def serve_directed_review_session(run_directory: str | Path, *, open_browser: bool = True) -> None:
    session = load_directed_review_session(run_directory)
    server = create_directed_review_server(session)
    url = f"http://127.0.0.1:{server.server_port}/?token={quote(server.review_token)}"
    decisions = load_human_decisions(session)
    print(f"AEyes Directed Scene Review — {session.movie_path}")
    print(f"Scene: {session.scene_title} [{session.scene_start}, {session.scene_end})")
    print(f"Frames: {len(session.frames)} | Human reviewed: {len(decisions)}")
    print("Local-only server; only this computer can connect.")
    print(f"Open: {url}")
    print("Press Ctrl+C here to stop the review server.")
    if open_browser:
        threading.Timer(0.4, webbrowser.open, args=(url,)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping AEyes Directed Scene Review…")
    finally:
        server.shutdown()
        server.server_close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Open the local browser review interface for a directed-scene test run."
    )
    parser.add_argument(
        "run_directory",
        type=Path,
        help="Run directory containing run-manifest.json under the experiment's runs directory.",
    )
    args = parser.parse_args(argv)
    try:
        serve_directed_review_session(args.run_directory)
    except DirectedReviewError as exc:
        parser.error(str(exc))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
