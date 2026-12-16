from __future__ import annotations

import argparse
import json
import logging
import mimetypes
import os
import secrets
import tempfile
import threading
import webbrowser
from decimal import Decimal, InvalidOperation
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlparse

from aeyes.analysis.shot_calibration import (
    REFERENCE_SCHEMA_VERSION,
    ShotCalibrationError,
    create_reference_template,
    load_archive_frames,
)
from aeyes.analysis.shot_detection import (
    ShotDetectionConfig,
    ShotDetectionStatus,
    assess_shot_boundaries,
)

LOGGER = logging.getLogger(__name__)
MAX_BODY = 64 * 1024
IMAGE_TYPES = {"image/jpeg", "image/png", "image/webp"}


def _decimal(value, field):
    try:
        result = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        raise ShotCalibrationError(f"{field} must be a finite decimal timestamp.") from None
    if not result.is_finite():
        raise ShotCalibrationError(f"{field} must be a finite decimal timestamp.")
    return result


def _load_reference(path: Path, manifest: dict) -> dict:
    try:
        reference = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ShotCalibrationError(f"Unable to read hard-cut reference: {exc}") from exc
    if not isinstance(reference, dict):
        raise ShotCalibrationError("Hard-cut reference must be a JSON object.")
    if reference.get("schema_version") != REFERENCE_SCHEMA_VERSION:
        raise ShotCalibrationError("Unsupported hard-cut reference schema version.")
    if reference.get("archive_id") != manifest.get("archive_id"):
        raise ShotCalibrationError("Reference belongs to a different canonical archive.")
    movie = manifest.get("movie", {})
    if reference.get("movie_fingerprint") != movie.get("fingerprint"):
        raise ShotCalibrationError("Reference movie fingerprint does not match this archive.")
    hard_cuts = reference.get("hard_cuts", [])
    false_positives = reference.get("reviewed_false_positives", [])
    if not isinstance(hard_cuts, list) or not isinstance(false_positives, list):
        raise ShotCalibrationError("Reference annotation fields must be JSON arrays.")
    return reference


def _atomic_write(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(
        prefix=f".{path.stem}.", suffix=".tmp", dir=path.parent
    )
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="") as stream:
            json.dump(payload, stream, indent=2, ensure_ascii=False, allow_nan=False)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        Path(temporary).replace(path)
    finally:
        if Path(temporary).exists():
            Path(temporary).unlink()


def _page(token: str) -> bytes:
    page = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>AEyes · Hard-Cut Review</title>
<style>
:root{color-scheme:dark;--bg:#101318;--panel:#191e26;--panel2:#222936;--line:#343d4a;--text:#edf1f7;--muted:#a7b1c0}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--text);font:14px/1.45 system-ui,Segoe UI,sans-serif}
header{position:sticky;top:0;z-index:5;background:#151a21;border-bottom:1px solid var(--line);padding:14px 20px}
h1{font-size:20px;margin:0 0 3px}header p{margin:0;color:var(--muted);overflow-wrap:anywhere}
main{max-width:1700px;margin:auto;padding:16px}.toolbar{display:flex;gap:8px;flex-wrap:wrap;align-items:center;margin-bottom:12px}
button,input{font:inherit;color:var(--text);background:var(--panel2);border:1px solid var(--line);border-radius:7px;padding:8px 11px}
button{cursor:pointer}button:disabled{opacity:.45;cursor:not-allowed}.tab.active{border-color:#85a9d7;background:#263c56}
#summary{color:var(--muted);margin-left:auto;font-variant-numeric:tabular-nums}
#status{color:#9dc7a8;min-width:130px;text-align:right}.help{color:var(--muted);margin:0 0 14px}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(210px,1fr));gap:12px}
.frame{background:var(--panel);border:1px solid var(--line);border-radius:9px;padding:8px;min-width:0}
.frame.hard-cut{border:2px solid #39865d}.frame.false-positive{border:2px solid #a84e4e}.frame.detected{box-shadow:inset 0 3px #c69a4d}
.frame img{display:block;width:100%;aspect-ratio:16/9;object-fit:contain;background:#080a0d;border-radius:5px;cursor:zoom-in}
.time{font-weight:700;font-variant-numeric:tabular-nums;margin:7px 0 3px}
.badges{display:flex;gap:5px;flex-wrap:wrap;min-height:22px;margin:4px 0 8px}
.badge{font-size:11px;border-radius:20px;padding:2px 7px;background:#303a48;color:#dce5f0}
.badge.detected{background:#594727}.badge.hard-cut{background:#244d39}.badge.false-positive{background:#572d30}
.actions{display:flex;gap:6px}.actions button{flex:1;padding:6px 4px;font-size:12px}
button.cut{background:#244d39;border-color:#397b5b}button.reject{background:#572d30;border-color:#a84e4e}
.empty{padding:40px;text-align:center;color:var(--muted);background:var(--panel);border-radius:10px}
dialog{width:min(96vw,1450px);max-width:1450px;max-height:94vh;padding:14px;background:var(--panel);color:var(--text);border:1px solid var(--line);border-radius:10px}
dialog::backdrop{background:rgba(0,0,0,.86)}#large{display:block;max-width:100%;max-height:78vh;margin:auto;object-fit:contain}
.dialogbar{display:flex;align-items:center;gap:10px;flex-wrap:wrap;margin-top:10px}.dialogbar span{color:var(--muted);flex:1}
@media(max-width:650px){main{padding:9px}.grid{grid-template-columns:repeat(2,minmax(0,1fr))}#summary{width:100%;margin:0}.frame{padding:6px}.actions{flex-direction:column}}
</style></head><body>
<header><h1>AEyes · Pass 2 Hard-Cut Review</h1><p id="archive">Loading canonical frame archive…</p></header>
<main>
<div class="toolbar">
<button class="tab active" data-filter="all">All frames</button>
<button class="tab" data-filter="detected">Detector candidates</button>
<button class="tab" data-filter="hard-cut">Selected hard cuts</button>
<button class="tab" data-filter="false-positive">Reviewed non-cuts</button>
<input id="search" type="search" placeholder="Find timestamp…" aria-label="Find timestamp">
<span id="summary">Loading…</span><span id="status">Loading reference…</span>
</div>
<p class="help">Select the first frame of each new shot with <b>Mark hard cut</b>. Detector candidates are highlighted in amber. You can review the detector's candidates separately and mark confirmed non-cuts. Every selection is saved automatically using the frame's exact archive timestamp.</p>
<div id="frames" class="grid"></div>
</main>
<dialog id="viewer"><img id="large" alt="Selected archive frame"><div class="dialogbar">
<button id="previous">← Previous</button><span id="caption"></span><button id="next">Next →</button><button id="close">Close</button>
</div></dialog>
<script>
const TOKEN=__TOKEN__;
const $=id=>document.getElementById(id);
const esc=s=>String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
let data=null,filter='all',query='',viewerIndex=-1;
async function api(path,options={}){const response=await fetch(path,{...options,headers:{'X-AEyes-Token':TOKEN,'Content-Type':'application/json',...(options.headers||{})}});const body=await response.json().catch(()=>({error:'Invalid server response'}));if(!response.ok)throw Error(body.error||'Request failed');return body}
function time(value){const n=Number(value);if(!Number.isFinite(n))return value;const h=Math.floor(n/3600),m=Math.floor(n%3600/60),s=(n%60).toFixed(3);return [String(h).padStart(2,'0'),String(m).padStart(2,'0'),s.padStart(6,'0')].join(':')}
function visibleFrames(){if(!data)return[];return data.frames.filter(frame=>{
 if(filter==='detected'&&!frame.detected)return false;
 if(filter==='hard-cut'&&!frame.hard_cut)return false;
 if(filter==='false-positive'&&!frame.false_positive)return false;
 return !query||time(frame.timestamp).includes(query)||frame.timestamp.includes(query);
})}
function render(){
 if(!data)return;
 const selected=data.frames.filter(x=>x.hard_cut).length,fp=data.frames.filter(x=>x.false_positive).length,det=data.frames.filter(x=>x.detected).length;
 $('summary').textContent=data.frames.length+' frames · '+det+' detector candidates · '+selected+' hard cuts · '+fp+' reviewed non-cuts';
 document.querySelectorAll('.tab').forEach(button=>button.classList.toggle('active',button.dataset.filter===filter));
 const host=$('frames');host.replaceChildren();const frames=visibleFrames();
 if(!frames.length){host.innerHTML='<div class="empty">No frames match this view.</div>';return}
 for(const frame of frames){
  const card=document.createElement('article');card.className='frame'+(frame.hard_cut?' hard-cut':'')+(frame.false_positive?' false-positive':'')+(frame.detected?' detected':'');
  const image=document.createElement('img');image.loading='lazy';image.alt='Archive frame '+frame.index;image.src='/api/image/'+frame.index+'?token='+encodeURIComponent(TOKEN);image.onclick=()=>openViewer(frame.index);
  const stamp=document.createElement('div');stamp.className='time';stamp.textContent=time(frame.timestamp);
  const badges=document.createElement('div');badges.className='badges';
  if(frame.detected)badges.innerHTML+='<span class="badge detected">Detector candidate</span>';
  if(frame.hard_cut)badges.innerHTML+='<span class="badge hard-cut">Verified hard cut</span>';
  if(frame.false_positive)badges.innerHTML+='<span class="badge false-positive">Reviewed non-cut</span>';
  if(!frame.detected&&!frame.hard_cut&&!frame.false_positive)badges.innerHTML='<span class="badge">Unlabeled</span>';
  const actions=document.createElement('div');actions.className='actions';
  const cut=document.createElement('button');cut.className='cut';cut.textContent=frame.hard_cut?'Remove hard cut':'Mark hard cut';cut.onclick=()=>setLabel(frame.timestamp,frame.hard_cut?'unreviewed':'hard_cut');
  actions.append(cut);
  if(frame.detected){const reject=document.createElement('button');reject.className='reject';reject.textContent=frame.false_positive?'Undo non-cut':'Mark not a cut';reject.onclick=()=>setLabel(frame.timestamp,frame.false_positive?'unreviewed':'false_positive');actions.append(reject)}
  card.append(image,stamp,badges,actions);host.append(card);
 }
}
async function setLabel(timestamp,label){
 $('status').textContent='Saving…';
 try{await api('/api/label/'+encodeURIComponent(timestamp),{method:'PUT',body:JSON.stringify({label})});data=await api('/api/session');$('status').textContent='All changes saved';render()}
 catch(error){$('status').textContent='Save failed';alert('Unable to save this selection: '+error.message)}
}
function openViewer(index){viewerIndex=index;updateViewer();$('viewer').showModal()}
function updateViewer(){const frame=data.frames[viewerIndex];if(!frame)return;$('large').src='/api/image/'+frame.index+'?token='+encodeURIComponent(TOKEN);$('caption').textContent='Frame '+frame.index+' · '+time(frame.timestamp)+(frame.hard_cut?' · Verified hard cut':'')+(frame.detected?' · Detector candidate':'')}
function stepViewer(direction){const frames=visibleFrames();if(!frames.length)return;let position=frames.findIndex(x=>x.index===viewerIndex);position=(position+direction+frames.length)%frames.length;viewerIndex=frames[position].index;updateViewer()}
$('previous').onclick=()=>stepViewer(-1);$('next').onclick=()=>stepViewer(1);$('close').onclick=()=>$('viewer').close();
document.querySelectorAll('.tab').forEach(button=>button.onclick=()=>{filter=button.dataset.filter;render()});
$('search').oninput=event=>{query=event.target.value.trim();render()};
async function start(){
 try{data=await api('/api/session');$('archive').textContent=data.movie_path+' · '+data.scene_title+' · '+time(data.scene_start)+'–'+time(data.scene_end)+' · '+data.archive_id;$('status').textContent='All changes saved';render()}
 catch(error){$('archive').textContent='Unable to load archive';$('frames').innerHTML='<div class="empty">'+esc(error.message)+'</div>'}
}
start();
</script></body></html>"""
    return page.replace("__TOKEN__", json.dumps(token)).encode("utf-8")


def create_shot_calibration_server(
    archive_manifest_path,
    reference_path=None,
    *,
    token=None,
    minimum_change_score=0.42,
    maximum_side_change_score=0.14,
    minimum_consistency_ratio=3.0,
):
    """Create a token-protected loopback server for visual hard-cut annotation."""
    manifest, sampled_frames = load_archive_frames(archive_manifest_path)
    manifest_path = Path(archive_manifest_path).expanduser().resolve()
    archive_root = manifest_path.parent
    selected_reference = (
        Path(reference_path).expanduser().resolve()
        if reference_path is not None
        else archive_root / "hard-cut-reference.json"
    )
    if not selected_reference.exists():
        create_reference_template(manifest_path, selected_reference)
    reference = _load_reference(selected_reference, manifest)
    frame_records = manifest["frames"]
    image_paths = []
    timestamps = []
    for index, raw in enumerate(frame_records):
        image_path = (archive_root / raw["image_path"]).resolve()
        image_paths.append(image_path)
        timestamps.append(_decimal(raw["actual_timestamp"], f"frames[{index}].actual_timestamp"))
    if len(sampled_frames) != len(image_paths):
        raise ShotCalibrationError("Loaded image count does not match archive manifest.")

    config = ShotDetectionConfig(
        minimum_change_score=minimum_change_score,
        maximum_side_change_score=maximum_side_change_score,
        minimum_consistency_ratio=minimum_consistency_ratio,
    )
    assessments = assess_shot_boundaries(sampled_frames, config)
    detected = {
        item.transition_timestamp
        for item in assessments
        if item.status == ShotDetectionStatus.TRANSITION and item.transition_timestamp is not None
    }
    timestamp_to_index = {timestamp: index for index, timestamp in enumerate(timestamps)}
    if len(timestamp_to_index) != len(timestamps):
        raise ShotCalibrationError("Archive actual timestamps must be unique.")
    hard_cuts = set()
    for item in reference.get("hard_cuts", []):
        raw_timestamp = item.get("timestamp") if isinstance(item, dict) else item
        timestamp = _decimal(raw_timestamp, "hard_cuts timestamp")
        if timestamp not in timestamp_to_index:
            raise ShotCalibrationError(
                f"Hard-cut timestamp {timestamp} is not an exact archived frame timestamp."
            )
        hard_cuts.add(timestamp)
    false_positives = set()
    for item in reference.get("reviewed_false_positives", []):
        timestamp = _decimal(item, "reviewed_false_positives timestamp")
        if timestamp not in detected:
            raise ShotCalibrationError(
                f"Reviewed false-positive timestamp {timestamp} is not a current detector candidate."
            )
        false_positives.add(timestamp)

    state_lock = threading.RLock()
    state = {
        "hard_cuts": hard_cuts,
        "false_positives": false_positives,
        "reference": reference,
    }
    access_token = token or secrets.token_urlsafe(32)

    def persist():
        with state_lock:
            payload = {
                "schema_version": REFERENCE_SCHEMA_VERSION,
                "archive_id": manifest["archive_id"],
                "movie_fingerprint": manifest.get("movie", {}).get("fingerprint"),
                "scene_id": manifest.get("scene", {}).get("id"),
                "hard_cuts": [
                    {"timestamp": str(value)}
                    for value in sorted(state["hard_cuts"])
                ],
                "reviewed_false_positives": [
                    str(value) for value in sorted(state["false_positives"])
                ],
                "annotation_guidance": (
                    "Hard cuts identify the first archived frame showing the new shot. "
                    "Reviewed false positives are detector candidates confirmed not to be hard cuts."
                ),
            }
            _atomic_write(selected_reference, payload)
            state["reference"] = payload

    def session_payload():
        with state_lock:
            frames = []
            for index, timestamp in enumerate(timestamps):
                frames.append(
                    {
                        "index": index,
                        "timestamp": str(timestamp),
                        "detected": timestamp in detected,
                        "hard_cut": timestamp in state["hard_cuts"],
                        "false_positive": timestamp in state["false_positives"],
                    }
                )
            movie = manifest.get("movie", {})
            scene = manifest.get("scene", {})
            return {
                "archive_id": manifest["archive_id"],
                "movie_path": movie.get("source_path", ""),
                "scene_title": scene.get("title", scene.get("id", "Scene")),
                "scene_start": str(scene.get("start_seconds", "0")),
                "scene_end": str(scene.get("end_seconds", "0")),
                "frames": frames,
                "reference_path": str(selected_reference),
            }

    class Handler(BaseHTTPRequestHandler):
        server_version = "AEyesShotCalibration/1.0"

        def log_message(self, fmt, *args):
            LOGGER.info("hard-cut review: " + fmt, *args)

        def send_bytes(self, status, body, content_type):
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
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
                    self.send_bytes(200, _page(access_token), "text/html; charset=utf-8")
                return
            if not self.authorized(query=True):
                return
            if parsed.path == "/api/session":
                self.send_json(200, session_payload())
                return
            if parsed.path.startswith("/api/image/"):
                try:
                    index = int(parsed.path.removeprefix("/api/image/"))
                    path = image_paths[index]
                except (ValueError, IndexError):
                    self.send_json(404, {"error": "Archive image not found."})
                    return
                kind = mimetypes.guess_type(path.name)[0]
                if kind not in IMAGE_TYPES or not path.is_file():
                    self.send_json(404, {"error": "Archive image is unavailable."})
                    return
                try:
                    self.send_bytes(200, path.read_bytes(), kind)
                except OSError:
                    self.send_json(404, {"error": "Unable to read archive image."})
                return
            self.send_json(404, {"error": "Not found."})

        def do_PUT(self):
            if not self.authorized():
                return
            prefix = "/api/label/"
            path = urlparse(self.path).path
            if not path.startswith(prefix):
                self.send_json(404, {"error": "Not found."})
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if length <= 0 or length > MAX_BODY:
                    raise ValueError("Request body must be between 1 byte and 64 KiB.")
                body = json.loads(self.rfile.read(length))
                if not isinstance(body, dict):
                    raise TypeError("Request body must be a JSON object.")
                timestamp = _decimal(unquote(path.removeprefix(prefix)), "timestamp")
                label = body.get("label")
                if timestamp not in timestamp_to_index:
                    raise ValueError("Timestamp is not an exact archived frame timestamp.")
                if label not in {"hard_cut", "false_positive", "unreviewed"}:
                    raise ValueError("Label must be hard_cut, false_positive, or unreviewed.")
                if label == "false_positive" and timestamp not in detected:
                    raise ValueError("Only accepted detector candidates can be marked as non-cuts.")
                with state_lock:
                    if label == "hard_cut":
                        state["hard_cuts"].add(timestamp)
                        state["false_positives"].discard(timestamp)
                    elif label == "false_positive":
                        state["false_positives"].add(timestamp)
                        state["hard_cuts"].discard(timestamp)
                    else:
                        state["hard_cuts"].discard(timestamp)
                        state["false_positives"].discard(timestamp)
                    persist()
                self.send_json(200, {"saved": True, "timestamp": str(timestamp), "label": label})
            except (ValueError, TypeError, ShotCalibrationError) as exc:
                self.send_json(400, {"error": str(exc)})
            except OSError as exc:
                LOGGER.exception("Unable to save hard-cut reference")
                self.send_json(500, {"error": f"Unable to save hard-cut reference: {exc}"})

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    server.review_token = access_token
    server.reference_path = selected_reference
    server.minimum_change_score = config.minimum_change_score
    server.maximum_side_change_score = config.maximum_side_change_score
    server.minimum_consistency_ratio = config.minimum_consistency_ratio
    return server


def serve_shot_calibration_review(
    archive_manifest_path,
    reference_path=None,
    *,
    open_browser=True,
    minimum_change_score=0.42,
    maximum_side_change_score=0.14,
    minimum_consistency_ratio=3.0,
):
    server = create_shot_calibration_server(
        archive_manifest_path,
        reference_path,
        minimum_change_score=minimum_change_score,
        maximum_side_change_score=maximum_side_change_score,
        minimum_consistency_ratio=minimum_consistency_ratio,
    )
    url = f"http://127.0.0.1:{server.server_port}/?token={quote(server.review_token)}"
    print("AEyes Pass 2 Hard-Cut Review")
    print(f"Archive: {Path(archive_manifest_path).expanduser().resolve()}")
    print(f"Reference: {server.reference_path}")
    print(f"Minimum change score: {minimum_change_score:.3f}")
    print(f"Maximum side change score: {maximum_side_change_score:.3f}")
    print(f"Minimum consistency ratio: {minimum_consistency_ratio:.3f}")
    print("Local-only server; only this computer can connect.")
    print(f"Open: {url}")
    print("Selections are saved automatically. Press Ctrl+C here to stop the review server.")
    if open_browser:
        threading.Timer(0.4, webbrowser.open, args=(url,)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping AEyes hard-cut review…")
    finally:
        server.shutdown()
        server.server_close()


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Open the local visual interface for Pass 2 hard-cut calibration."
    )
    parser.add_argument("--archive-manifest", required=True, type=Path)
    parser.add_argument(
        "--reference",
        type=Path,
        help="Archive-bound reference JSON. Defaults to hard-cut-reference.json beside the archive.",
    )
    parser.add_argument(
        "--minimum-change-score",
        type=float,
        default=0.42,
        help="Candidate score threshold for the review interface (0–1; default: 0.42).",
    )
    parser.add_argument(
        "--maximum-side-change-score",
        type=float,
        default=0.14,
        help="Maximum within-shot change on either side (0–1; default: 0.14).",
    )
    parser.add_argument(
        "--minimum-consistency-ratio",
        type=float,
        default=3.0,
        help="Minimum cross-boundary to within-shot change ratio (default: 3.0).",
    )
    args = parser.parse_args(argv)
    try:
        ShotDetectionConfig(
            minimum_change_score=args.minimum_change_score,
            maximum_side_change_score=args.maximum_side_change_score,
            minimum_consistency_ratio=args.minimum_consistency_ratio,
        )
        serve_shot_calibration_review(
            args.archive_manifest,
            args.reference,
            minimum_change_score=args.minimum_change_score,
            maximum_side_change_score=args.maximum_side_change_score,
            minimum_consistency_ratio=args.minimum_consistency_ratio,
        )
    except (ShotCalibrationError, OSError, ValueError) as exc:
        parser.error(str(exc))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
