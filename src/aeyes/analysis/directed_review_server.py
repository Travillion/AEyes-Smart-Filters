from __future__ import annotations

import argparse
import json
import logging
import mimetypes
import secrets
import shutil
import sqlite3
import tempfile
import threading
import webbrowser
from contextlib import closing
from dataclasses import replace
from decimal import Decimal, InvalidOperation
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import files
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlparse

from aeyes.analysis.directed_blocks import (
    block_draft_payload,
    build_block_draft,
    save_block_draft,
)
from aeyes.analysis.directed_review import (
    DEFAULT_REVIEW_GROUP_SIZE,
    DirectedReviewError,
    LegacyReviewConflict,
    clear_human_classification,
    export_human_reference,
    legacy_review_state,
    load_directed_review_session,
    load_directed_review_session_from_archive,
    load_human_decisions,
    review_groups,
    save_human_classification,
    save_human_classifications,
    write_human_reference,
)
from aeyes.analysis.pass2_models import Pass2Error
from aeyes.analysis.pass2_orchestrator import Pass2RunConfig, run_pass2
from aeyes.analysis.pass2_vision import BoundaryVisionConfig
from aeyes.project.database import connect_database
from aeyes.project.dsa_native import scene_display_name
from aeyes.project.dsa_native_editorial import (
    load_native_block_revision,
    native_block_draft,
    native_block_revisions,
    save_native_block_revision,
)
from aeyes.project.dsa_native_pass2 import (
    create_native_pass2,
    execute_native_pass2,
    native_pass2_runs,
)
from aeyes.project.dsa_native_review import (
    ReviewConflict,
    apply_native_review,
    load_native_review_state,
)
from aeyes.project.native_exports import _filename
from aeyes.project.native_worker import request_cancellation
from aeyes.project.operations import OperationConflictError
from aeyes.project.pass2_editorial import export_pass2_editorial_result
from aeyes.project.snapshot_progress import snapshot_progress_script, snapshot_response
from aeyes.project.snapshots import (
    archived_snapshot,
    snapshot_image,
    stop_snapshot_update,
    update_snapshots,
)
from aeyes.video.sampler import MediaSamplingError

LOGGER = logging.getLogger(__name__)
MAX_BODY = 20 * 1024 * 1024
IMAGE_TYPES = {"image/jpeg", "image/png", "image/webp"}


def _page(token: str, dashboard_url=None) -> bytes:
    page = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>AEyes · Directed Scene Review</title>
<style>
:root{color-scheme:dark;--bg:#101318;--panel:#191e26;--panel2:#222936;--line:#343d4a;--text:#edf1f7;--muted:#a7b1c0}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--text);font:14px/1.45 system-ui,Segoe UI,sans-serif}
header{position:sticky;top:0;z-index:5;background:#151a21;border-bottom:1px solid var(--line);padding:14px 20px}
h1{font-size:20px;margin:0 0 3px}header p{margin:0;color:var(--muted);overflow-wrap:anywhere}
main{max-width:1600px;margin:auto;padding:18px}.toolbar{display:flex;flex-direction:column;align-items:stretch;gap:10px;margin-bottom:14px}
.primary-controls{display:flex;gap:8px;flex-wrap:wrap;align-items:center}.tabs{display:flex;gap:8px;flex-wrap:wrap}.visibility-controls{display:flex;gap:8px;flex-wrap:wrap}button{font:inherit;color:var(--text);background:var(--panel2);border:1px solid var(--line);border-radius:7px;padding:8px 12px;cursor:pointer}
button:disabled{opacity:.45;cursor:not-allowed}.tab.active{border-color:#85a9d7;background:#263c56}
button.confirm,button.review-clear{background:#244d39;border-color:#397b5b}button.review-flag{background:#572d30;border-color:#a84e4e}
.primary-controls > button#manifestButton{margin-left:0;padding:10px 18px}.tab[data-filter="blocks"]{margin-left:auto}.summary{color:var(--muted);font-size:13px;width:100%}.review-legend{display:flex;gap:14px;flex-wrap:wrap;width:100%;color:var(--muted);font-size:12px}.review-legend span{display:inline-flex;align-items:center;gap:6px}.legend-mark{display:inline-block;width:13px;height:13px;border:1px solid var(--line);border-radius:3px}.legend-mark.agreement{border-left:4px solid #3f9b68}.legend-mark.disagreement{border-left:4px solid #d65b5b}.legend-mark.neutral{background:#11161d}.legend-mark.window{border-top:4px solid #d2a85d}
.metrics{background:var(--panel);border:1px solid var(--line);border-radius:10px;padding:14px;margin:14px 0 18px}
.metrics h2{font-size:16px;margin:0 0 10px}.metric-grid{display:grid;grid-template-columns:repeat(4,minmax(120px,1fr));gap:9px}
.metric{background:#11161d;border-radius:8px;padding:10px}.metric strong{display:block;font-size:22px;font-variant-numeric:tabular-nums}
.metric span{color:var(--muted);font-size:12px}.metric-sub{margin-top:10px;color:var(--muted);font-size:12px}
.group{background:var(--panel);border:1px solid var(--line);border-radius:10px;margin:14px 0;padding:14px}
.grouphead{display:flex;align-items:center;gap:10px;flex-wrap:wrap;margin-bottom:12px}.grouphead h2{font-size:15px;margin:0}
.groupmeta{color:var(--muted);font-size:12px}.groupactions{display:flex;flex-wrap:wrap;align-items:center;gap:8px;margin-left:auto}
.thumbnail-toolbar{display:flex;align-items:center;justify-content:space-between;gap:4px;padding-bottom:5px;font-size:12px}
.thumbnail-toolbar button{padding:4px 6px}.thumbnail-toolbar label{display:flex;align-items:center;gap:3px}
.thumbnail-selected{outline:2px solid #a8c8ff;outline-offset:2px}
#selectedFrames{max-width:1564px;margin:10px auto 0;padding:8px 10px;border:1px solid #54749c;border-radius:8px;background:#222d3d}
.selection-actions{display:flex;align-items:center;flex-wrap:wrap;gap:6px}
.selection-actions>span{font-weight:700;white-space:nowrap;margin-right:4px}
.selection-actions button{padding:5px 9px}
#selectedFrames details{margin:6px 0 0;padding:5px 8px}
#reviewFeedback{max-width:1564px;margin:6px auto 0}
#reviewFeedback:empty{display:none}
#largeImage[hidden]{display:none}
.frames{display:grid;grid-template-columns:repeat(auto-fill,minmax(190px,1fr));gap:12px}
.frame{background:#11161d;border:1px solid var(--line);border-radius:8px;padding:8px;min-width:0}
.frame.human{border-color:#7396c5}.frame.agreement{border-left:4px solid #3f9b68}.frame.disagreement{border-left:4px solid #d65b5b}.frame.window-start{border-top:4px solid #d2a85d}
.frame img{display:block;width:100%;aspect-ratio:16/9;object-fit:contain;background:#080a0d;border-radius:5px}
.time{font-variant-numeric:tabular-nums;font-weight:650;margin-top:7px}.labels{display:flex;gap:6px;flex-wrap:wrap;margin:5px 0 8px}
.pill{font-size:11px;padding:2px 7px;border-radius:20px;background:#303a48;color:#dce5f0}
.pill.flagged{background:#563235}.pill.cleared{background:#284638}.pill.window{background:#594727}
.actions{display:flex;gap:6px}.actions button{flex:1;padding:6px 5px;font-size:12px}
.reason{color:var(--muted);font-size:12px;margin:7px 0 0;max-height:3.6em;overflow:auto}
.block-timeline{background:var(--panel);border:1px solid var(--line);border-radius:10px;padding:14px;margin:14px 0}.timeline-track{height:34px;position:relative;background:#303844;border-radius:6px;margin:14px 0}.timeline-segment{position:absolute;top:0;height:100%;min-width:4px;cursor:pointer;border:1px solid rgba(255,255,255,.22);border-radius:4px}.timeline-segment.sequence{background:#286d49}.timeline-segment.gap{background:#657080}.timeline-segment.unresolved{background:#9a6331}.timeline-segment.excluded{background:#9b5558}.block-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(320px,1fr));gap:12px}.block-card{background:#11161d;border:1px solid var(--line);border-radius:9px;padding:10px;scroll-margin-top:90px}.block-cardhead{display:flex;justify-content:space-between;gap:8px}.thumbstrip{display:flex;gap:6px;overflow-x:auto;padding:4px 0 8px}.thumb{flex:0 0 112px;width:112px;cursor:zoom-in;background:#080a0d;border:1px solid var(--line);border-radius:5px;padding:3px;color:var(--muted);text-align:left}.thumb img{display:block;width:100%;height:62px;object-fit:contain}.thumb span,.block-meta{display:block;color:var(--muted);font-size:11px;margin-top:4px}.block-gap{display:block;background:#11161d;border:1px solid var(--line);border-radius:8px;padding:10px;margin:10px 0}.block-section-title{display:flex;justify-content:space-between;gap:10px;flex-wrap:wrap}.block-unresolved{border-left:4px solid #b8793c}.block-excluded{border-left:4px solid #b85c61}.scene-player{margin-top:12px;padding:12px;background:#11161d;border:1px solid var(--line);border-radius:8px}.scene-player video{display:block;width:100%;max-height:70vh;background:#000;border-radius:6px;margin-top:8px}.scene-player a{color:#a9c8f0;font-size:12px}.evidence-table{width:100%;border-collapse:collapse;margin:8px 0;font-size:12px}.evidence-table th,.evidence-table td{text-align:left;padding:5px 8px;border-bottom:1px solid var(--line);font-variant-numeric:tabular-nums}.evidence-table th{color:var(--muted)}details{margin:8px 0;padding:7px;background:#151a21;border:1px solid var(--line);border-radius:6px}summary{cursor:pointer;font-weight:600}pre{white-space:pre-wrap;overflow-wrap:anywhere;max-height:220px;overflow:auto;color:var(--muted);font-size:11px}.sequence-frames{display:flex;gap:8px;overflow-x:auto;padding:4px 0 8px}.sequence-frame{flex:0 0 124px;min-width:124px}.sequence-frame .thumb{width:100%}.sequence-frame label{display:flex;align-items:center;gap:5px;font-size:11px;color:var(--muted);padding:4px 2px}.sequence-frame input{accent-color:#b85c61}@media(max-width:700px){.block-grid{grid-template-columns:1fr}}
.editorial-frame-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(145px,1fr));gap:9px}
.editorial-frame{min-width:0;background:#11161d;border:1px solid var(--line);border-radius:8px;padding:7px}
.editorial-frame.cut{opacity:.7;border-color:#8b5559}.editorial-frame.keep{opacity:1;border-color:#397b5b}
.editorial-image{display:block;width:100%;padding:0;background:#080a0d;border:0;cursor:zoom-in}
.editorial-image img{display:block;width:100%;aspect-ratio:16/9;object-fit:contain;border-radius:4px;transition:opacity .12s}.image-hidden{opacity:0!important}
.editorial-time{font-weight:650;font-variant-numeric:tabular-nums;margin-top:6px}
.editorial-meta{font-size:10px;color:var(--muted);margin:3px 0 6px;overflow-wrap:anywhere}
.editorial-toggle{width:100%;padding:6px;font-size:11px;font-weight:700}
.editorial-toggle.cut{background:#542f33;border-color:#a85c62}.editorial-toggle.keep{background:#244d39;border-color:#397b5b}
.editorial-override{font-size:10px;color:#d2a85d;margin-top:4px;text-align:center}
.timeline-segment.cut{background:#a85c62}.timeline-segment.keep{background:#397b5b}
.cut-swatch,.keep-swatch{display:inline-block;width:12px;height:12px;border-radius:3px;vertical-align:middle}
.cut-swatch{background:#a85c62;opacity:.7}.keep-swatch{background:#397b5b}
@media(max-width:700px){.editorial-frame-grid{grid-template-columns:repeat(2,minmax(0,1fr))}}
.empty{padding:40px;text-align:center;color:var(--muted);background:var(--panel);border-radius:10px}
dialog#imageDialog{width:min(96vw,1500px);max-width:1500px;max-height:94vh;padding:14px;background:var(--panel);color:var(--text);border:1px solid var(--line);border-radius:10px}
dialog#imageDialog::backdrop{background:rgba(0,0,0,.86)}#largeImage[hidden]{display:none}#largeImage{display:block;max-width:100%;max-height:76vh;margin:auto;object-fit:contain}
.dialogbar{display:flex;align-items:center;gap:10px;flex-wrap:wrap;margin-top:10px}#largeCaption{color:var(--muted);flex:1;min-width:220px}
@media(max-width:700px){main{padding:10px}.metric-grid{grid-template-columns:repeat(2,minmax(0,1fr))}.groupactions{width:100%;margin-left:0}.groupactions button{flex:1}#manifestButton{margin-left:0}}
</style></head><body>
<header><h1>AEyes · Directed Scene Review</h1><p id="run">Loading canonical image archive…</p>
<div id="selectedFrames" role="region" aria-label="Selected frames" hidden></div>
<p class="summary" id="reviewKeys"><kbd>F</kbd> Flag · <kbd>C</kbd> Clear · <kbd>R</kbd> Reset review · <kbd>V</kbd> Toggle snapshot · <kbd>X</kbd> Deselect all</p>
<p class="summary" id="reviewFeedback" role="status"></p></header>
<main>
<div class="toolbar"><div class="primary-controls"><div class="tabs">
<button class="tab active" data-filter="all">All images</button>
<button class="tab" data-filter="flagged">All flagged</button>
<button class="tab" data-filter="cleared">All cleared</button>
<button class="tab" data-filter="errors">Errors</button>
</div>
<button id="manifestButton">Load model manifest…</button><button class="tab" data-filter="blocks">Block Builder</button><input id="manifestFile" type="file" accept=".json,application/json" hidden></div>
<div class="visibility-controls"><button id="toggleAllFrames">Conceal all images</button><button id="toggleFlaggedFrames">Conceal flagged images</button></div>
<span class="summary" id="summary">Loading classifications…</span><div class="review-legend"><span><i class="legend-mark agreement"></i>Model and human agree</span><span><i class="legend-mark disagreement"></i>Model and human disagree</span><span><i class="legend-mark neutral"></i>Not yet comparable</span><span><i class="legend-mark window"></i>Model window start</span></div></div>
<section class="metrics" id="metrics"><h2>Model performance against human review</h2><div id="metricContent">Load a model manifest and review frames to calculate performance.</div></section>
<div id="groups"></div></main>
<dialog id="imageDialog"><img id="largeImage" alt="Snapshot unavailable"><div class="dialogbar">
<button id="previousImage">← Previous</button><span id="largeCaption"></span><button id="nextImage">Next →</button><button id="closeImage">Close</button>
</div><div class="actions" id="largeActions"></div>
<p class="summary" id="largeReviewFeedback" role="status"></p></dialog>
<script>
__SNAPSHOT_PROGRESS__
__THUMBNAIL_SELECTION__
__REVIEW_SHORTCUTS__
const TOKEN=__TOKEN__;
let data=null,filter='all',imageIndex=0,editorialOverrides={};
const selection = new ThumbnailSelection();
const visibility = {review:new ThumbnailVisibility(),blocks:new ThumbnailVisibility(true)};
let displayedThumbnails=[], selectionWidgets=[], reviewPending=false, activeThumbnailKey=null;
const reviewCommands = {
 f: ['flag', 'Flag selected'],
 c: ['clear', 'Clear selected'],
 r: ['reset', 'Reset selected reviews'],
};

const $=id=>document.getElementById(id);
const esc=s=>String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
function time(s){let n=Number(s);if(!Number.isFinite(n))return s;let h=Math.floor(n/3600),m=Math.floor(n%3600/60),v=(n%60).toFixed(3);return [h,m,v].map((x,i)=>String(x).padStart(i===2?6:2,'0')).join(':')}
async function api(path,opt={}){let r=await fetch(path,{...opt,headers:{'X-AEyes-Token':TOKEN,'Content-Type':'application/json',...((data?.review_version||data?.legacy_review_version) ? {'X-AEyes-Review-Version':data.review_version||data.legacy_review_version} : {}),...(opt.headers||{})}});let b=await r.json().catch(()=>({error:'Invalid response'}));if(!r.ok)throw Error(b.error||'Request failed');return b}
function control(parent,label,action){
 const button=document.createElement('button');
 button.textContent=label;
 button.onclick=action;
 parent.append(button);
 return button;
}
function setFilter(next){
 if(next!==filter){
  selection.clear();activeThumbnailKey=null;displayedThumbnails=[];selectionWidgets=[];
  setReviewFeedback('');
 }
 filter=next;
 document.querySelectorAll('.tab').forEach(x=>x.classList.toggle('active',x.dataset.filter===filter));
 render();
}
function currentVisibility(){return visibility[filter==='blocks'?'blocks':'review']}
function updateVisibilityControls(){
 const state=currentVisibility(),all=$('toggleAllFrames'),flagged=$('toggleFlaggedFrames');
 all.textContent=state.hideAll?'Reveal all images':'Conceal all images';
 flagged.textContent=state.hideFlagged?'Reveal flagged images':'Conceal flagged images';
 flagged.disabled=state.hideAll;
 all.onclick=()=>{state.toggleAll();updateThumbnails()};
 flagged.onclick=()=>{state.toggleFlagged(displayedThumbnails);updateThumbnails()};
}
function updateThumbnails(){
 updateVisibilityControls();
 for(const thumb of displayedThumbnails) thumb.update();
 for(const update of selectionWidgets) update();
}
function setThumbnailVisibility(keys,concealed){
 currentVisibility().set(keys,concealed);
 updateThumbnails();
 if($('imageDialog').open)updateLargeImageVisibility();
}
function deselectThumbnails(){
 const y=window.scrollY;
 selection.clear();updateThumbnails();
 window.scrollTo(window.scrollX,y);
}
function thumbnail(card, frame, flagged, group, keys, view, revision){
 const key=frame.frame_key, state=visibility[view];
 card.dataset.thumbnailKey=key;
 const toolbar=document.createElement('div');toolbar.className='thumbnail-toolbar';
 const label=document.createElement('label'), checkbox=document.createElement('input');
 checkbox.type='checkbox';
 checkbox.setAttribute('aria-label','Select frame '+frame.frame_id);
 label.append(checkbox,' Select');toolbar.append(label);
 checkbox.onclick=event=>{
  selection.toggle(key,checkbox.checked,event.shiftKey,group,keys);
  updateThumbnails();
 };
 const toggle=control(toolbar,'',()=>setThumbnailVisibility([key],!state.concealed(key,flagged)));
 const open=control(card,'',()=>view==='review'?openImage(key):openBlockImage(key));
 open.className='editorial-image';
 open.setAttribute('aria-label','Open frame '+frame.frame_id);
 const image=document.createElement('img');
 image.loading='lazy';image.alt='Snapshot unavailable · '+frame.frame_id;
 open.append(image);card.prepend(toolbar);
 displayedThumbnails.push({key,flagged,update(){
  const hidden=state.concealed(key,flagged);
  const label=(hidden?'Reveal':'Conceal')+' image';
  toggle.textContent=hidden?'Reveal':'Conceal';
  shortcutHint(toggle,'V',label);
  toggle.setAttribute('aria-label',label+' for '+frame.frame_id);
  checkbox.checked=selection.keys.has(key);
  card.classList.toggle('thumbnail-selected',checkbox.checked);
  open.disabled=hidden;
  image.classList.toggle('image-hidden',hidden);
  if(hidden)image.removeAttribute('src');
  else if(!image.hasAttribute('src'))image.src=snapshotUrl(key,view,revision);
 }});
}
function groupThumbnailControls(parent,keys){
 const state=currentVisibility();
 control(parent,'Select all in group',()=>{selection.select(keys);updateThumbnails()});
 const toggle=control(parent,'',()=>{
  state.set(keys,toggle.dataset.reveal!=='true');
  updateThumbnails();
 });
 const keySet=new Set(keys);
 const members=displayedThumbnails.filter(thumb=>keySet.has(thumb.key));
 selectionWidgets.push(()=>{
  const reveal=members.every(thumb=>state.concealed(thumb.key,thumb.flagged));
  toggle.dataset.reveal=String(reveal);
  toggle.textContent=reveal?'Reveal group images':'Conceal group images';
 });
}
function selectedThumbnailControls(view,revision){
 const panel=$('selectedFrames');
 const toolbar=document.createElement('div');toolbar.className='selection-actions';
 panel.replaceChildren(toolbar);
 const counter=document.createElement('span');counter.setAttribute('role','status');toolbar.append(counter);
 const conceal=control(toolbar,'Conceal selected',()=>setThumbnailVisibility(selection.keys,true));
 const reveal=control(toolbar,'Reveal selected',()=>setThumbnailVisibility(selection.keys,false));
 const actions=[];
 if(view==='review'){
  for(const [key,[action,label]] of Object.entries(reviewCommands)){
   const button=shortcutHint(control(toolbar,label,()=>selectedDecision(action,label)),key.toUpperCase());
   if(action!=='reset')button.className='review-'+action;
   actions.push(button);
  }
 }
 shortcutHint(control(toolbar,'Deselect all',deselectThumbnails),'X');
 let snapshots;
 if(data.manages_snapshots){
  const options=document.createElement('details');
  const summary=document.createElement('summary');
  summary.textContent='Selected snapshots';
  snapshots=snapshotControls(options,()=>[...selection.keys],view,revision);
  options.prepend(summary);
  panel.append(options);
 }
 selectionWidgets.push(()=>{
  panel.hidden=!selection.keys.size;
  counter.textContent=selection.keys.size+' selected';
  conceal.disabled=reveal.disabled=!selection.keys.size;
  const canConceal=displayedThumbnails.some(thumb=>
   selection.keys.has(thumb.key)&&!currentVisibility().concealed(thumb.key,thumb.flagged));
  shortcutHint(canConceal?conceal:reveal,'V');
  const other=canConceal?reveal:conceal;
  other.title=other.textContent;other.removeAttribute('aria-keyshortcuts');
  for(const button of actions)button.disabled=!selection.keys.size||reviewPending;
  snapshots?.syncButtons();
 });
}
let snapshotRefresh=0;
function snapshotUrl(key,view='review',revision){
 const query=new URLSearchParams({token:TOKEN,view,v:snapshotRefresh});
 if(revision)query.set('revision',revision);
 return '/api/image/'+encodeURIComponent(key)+'?'+query;
}
function snapshotControls(parent,keys,view,revision){
 const selected=typeof keys==='function';
 const targets=selected?keys:()=>keys;
 if(!data.manages_snapshots||(!selected&&!keys.length))return;
 let busy=false;
 const controls=document.createElement('div');controls.className='groupactions';
 const decoder=document.createElement('select');decoder.setAttribute('aria-label','Snapshot decoder');
 for(const [value,label] of [['d3d11va','Hardware (D3D11VA)'],['software','Software']]){
  const option=document.createElement('option');option.value=value;option.textContent=label;decoder.append(option);
 }
 const label=document.createElement('label');label.textContent='Snapshot decoder ';label.append(decoder);controls.append(label);
 const status=document.createElement('span');status.setAttribute('role','status');
 controls.syncButtons=()=>controls.querySelectorAll('button').forEach(button=>{
  if(!button.dataset.snapshotAction)return;
  button.disabled=busy||!targets().length;
 });
 for(const [action,title] of [['regenerate',selected?'Regenerate selected snapshots':'Regenerate frames'],
                              ['delete',selected?'Delete selected snapshots':'Delete frames']]){
  const button=document.createElement('button');button.textContent=title;controls.append(button);
  button.dataset.snapshotAction=action;
  button.onclick=async()=>{
   const targetKeys=targets();
   if(!targetKeys.length)return;
   if(action==='delete'&&!confirm('Delete the selected frame snapshots from all project views? This removes stored images. Use Conceal to hide them instead.'))return;
   busy=true;controls.syncButtons();
   try{
    const body={keys:targetKeys,view,revision,action,decoder:decoder.value,confirmed:action==='delete'};
    if(action==='regenerate'){
     await regenerateWithProgress('/api/snapshots',TOKEN,body,status,ids=>{
      snapshotRefresh++;
      refreshSnapshots(document,{ids});
     });
    }else{
     status.textContent='Deleting snapshots…';
     const result=await api('/api/snapshots',{method:'POST',body:JSON.stringify(body)});
     status.textContent=result.changed+' snapshots updated.';
     snapshotRefresh++;
     refreshSnapshots(document);
    }
   }catch(error){showSourceFailure(status,error.message,__DASHBOARD_URL__)}
   finally{
    busy=false;controls.syncButtons();
   }
  };
 }
 controls.append(status);parent.prepend(controls);return controls;
}
function refreshSnapshots(parent,scope){
 parent.querySelectorAll('img[src]').forEach(img=>{
  const url=new URL(img.src);
  if(!url.pathname.startsWith('/api/image/'))return;
  if(scope&&!scope.ids.includes(decodeURIComponent(url.pathname.split('/').pop())))return;
  url.searchParams.set('v',snapshotRefresh);
  img.src=url;
 });
}
window.addEventListener('focus',()=>{
 if(data?.manages_snapshots){snapshotRefresh++;refreshSnapshots(document)}
});
function metric(value){return value===null||value===undefined?'N/A':(value*100).toFixed(1)+'%'}
function renderMetrics(){
 if(data.model_id==='No model loaded'){$('metricContent').textContent='Load a model run manifest to calculate performance against the human review.';return}
 const c=data.counts,m=data.metrics;
 $('metricContent').innerHTML='<div class="metric-grid">'+
 [['True hits',c.true_hits],['True rejections',c.true_rejections],['False positives',c.false_positives],['False negatives',c.false_rejections]].map(x=>'<div class="metric"><strong>'+x[1]+'</strong><span>'+x[0]+'</span></div>').join('')+
 '</div><div class="metric-sub">Human review coverage: '+c.human_reviewed+' / '+c.total+' ('+metric(c.review_coverage)+') · Evaluated model frames: '+c.evaluated+' · Model unassessed: '+c.model_unassessed+
 '<br>Accuracy: '+metric(m.accuracy)+' · Precision: '+metric(m.precision)+' · Recall: '+metric(m.recall)+' · Specificity: '+metric(m.specificity)+' · F1: '+metric(m.f1)+
 '<br>Metrics compare the current model run with human labels. Unreviewed frames and model-unassessed frames are excluded from the confusion matrix.</div>';
}
function render(){
 if(!data)return;renderMetrics();updateVisibilityControls();
 $('reviewKeys').hidden=filter==='blocks';
 $('selectedFrames').hidden=true;
 if(filter==='blocks'){ $('groups').innerHTML='<div class="empty">Building block preview…</div>';loadBlockBuilder();return; }
 const c=data.counts;$('summary').textContent=c.flagged+' flagged · '+c.cleared+' cleared · '+c.unassessed+' model-unassessed · '+c.human_reviewed+'/'+c.total+' human reviewed · '+c.errors+' disagreements';
 const host=$('groups');host.replaceChildren();const groups=data.groups[filter]||[];
 displayedThumbnails=[];selectionWidgets=[];
 selection.retain(activeFrames().map(frame=>frame.frame_key));
 if(!groups.length){host.innerHTML='<div class="empty">No frames in this view.</div>';return}
 for(const group of groups){
  const visibleFrames=group.frames;
  if(!visibleFrames.length)continue;
  
  const section=document.createElement('section');section.className='group';
  const head=document.createElement('div');head.className='grouphead';
  const title=document.createElement('h2');title.textContent=(filter==='all'?'Chronological group ':filter==='flagged'?'Flagged group ':filter==='errors'?'Disagreements':'Cleared group ')+(group.index+1);
  const meta=document.createElement('span');meta.className='groupmeta';meta.textContent=visibleFrames.length+' frames · '+group.reviewed_count+' reviewed';
  const controls=document.createElement('div');controls.className='groupactions';
  const flagButton=control(controls,'Flag remaining',()=>groupDecision(group.id,'flag'));
  const clearButton=control(controls,'Clear remaining',()=>groupDecision(group.id,'clear'));
  flagButton.className='review-flag';clearButton.className='review-clear';
  flagButton.disabled=clearButton.disabled=group.reviewed_count===group.frame_count;
  const keys=visibleFrames.map(frame=>frame.frame_key);
  head.append(title,meta,controls);section.append(head);
  const grid=document.createElement('div');grid.className='frames';
  for(const frame of visibleFrames){
   const card=document.createElement('article');card.className='frame'+(frame.human_classification?' human':'')+(frame.review_status==='agreement'?' agreement':frame.review_status==='disagreement'?' disagreement':'')+(frame.window_start?' window-start':'');
   thumbnail(card,frame,(frame.human_classification||frame.model_classification)==='flagged',group.id,keys,'review');
   const timestamp=document.createElement('div');timestamp.className='time';timestamp.textContent='Requested '+time(frame.requested_timestamp)+' · decoded '+time(frame.actual_timestamp);
   const labels=document.createElement('div');labels.className='labels';const model=document.createElement('span');model.className='pill '+frame.model_classification;model.textContent='Model: '+frame.model_classification;labels.append(model);
   if(frame.window_start){const window=document.createElement('span');window.className='pill window';window.textContent='Window '+(frame.batch_index+1);labels.append(window)}
   if(frame.human_classification){const human=document.createElement('span');human.className='pill '+frame.human_classification;human.textContent='Human: '+frame.human_classification;labels.append(human)}
   const actions=document.createElement('div');actions.className='actions';
   reviewActions(actions,frame);
   card.append(timestamp,labels,actions);if(frame.reason){const reason=document.createElement('p');reason.className='reason';reason.textContent=frame.reason;card.append(reason)}grid.append(card);
  }
  section.append(grid);
  groupThumbnailControls(controls,keys);
  if(filter==='all')snapshotControls(head,visibleFrames.map(frame=>frame.frame_key),'review',null);
  host.append(section);
 }
 if(!host.childElementCount)host.innerHTML='<div class="empty">No frames in this view.</div>';
 snapshotControls(host,activeFrames().map(frame=>frame.frame_key),'review',null);
 selectedThumbnailControls('review');
 updateThumbnails();
}
async function refresh(){const y=window.scrollY;data=await api('/api/session');$('manifestButton').hidden=Boolean(data.review_version);$('run').textContent=data.movie_path+' · '+data.scene_title+' · '+time(data.scene_start)+'–'+time(data.scene_end)+' · '+data.model_id+' · '+data.sampling_rate+' · batch '+data.batch_size;render();window.scrollTo(0,y)}
function blockThumbs(keys,frameMap){
 let html='<div class="thumbstrip">';
 for(const key of keys){
  const frame=frameMap.get(key);
  if(!frame)continue;
  html+='<button class="thumb" data-frame-key="'+esc(key)+'"><img loading="lazy" src="'+esc(snapshotUrl(key,'blocks',savedNativeBuild?.revision_id))+'" alt="Snapshot unavailable · '+esc(frame.frame_id)+'"><span>'+time(frame.requested_timestamp)+'</span></button>';
 }
 return html+'</div>';
}
function blockTimeline(d){
 const runs=[];
 for(const frame of d.frames){
  const last=runs[runs.length-1];
  if(!last||last.status!==frame.editorial_status)runs.push({status:frame.editorial_status,frames:[frame]});
  else last.frames.push(frame);
 }
 const sceneStart=Number(data.scene_start),span=Math.max(.001,Number(data.scene_end)-sceneStart);
 let html='<section class="block-timeline"><h2>Scene timeline</h2><div class="block-meta">'+time(data.scene_start)+' – '+time(data.scene_end)+' · '+runs.length+' contiguous runs</div><div class="timeline-track">';
 for(const run of runs){
  const first=run.frames[0],last=run.frames[run.frames.length-1];
  const end=Number(last.end_timestamp);
  const left=Math.max(0,(Number(first.requested_timestamp)-sceneStart)/span*100);
  const width=Math.max(.25,(end-Number(first.requested_timestamp))/span*100);
  html+='<span class="timeline-segment '+run.status+'" style="left:'+left+'%;width:'+width+'%" title="'+run.status.toUpperCase()+' · '+time(first.requested_timestamp)+' – '+time(end)+'"></span>';
 }
 return html+'</div><div class="timeline-legend"><span class="cut-swatch"></span> Cut (70% opacity)　 <span class="keep-swatch"></span> Keep (full opacity)</div></section>';
}
let savedNativeBuild=null,blockThresholds={},blockMembership={},blockLoad=0;
async function loadBlockBuilder(){
 const loadVersion=++blockLoad;
 updateVisibilityControls();
 try{
  const native=Boolean(data.review_version),readOnly=Boolean(savedNativeBuild);
  const result=savedNativeBuild||await api('/api/blocks',{method:'POST',body:JSON.stringify({editorial_overrides:editorialOverrides,save:false})});
  if(filter!=='blocks'||loadVersion!==blockLoad)return;
  const d=result.draft,host=$('groups'),frames=allArchiveFrames();
  const keys=d.frames.map(frame=>frame.frame_key);
  displayedThumbnails=[];selectionWidgets=[];
  selection.retain(keys);
  if(!readOnly)editorialOverrides=d.editorial_overrides||{};
  const settings=readOnly?result.block_thresholds:blockThresholds;
  if(native&&!readOnly){
   const membership=Object.fromEntries(d.blocks.map(block=>[block.block_id,JSON.stringify(block.frame_keys)]));
   for(const id of Object.keys(settings))if(membership[id]!==blockMembership[id])delete settings[id];
   blockMembership=membership;
  }
  const frameByKey=new Map(frames.map(frame=>[frame.frame_key,frame]));
  let frameHtml='';
  for(const item of d.frames){
   const frame=frameByKey.get(item.frame_key);if(!frame)continue;
   const status=item.editorial_status;
   frameHtml+='<article class="editorial-frame '+status+'" data-editorial-frame="'+esc(item.frame_key)+'">'+
    '<div class="editorial-time">'+time(item.requested_timestamp)+'</div>'+
    '<div class="editorial-meta">Content: '+esc(item.content_classification)+' · '+(item.decision_source==='human'?'Human review':'Model')+'</div>'+
    '<button class="editorial-toggle '+status+'" data-toggle-frame="'+esc(item.frame_key)+'" '+(readOnly?'disabled':'')+'>'+
    (readOnly?status.toUpperCase():(status==='cut'?'CUT · click to KEEP':'KEEP · click to CUT'))+'</button>'+
    (item.editorial_override?'<div class="editorial-override">Editorial override</div>':'')+'</article>';
  }
  let blockHtml='';
  d.blocks.forEach((block,index)=>{
   const duration=Math.max(0,Number(block.end_timestamp)-Number(block.start_timestamp));
   blockHtml+='<article class="block-card"><div class="block-cardhead"><h3>Pass 2 window '+(index+1)+'</h3><span class="pill flagged">'+block.frame_keys.length+' frames</span></div>'+
    '<div class="block-meta">'+time(block.start_timestamp)+' – '+time(block.end_timestamp)+' · '+duration.toFixed(3)+' sec</div>'+
    '<div class="block-meta">'+block.model_only_count+' model-only · '+block.human_overridden_count+' human-reviewed · '+block.editorial_override_count+' editorial overrides</div>'+
    (native?'<label class="block-meta">Scene-cut threshold <input type="number" min="0" step="any" data-threshold="'+esc(block.block_id)+'" value="'+esc(settings[block.block_id]??'')+'" '+(readOnly?'disabled':'')+'></label>':'<div class="block-meta">Window membership is represented by the chronological cut frames above.</div>')+'</article>';
  });
  const cutCount=d.cut_frame_keys.length,keepCount=d.keep_frame_keys.length,overrideCount=Object.keys(d.editorial_overrides).length;
  const visibleFrameCount=d.frames.length;
  const revisionNotice=readOnly?'<p>Saved revision '+d.revision+(result.historical?' · Earlier analysis or review':'')+'</p>':'';
  host.innerHTML='<section class="metrics"><h2>Block Builder · Editorial decisions</h2>'+revisionNotice+'<div class="metric-grid">'+
   '<div class="metric"><strong>'+cutCount+'</strong><span>Frames cut</span></div><div class="metric"><strong>'+keepCount+'</strong><span>Frames retained</span></div>'+
   '<div class="metric"><strong>'+d.blocks.length+'</strong><span>Pass 2 windows</span></div><div class="metric"><strong>'+overrideCount+'</strong><span>Editorial overrides</span></div></div>'+
   '<div class="metric-sub">Starting point: flagged content is cut; cleared content is kept. Click a frame’s CUT/KEEP control to make an editorial decision. These choices never change model or human content decisions. Cut frames are dimmed to 70%; kept frames remain at full opacity.</div></section>'+
   blockTimeline(d)+
   '<section class="group"><div class="block-section-title"><h2>Chronological frame editor</h2><span class="groupmeta">Showing '+visibleFrameCount+' assessed frames</span><div class="groupactions" id="blockThumbnailControls"></div></div><div class="editorial-frame-grid">'+(frameHtml||'<div class="empty">No frames available.</div>')+'</div></section>'+
   '<section class="group"><div class="block-section-title"><h2>Pass 2 windows</h2><div class="visibility-controls"><select id="savedBlockRevision"><option value="">Choose saved revision…</option></select><button id="loadBlockRevision">Load saved build</button>'+(readOnly?'<button id="editBlockDraft">'+(result.historical?'New draft from current review':'Edit a copy of this revision')+'</button>':'<button id="saveBlockDraft" class="confirm">Save block revision</button>')+'</div></div><div class="block-grid">'+(blockHtml||'<div class="empty">No frames are currently marked for cutting.</div>')+'</div></section>'+
  (native?'':'<section class="group" id="pass2Launch"><div class="block-section-title"><h2>Pass 2 · Directed Scene boundary resolution</h2><span class="groupmeta">One run processes every CUT block in the selected revision.</span></div><div class="visibility-controls"><select id="pass2Decoder"><option value="d3d11va">Hardware decoder · D3D11VA</option><option value="software">Software decoder</option></select><input id="pass2Model" value="'+esc(data.pass2_default_model||'qwen3-vl:8b-instruct')+'" aria-label="Ollama model" placeholder="Ollama vision model"><input id="pass2RunId" aria-label="Optional Pass 2 run ID" placeholder="Optional run ID"><label>Cut preview padding (seconds) <input id="pass2Padding" type="number" min="0" step="1" value="5" aria-label="Cut preview lead-in and lead-out padding in seconds" style="width:90px"></label><label><input id="pass2Resume" type="checkbox"> Resume existing run</label><button id="runPass2" class="confirm" disabled>Run Pass 2 for this Directed Scene</button></div><div class="metric-sub">To resume after restarting the review server, enter the existing Pass 2 run ID and select Resume.</div><div id="pass2Status" class="metric-sub">Save or select a Block Builder revision to enable Pass 2.</div><div id="pass2Results"></div></section>');
  const cards=new Map([...host.querySelectorAll('[data-editorial-frame]')].map(card=>[card.dataset.editorialFrame,card]));
  for(const item of d.frames){
   const card=cards.get(item.frame_key);
   if(card)thumbnail(card,frameByKey.get(item.frame_key),item.content_classification==='flagged',
                     'blocks',keys,'blocks',result.revision_id);
  }
  groupThumbnailControls($('blockThumbnailControls'),keys);
  selectedThumbnailControls('blocks',result.revision_id);
  updateThumbnails();
  host.querySelectorAll('[data-toggle-frame]').forEach(button=>button.onclick=()=>{
   const item=d.frames.find(frame=>frame.frame_key===button.dataset.toggleFrame);
   const nextStatus=item.editorial_status==='cut'?'keep':'cut';
   const defaultStatus=item.content_classification==='flagged'?'cut':'keep';
   if(nextStatus===defaultStatus)delete editorialOverrides[item.frame_key];
   else editorialOverrides[item.frame_key]=nextStatus;
   loadBlockBuilder();
  });
  host.querySelectorAll('[data-threshold]').forEach(input=>input.oninput=()=>{
   if(input.value)blockThresholds[input.dataset.threshold]=input.value;
   else delete blockThresholds[input.dataset.threshold];
  });
  snapshotControls(host,d.frames.map(frame=>frame.frame_key),'blocks',result.revision_id);
  await refreshSavedBlockRevisions();
  if(readOnly)$('savedBlockRevision').value=String(result.revision);
  const edit=$('editBlockDraft');
  if(edit)edit.onclick=()=>{
   editorialOverrides=result.historical?{}:{...d.editorial_overrides};
   blockThresholds=result.historical?{}:{...result.block_thresholds};
   blockMembership=Object.fromEntries(d.blocks.map(block=>[block.block_id,JSON.stringify(block.frame_keys)]));
   savedNativeBuild=null;
   selection.clear();
   loadBlockBuilder();
  };
  const load=$('loadBlockRevision');
  if(load)load.onclick=async()=>{
   const revision=$('savedBlockRevision').value;
   if(!revision){alert('Choose a saved revision first.');return}
   try{
    const loaded=await api('/api/blocks/load',{method:'POST',body:JSON.stringify({revision:Number(revision)})});
    selection.clear();
    if(native)savedNativeBuild=loaded;
    else editorialOverrides=loaded.draft.editorial_overrides||{};
    await loadBlockBuilder();
   }catch(error){alert('Could not load saved block: '+error.message)}
  };
  const save=$('saveBlockDraft');
  const pass2Button=$('runPass2'),revisionSelect=$('savedBlockRevision');
  if(pass2Button&&revisionSelect){pass2Button.disabled=!revisionSelect.value;revisionSelect.onchange=()=>{pass2Button.disabled=!revisionSelect.value}}
  if(pass2Button)pass2Button.onclick=async()=>{
   const revision=Number(revisionSelect.value);if(!revision)return;
   pass2Button.disabled=true;pass2Button.textContent='Starting Pass 2…';
   try{await api('/api/pass2/run',{method:'POST',body:JSON.stringify({revision,decoder:$('pass2Decoder').value,model:$('pass2Model').value.trim(),run_id:$('pass2RunId').value.trim()||null,resume:$('pass2Resume').checked,cut_preview_padding_seconds:$('pass2Padding').value})});await refreshPass2Status(true)}
   catch(error){alert('Could not start Pass 2: '+error.message);pass2Button.disabled=false;pass2Button.textContent='Run Pass 2 for this Directed Scene'}
  };
  await refreshPass2Status(true);
  if(native&&readOnly)await showNativePass2(host,result.revision_id);
  if(save)save.onclick=async()=>{
   try{
    const saved=await api('/api/blocks',{
     method:'POST',headers:native?{'X-AEyes-Review-Version':result.review_version}:{},
     body:JSON.stringify({editorial_overrides:editorialOverrides,block_thresholds:blockThresholds,save:true}),
    });
    if(native){
     selection.clear();
     savedNativeBuild={...saved,revision:saved.draft.revision,historical:false};
     await loadBlockBuilder();
    }else{
     alert('Saved '+saved.path);const revision=Number(saved.path.match(/revision-(\d+)\.json$/)?.[1]);
     await refreshSavedBlockRevisions();if(revision)$('savedBlockRevision').value=String(revision);
    }
   }catch(error){alert('Could not save block revision: '+error.message)}
  };
 }catch(error){
  if(filter!=='blocks'||loadVersion!==blockLoad)return;
  const message=error.message.includes('remain unassessed')
   ?'Complete all content decisions in Directed Scene Review before building cut windows. '+error.message
   :error.message;
  $('groups').innerHTML='<div class="empty">'+esc(message)+'</div>';
 }
}
function renderPass2Results(result){
 const host=$('pass2Results');if(!host)return;
 const blocks=result.blocks||[];
 let html='<section class="metrics"><h3>Pass 2 boundary evidence · '+esc(result.run_id)+'</h3><div class="metric-sub">'+esc(result.status)+' · '+(result.completed_blocks||0)+' completed · '+(result.failed_blocks||0)+' failed · '+(result.total_blocks||blocks.length)+' total CUT blocks</div>';
 const video=result.cut_preview||{};
 if(video.status==='completed'){
  html+='<div class="scene-player"><strong>Edited scene preview · CUT intervals removed</strong><div class="block-meta">'+esc(video.preview_start_seconds||'')+'–'+esc(video.preview_end_seconds||'')+' sec · MP4 · lead-in/out padding '+esc(video.padding_seconds||'0')+' sec</div><video controls preload="metadata" playsinline src="/api/pass2/cut-preview/preview?token='+encodeURIComponent(TOKEN)+'"></video></div>';
 }
 else if(video.status==='failed')html+='<div class="metric-sub">Cut preview failed: '+esc(video.error||'See run summary.')+'</div>';
 html+='</section>';
 for(const item of blocks){
  html+='<article class="group"><div class="block-section-title"><h3>'+esc(item.block_id)+'</h3><span class="pill '+(item.status==='completed'?'cleared':'flagged')+'">'+esc(item.status)+'</span></div>';
  if(item.error)html+='<p class="reason">'+esc(item.error)+'</p>';
  const p=item.payload;if(!p){html+='</article>';continue}
  const interval=p.final_cut_interval||{};
  html+='<div class="metric-sub"><strong>Final half-open CUT interval:</strong> '+esc(interval.start_seconds||'—')+' – '+esc(interval.end_seconds_exclusive||'—')+' sec · source frames '+esc((p.source_cut?.frame_keys||[]).join(', '))+'</div>';
  for(const side of ['start','end']){
   const b=p.boundaries?.[side]||{},v=b.vision||{},sc=b.scdet_evidence||{};
   html+='<section class="block-card"><h4>'+side.toUpperCase()+' boundary · '+esc(b.method||'unknown')+'</h4><div class="block-meta">Resolved timestamp: '+esc(b.boundary_timestamp||'—')+' sec · Status: '+esc(b.status||'—')+'</div>';
   html+='<div class="block-meta">Search envelope: '+esc(b.search_envelope?.start||'—')+' – '+esc(b.search_envelope?.end||'—')+' sec · KEEP reference '+esc(b.keep_reference?.timestamp||'—')+' · CUT reference '+esc(b.cut_reference?.timestamp||'—')+'</div>';
   if(b.scdet_error)html+='<p class="reason">scdet error: '+esc(b.scdet_error)+'</p>';
   if(sc){
    const detections=sc.raw_detections||[];
    html+='<details><summary>FFmpeg scdet evidence · '+detections.length+' raw detections · '+((sc.clusters||[]).length)+' clusters</summary><div class="block-meta">Threshold '+esc(sc.threshold)+' · duplicate gap '+esc(sc.max_frame_gap)+' frames · selected cluster '+esc(sc.selected_cluster_index??'none')+'</div>';
    if(detections.length)html+='<table class="evidence-table"><thead><tr><th>Timestamp</th><th>PTS</th><th>Score</th><th>scdet time</th></tr></thead><tbody>'+detections.map(d=>'<tr><td>'+esc(d.timestamp)+'</td><td>'+esc(d.pts)+'</td><td>'+esc(d.score)+'</td><td>'+esc(d.scdet_time)+'</td></tr>').join('')+'</tbody></table>';
    if(sc.ffmpeg_stderr_tail)html+='<details><summary>FFmpeg diagnostic tail</summary><pre>'+esc(sc.ffmpeg_stderr_tail)+'</pre></details>';
    html+='</details>';
   }else html+='<div class="block-meta">No scdet evidence payload was recorded.</div>';
   if(b.vision_error)html+='<p class="reason">Vision error: '+esc(b.vision_error)+'</p>';
   const evaluations=v.candidate_evaluations||[];
   html+='<details><summary>Vision refinement · '+esc(v.model||'not invoked')+' · '+esc(v.model_requests_attempted||0)+' requests · '+evaluations.length+' candidate evaluations</summary>';
   if(v.termination_reason)html+='<div class="block-meta">Termination: '+esc(v.termination_reason)+'</div>';
   if(evaluations.length)html+='<table class="evidence-table"><thead><tr><th>Requested</th><th>Decoded</th><th>PTS</th><th>Classification</th></tr></thead><tbody>'+evaluations.map(e=>'<tr><td>'+esc(e.requested_timestamp)+'</td><td>'+esc(e.timestamp)+'</td><td>'+esc(e.pts)+'</td><td>'+esc(e.classification)+'</td></tr>').join('')+'</tbody></table>';
   const bracket=v.resolved_bracket;
   if(bracket)html+='<div class="block-meta">Resolved adjacent bracket · '+esc(bracket.side)+' · KEEP '+esc(bracket.keep.timestamp)+' (PTS '+esc(bracket.keep.pts)+') · CUT '+esc(bracket.cut.timestamp)+' (PTS '+esc(bracket.cut.pts)+')</div>';
   else html+='<div class="block-meta">No vision bracket recorded.</div>';
   html+='</details></section>';
  }
  html+='</article>';
 }
 host.innerHTML=html;
}
async function loadPass2Results(){
 const host=$('pass2Results');if(!host)return;
 try{const result=await api('/api/pass2/results');renderPass2Results(result)}
 catch(error){host.innerHTML='<div class="metric-sub">Pass 2 evidence is not available yet: '+esc(error.message)+'</div>'}
}
async function showNativePass2(host,revision_id){
 const section=document.createElement('section');section.className='group';host.append(section);
 section.innerHTML='<h2>Pass 2 boundary resolution</h2><form id="nativePass2Form" class="visibility-controls">'+
  '<label>Local Ollama model <input name="model" required></label>'+
  '<label>Local Ollama URL <input name="ollama_url" type="url" value="http://127.0.0.1:11434" required></label>'+
  '<label>Preview padding (seconds) <input name="cut_preview_padding_seconds" type="number" min="0" step="any" value="5" required></label>'+
  '<button class="confirm">Run Pass 2</button></form><p role="status"></p><div class="native-pass2-runs"></div>';
 const form=section.querySelector('form'),notice=section.querySelector('[role=status]');
 form.elements.model.value=data.pass2_default_model;
 let submitting=false;
 async function run(body,button){
  submitting=true;button.disabled=true;notice.textContent='Resolving boundaries…';
  try{
   const state=await api('/api/pass2/native',{method:'POST',body:JSON.stringify({revision_id,...body})});
   showSourceFailure(notice,state.result_id?'Pass 2 completed. Results are available in the project dashboard.':state.error||'Pass 2 incomplete.',__DASHBOARD_URL__);
  }catch(error){showSourceFailure(notice,error.message,__DASHBOARD_URL__)}
  finally{submitting=false;button.disabled=false;await refreshRuns()}
 }
 async function refreshRuns(){
  const result=await api('/api/pass2/native?'+new URLSearchParams({revision_id}));
  const list=section.querySelector('.native-pass2-runs');list.replaceChildren();
  const running=result.runs.some(job=>job.status==='running');
  form.querySelector('button').disabled=submitting||running;
  for(const job of result.runs){
   const row=document.createElement('div');list.append(row);
   row.textContent=job.status+' · '+job.completed_blocks+'/'+job.total_blocks+' blocks'+
    (job.progress.phase?' · '+job.progress.phase:'')+(job.error?' · '+job.error:'')+' ';
   if(job.result_id){
    const exportLink=document.createElement('a');row.append(exportLink);
    exportLink.textContent='Exact interval JSON';
    exportLink.href='/api/pass2/native?'+new URLSearchParams({revision_id,result_id:job.result_id,token:TOKEN});
    exportLink.download=data.exact_export_filename;
   }
   if(job.status==='running'){
    const stop=document.createElement('button');row.append(stop);
    stop.textContent=job.progress.cancellation_requested?'Stopping after the current step…':'Cancel Pass 2';
    stop.disabled=Boolean(job.progress.cancellation_requested);
    stop.onclick=async()=>{stop.disabled=true;try{
     await api('/api/pass2/native',{method:'POST',body:JSON.stringify({revision_id,run_id:job.run_id,cancel:true})});
    }catch(error){notice.textContent=error.message}};
   }else if(['queued','interrupted','cancelled'].includes(job.status)){
    const resume=document.createElement('button');resume.textContent='Resume Pass 2';row.append(resume);
    resume.disabled=submitting||running;
    resume.onclick=()=>run({run_id:job.run_id},resume);
   }
  }
 }
 form.onsubmit=event=>{event.preventDefault();run(Object.fromEntries(new FormData(form)),form.querySelector('button'))};
 async function poll(){
  if(!section.isConnected)return;
  try{await refreshRuns()}catch(error){notice.textContent=error.message}
  if(section.isConnected)setTimeout(poll,1500);
 }
 await poll();
}
async function refreshPass2Status(poll=true){const host=$('pass2Status');if(!host)return;try{const result=await api('/api/pass2/status'),job=result.job;if(!job){host.textContent='Save or select a Block Builder revision to enable Pass 2.';return}host.innerHTML='Run '+esc(job.run_id)+' · '+esc(job.status)+' · '+job.completed_blocks+'/'+job.total_blocks+' blocks completed'+(job.failed_blocks?' · '+job.failed_blocks+' failed':'')+(job.current_block_id?' · '+esc(job.current_block_id)+' ('+esc(job.phase)+')':'')+(job.error?' · '+esc(job.error):'')+(job.output_directory?' · Output: '+esc(job.output_directory):'')+(job.cut_preview_status==='failed'?' · Cut preview generation failed; see run-summary.json.':'');const button=$('runPass2');if(button){const active=job.status==='running';button.disabled=active||!$('savedBlockRevision')?.value;button.textContent=active?'Pass 2 running…':job.status==='completed'?'Run Pass 2 again':'Run Pass 2 for this Directed Scene'}if(job.status==='completed'||job.status==='completed_with_failures')await loadPass2Results();if(poll&&job.status==='running')setTimeout(()=>refreshPass2Status(true),1500)}catch(error){host.textContent='Unable to read Pass 2 status: '+error.message}}
async function refreshSavedBlockRevisions(){const select=$('savedBlockRevision');if(!select)return;try{const result=await api('/api/blocks/revisions');select.innerHTML='<option value="">Choose saved revision…</option>'+result.revisions.map(item=>'<option value="'+item.revision+'">Revision '+String(item.revision).padStart(3,'0')+' · '+esc(item.created_at)+' · '+item.cut_count+' cut</option>').join('')}catch(error){select.innerHTML='<option value="">Could not load saved revisions</option>'}}
function reviewActions(parent,frame){
 shortcutHint(control(parent,'Flag',()=>frameDecision(frame.frame_key,'flag')),'F').className='review-flag';
 shortcutHint(control(parent,'Clear',()=>frameDecision(frame.frame_key,'clear')),'C').className='review-clear';
 if(frame.human_classification)shortcutHint(control(parent,'Reset review',()=>frameDecision(frame.frame_key,'reset')),'R');
}
function setReviewFeedback(message){
 $('reviewFeedback').textContent=message;
 $('largeReviewFeedback').textContent=$('imageDialog').open?message:'';
}
async function applyReview(submit, success){
 if(reviewPending)return;
 reviewPending=true;updateThumbnails();
 setReviewFeedback('Saving review…');
 try{
  const result=await submit();
  editorialOverrides={};
  setReviewFeedback(success(result));
 }catch(error){
  setReviewFeedback('Could not confirm review update. '+error.message);
 }
 try{await refresh();refreshReviewImage()}
 catch(error){setReviewFeedback($('reviewFeedback').textContent+' Refresh failed. '+error.message)}
 finally{reviewPending=false;updateThumbnails()}
}
function frameDecision(key,action){
 if(reviewPending)return;
 const dialog=$('imageDialog');
 if(dialog.open)dialog.close();
 const path='/api/decisions/'+encodeURIComponent(key);
 return applyReview(()=>api(path,action==='reset'?{method:'DELETE'}:
  {method:'PUT',body:JSON.stringify({action})}),()=>{
  return action==='reset'?'Review reset.':action==='flag'?'Frame flagged.':'Frame cleared.';
 });
}
function groupDecision(groupId,action){
 if(reviewPending||!confirm((action==='flag'?'Flag':'Clear')+' all unreviewed frames in this group?'))return;
 return applyReview(()=>api('/api/group-decisions',{method:'POST',body:JSON.stringify({
  group_id:groupId,action,filter,
 })}),result=>result.updated+' frames '+(action==='flag'?'flagged.':'cleared.'));
}
function selectedDecision(action,label){
 const keys=[...selection.keys];
 if(reviewPending||!keys.length||!confirm(label+' for '+keys.length+' selected frames?'))return;
 return applyReview(()=>api('/api/selected-decisions',{method:'POST',body:JSON.stringify({keys,action})}),
  result=>result.updated+' reviews updated · '+result.unchanged+' already in the requested state.');
}
document.querySelectorAll('.tab').forEach(x=>x.onclick=()=>setFilter(x.dataset.filter));
$('manifestButton').onclick=()=>$('manifestFile').click();
$('manifestFile').onchange=async()=>{const file=$('manifestFile').files[0];if(!file)return;try{const manifest=JSON.parse(await file.text());editorialOverrides={};selection.clear();await api('/api/manifest',{method:'POST',body:JSON.stringify({manifest})});await refresh();}catch(e){alert('Could not load model manifest: '+e.message)}finally{$('manifestFile').value=''}};
function activeFrames(){return (data?.groups?.[filter]||[]).flatMap(group=>group.frames)}
let imageFrames=null;
let imageView='review',imageRevision;
function updateLargeImageVisibility(){
 const frame=imageFrames[imageIndex],image=$('largeImage'),toggle=$('toggleLargeImage');
 const thumb=displayedThumbnails.find(item=>item.key===frame.frame_key);
 const concealed=!thumb||visibility[imageView].concealed(thumb.key,thumb.flagged);
 image.hidden=concealed;
 if(concealed)image.removeAttribute('src');
 else{
  const src=snapshotUrl(frame.frame_key,imageView,imageRevision);
  if(image.getAttribute('src')!==src)image.src=src;
 }
 if(toggle){
  toggle.textContent=concealed?'Reveal image':'Conceal image';
  shortcutHint(toggle,'V');
 }
}
function showImageAt(index,frames=imageFrames||activeFrames()){
 if(!frames.length)return;
 imageFrames=frames;imageIndex=(index+frames.length)%frames.length;
 const frame=frames[imageIndex],dialog=$('imageDialog'),actions=$('largeActions');
 if(imageView==='review')activeThumbnailKey=frame.frame_key;
 const thumb=displayedThumbnails.find(item=>item.key===frame.frame_key);
 actions.replaceChildren();
 if(thumb){
  if(imageView==='review')reviewActions(actions,frame);
  const toggle=control(actions,'',()=>{
   setThumbnailVisibility([thumb.key],!visibility[imageView].concealed(thumb.key,thumb.flagged));
  });
  toggle.id='toggleLargeImage';
 }
 updateLargeImageVisibility();
 dialog.querySelector('.groupactions')?.remove();
 if(thumb)snapshotControls(dialog,[frame.frame_key],imageView,imageRevision);
 $('largeCaption').textContent=frame.frame_id+' · requested '+time(frame.requested_timestamp)+' · decoded '+time(frame.actual_timestamp)+' · '+(imageIndex+1)+' of '+frames.length;
 $('previousImage').disabled=$('nextImage').disabled=frames.length<2;
}
function refreshReviewImage(){
 if(!$('imageDialog').open||imageView!=='review')return;
 const current=imageFrames[imageIndex],frames=activeFrames();
 let index=frames.findIndex(frame=>frame.frame_key===current.frame_key);
 if(index<0){
  // Keep the dialog anchored when a bulk decision removes its frame from the filter.
  index=Math.min(imageIndex,frames.length);
  frames.splice(index,0,current);
 }
 showImageAt(index,frames);
}
function openImage(key,frames=activeFrames(),view='review',revision){imageView=view;imageRevision=revision;const index=frames.findIndex(x=>x.frame_key===key);if(index<0)return;showImageAt(index,frames);$('largeReviewFeedback').textContent='';$('imageDialog').showModal()}
function allArchiveFrames(){return (data?.groups?.all||[]).flatMap(group=>group.frames)}
function openBlockImage(key){const keys=new Set(displayedThumbnails.map(thumb=>thumb.key));openImage(key,allArchiveFrames().filter(frame=>keys.has(frame.frame_key)),'blocks',savedNativeBuild?.revision_id)}
$('previousImage').onclick=()=>showImageAt(imageIndex-1,imageFrames||activeFrames());$('nextImage').onclick=()=>showImageAt(imageIndex+1,imageFrames||activeFrames());$('closeImage').onclick=()=>$('imageDialog').close();
$('imageDialog').addEventListener('keydown',e=>{if(e.key==='ArrowLeft'){e.preventDefault();showImageAt(imageIndex-1)}if(e.key==='ArrowRight'){e.preventDefault();showImageAt(imageIndex+1)}});
function rememberThumbnail(event){
 const card=event.target.closest('[data-thumbnail-key]');
 if(card)activeThumbnailKey=card.dataset.thumbnailKey;
}
$('groups').addEventListener('focusin',rememberThumbnail);
$('groups').addEventListener('click',rememberThumbnail,true);
document.addEventListener('keydown',event=>{
 const dialog=$('imageDialog'),key=reviewShortcut(event,dialog);
 if(!key||!data)return;
 if(key==='x'){
  if(selection.keys.size){event.preventDefault();deselectThumbnails()}
  return;
 }
 const activeKey=dialog.open?imageFrames[imageIndex].frame_key:activeThumbnailKey;
 const targets=displayedThumbnails.filter(thumb=>
  selection.keys.size?selection.keys.has(thumb.key):thumb.key===activeKey);
 if(!targets.length)return;
 if(key==='v'){
  event.preventDefault();
  const state=currentVisibility();
  setThumbnailVisibility(targets.map(thumb=>thumb.key),
   targets.some(thumb=>!state.concealed(thumb.key,thumb.flagged)));
  return;
 }
 if(filter==='blocks'||reviewPending)return;
 const [action,label]=reviewCommands[key];
 if(selection.keys.size){
  event.preventDefault();selectedDecision(action,label);
 }else{
  const frame=activeFrames().find(frame=>frame.frame_key===activeKey);
  if(!frame||(action==='reset'&&!frame.human_classification))return;
  event.preventDefault();frameDecision(frame.frame_key,action);
 }
});
refresh().catch(e=>{$('groups').innerHTML='<div class="empty">Unable to load review session: '+esc(e.message)+'</div>'});
</script></body></html>"""
    shortcuts = files("aeyes.analysis").joinpath("review_shortcuts.js").read_text(encoding="utf-8")
    thumbnails = files("aeyes.project").joinpath("thumbnail_selection.js").read_text(encoding="utf-8")
    return (
        page.replace("__TOKEN__", json.dumps(token))
        .replace("__DASHBOARD_URL__", json.dumps(dashboard_url))
        .replace("__SNAPSHOT_PROGRESS__", snapshot_progress_script())
        .replace("__REVIEW_SHORTCUTS__", shortcuts)
        .replace("__THUMBNAIL_SELECTION__", thumbnails)
        .encode("utf-8")
    )


def _session_groups(session, decisions):
    frames = session.frames
    all_groups = []
    for offset in range(0, len(frames), DEFAULT_REVIEW_GROUP_SIZE):
        members = frames[offset : offset + DEFAULT_REVIEW_GROUP_SIZE]
        all_groups.append(
            {
                "id": f"all:{offset // DEFAULT_REVIEW_GROUP_SIZE}",
                "model_classification": "mixed",
                "frame_keys": [frame.frame_key for frame in members],
                "frame_count": len(members),
                "reviewed_count": sum(frame.frame_key in decisions for frame in members),
                "frames": members,
            }
        )
    result = {"all": all_groups}
    for classification in ("flagged", "cleared"):
        records = review_groups(session, decisions, model_filter=classification)
        groups = []
        for record in records:
            record["frames"] = [
                frame for frame in frames if frame.frame_key in record["frame_keys"]
            ]
            record["index"] = len(groups)
            groups.append(record)
        result[classification] = groups
    records = review_groups(session, decisions, model_filter="unassessed")
    result["unassessed"] = []
    for record in records:
        record["frames"] = [frame for frame in frames if frame.frame_key in record["frame_keys"]]
        record["index"] = len(result["unassessed"])
        result["unassessed"].append(record)
    error_frames = [
        frame
        for frame in frames
        if frame.model_classification in {"flagged", "cleared"}
        and frame.frame_key in decisions
        and decisions[frame.frame_key].classification != frame.model_classification
    ]
    result["errors"] = []
    if error_frames:
        result["errors"].append(
            {
                "id": "errors:0",
                "index": 0,
                "frame_count": len(error_frames),
                "reviewed_count": len(error_frames),
                "frames": error_frames,
            }
        )
    return result


def _frame_payload(frame, decisions, window_start):
    return {
        "frame_id": frame.frame_id,
        "frame_key": frame.frame_key,
        "requested_timestamp": str(frame.requested_timestamp),
        "actual_timestamp": str(frame.actual_timestamp),
        "model_classification": frame.model_classification,
        "human_classification": decisions[frame.frame_key].classification
        if frame.frame_key in decisions
        else None,
        "review_status": (
            "unassessed"
            if frame.model_classification == "unassessed"
            else "unreviewed"
            if frame.frame_key not in decisions
            else "agreement"
            if decisions[frame.frame_key].classification == frame.model_classification
            else "disagreement"
        ),
        "reason": frame.reason,
        "batch_index": frame.batch_index,
        "window_start": window_start,
    }


def _performance(session, decisions):
    counts = {"true_hits": 0, "true_rejections": 0, "false_positives": 0, "false_rejections": 0}
    model_unassessed = sum(frame.model_classification == "unassessed" for frame in session.frames)
    reviewed_model_unassessed = 0
    evaluated = 0
    for frame in session.frames:
        human = decisions.get(frame.frame_key)
        if human is None:
            continue
        if frame.model_classification == "unassessed":
            reviewed_model_unassessed += 1
            continue
        evaluated += 1
        if frame.model_classification == "flagged" and human.classification == "flagged":
            counts["true_hits"] += 1
        elif frame.model_classification == "cleared" and human.classification == "cleared":
            counts["true_rejections"] += 1
        elif frame.model_classification == "flagged" and human.classification == "cleared":
            counts["false_positives"] += 1
        elif frame.model_classification == "cleared" and human.classification == "flagged":
            counts["false_rejections"] += 1
    tp, tn, fp, fn = (
        counts["true_hits"],
        counts["true_rejections"],
        counts["false_positives"],
        counts["false_rejections"],
    )

    def ratio(numerator, denominator):
        return numerator / denominator if denominator else None

    precision = ratio(tp, tp + fp)
    recall = ratio(tp, tp + fn)
    specificity = ratio(tn, tn + fp)
    f1 = ratio(2 * tp, 2 * tp + fp + fn)
    return {
        **counts,
        "total": len(session.frames),
        "human_reviewed": len(decisions),
        "review_coverage": ratio(len(decisions), len(session.frames)),
        "evaluated": evaluated,
        "model_unassessed": model_unassessed,
        "reviewed_model_unassessed": reviewed_model_unassessed,
        "metrics": {
            "accuracy": ratio(tp + tn, evaluated),
            "precision": precision,
            "recall": recall,
            "specificity": specificity,
            "f1": f1,
        },
    }


def create_directed_review_server(session, *, token=None, snapshot_run_id=None, dashboard_url=None):
    access_token = token or secrets.token_urlsafe(32)
    lock = threading.RLock()
    state = {"session": session, "pass2_job": None}
    native = session.native_project_id is not None
    manages_snapshots = native or snapshot_run_id is not None
    pass2_job_lock = threading.RLock()

    def start_pass2_job(
        revision: int,
        decoder: str,
        model: str,
        requested_run_id: str | None,
        resume: bool,
        cut_preview_padding_seconds: Decimal,
    ) -> dict:
        with lock:
            active = state["session"]
            archive_root = (active.archive_directory or active.run_directory).resolve()
            source_manifest_path = active.manifest_path
            revision_path = (
                archive_root / "review" / "block-configurations" / f"revision-{revision:03d}.json"
            )
            if not revision_path.is_file():
                raise DirectedReviewError(
                    f"Saved Block Builder revision {revision:03d} was not found."
                )
            revision_payload = json.loads(revision_path.read_text(encoding="utf-8"))
            if not isinstance(revision_payload, dict):
                raise DirectedReviewError("Saved Block Builder revision is not a JSON object.")
            if (
                revision_payload.get("archive_id") != active.archive_id
                or revision_payload.get("source_run_id") != active.run_id
                or revision_payload.get("scene_id") != active.scene_id
            ):
                raise DirectedReviewError(
                    "Saved Block Builder revision belongs to a different Directed Scene."
                )
            blocks = revision_payload.get("blocks")
            if not isinstance(blocks, list) or not blocks:
                raise DirectedReviewError(
                    "The selected Block Builder revision contains no CUT blocks."
                )

        with pass2_job_lock:
            current = state["pass2_job"]
            if current and current.get("status") == "running":
                raise DirectedReviewError("Pass 2 is already running for this review server.")
            run_id = requested_run_id or f"pass2-ui-{secrets.token_hex(6)}"
            run_config = Pass2RunConfig(
                run_id=run_id,
                decoder=decoder,
                vision=BoundaryVisionConfig(model=model),
                resume=resume,
                cut_preview_padding_seconds=cut_preview_padding_seconds,
            )
            job = {
                "run_id": run_id,
                "revision": revision,
                "resume": resume,
                "status": "running",
                "completed_blocks": 0,
                "failed_blocks": 0,
                "total_blocks": len(blocks),
                "current_block_id": None,
                "phase": "starting",
                "error": None,
                "output_directory": None,
            }
            state["pass2_job"] = job

        def progress(completed, total, block_id, phase):
            with pass2_job_lock:
                job.update(
                    {
                        "completed_blocks": (
                            completed if phase != "failed" else job["completed_blocks"]
                        ),
                        "total_blocks": total,
                        "current_block_id": block_id,
                        "phase": phase,
                    }
                )
                if phase == "failed":
                    job["failed_blocks"] += 1

        def worker():
            try:
                result = run_pass2(
                    archive_root,
                    revision,
                    run_config,
                    progress_callback=progress,
                    source_manifest_path=source_manifest_path,
                )
                summary_path = result.output_directory / "run-summary.json"
                summary = json.loads(summary_path.read_text(encoding="utf-8"))
                cut_preview = summary.get("cut_preview", {})
                with pass2_job_lock:
                    job.update(
                        {
                            "status": result.status,
                            "completed_blocks": result.completed_blocks,
                            "failed_blocks": result.failed_blocks,
                            "total_blocks": result.total_blocks,
                            "output_directory": str(result.output_directory),
                            "cut_preview_status": cut_preview.get("status"),
                            "phase": "finished",
                        }
                    )
            except (
                Pass2Error,
                DirectedReviewError,
                OSError,
                ValueError,
                RuntimeError,
            ) as exc:
                LOGGER.exception("Pass 2 background run %s failed", run_id)
                with pass2_job_lock:
                    job.update(
                        {
                            "status": "failed",
                            "error": f"{type(exc).__name__}: {exc}",
                            "phase": "failed",
                        }
                    )
            except Exception as exc:
                LOGGER.exception("Unexpected Pass 2 background run failure: %s", run_id)
                with pass2_job_lock:
                    job.update(
                        {
                            "status": "failed",
                            "error": f"{type(exc).__name__}: {exc}",
                            "phase": "failed",
                        }
                    )

        threading.Thread(
            target=worker,
            name=f"aeyes-pass2-{run_id}",
            daemon=True,
        ).start()
        return dict(job)

    class Handler(BaseHTTPRequestHandler):
        server_version = "AEyesDirectedReview/2.0"

        def log_message(self, fmt, *args):
            LOGGER.info("directed review server: " + fmt, *args)

        def log_request(self, code="-", size="-"):
            path = urlparse(self.path).path
            self.log_message('"%s %s %s" %s %s', self.command, path, self.request_version, code, size)

        def send_bytes(self, status, body, content_type, cache_control="no-store", *, image=None):
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", cache_control)
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            if image is not None:
                self.send_header("X-AEyes-Image-SHA256", image.sha256)
                self.send_header("X-AEyes-Original-Match", str(image.matches_original).lower())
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
                    self.send_bytes(200, _page(access_token, dashboard_url), "text/html; charset=utf-8")
                return
            if not self.authorized(query=True):
                return
            if native and parsed.path == "/api/pass2/native":
                try:
                    query = parse_qs(parsed.query)
                    revision_id = query.get("revision_id", [""])[0]
                    with closing(connect_database(session.project_database)) as db:
                        self.check_native_revision(db, revision_id)
                        runs = native_pass2_runs(db, session.native_project_id, revision_id)
                        if "result_id" in query:
                            result_id = query["result_id"][0]
                            if not any(run.get("result_id") == result_id for run in runs):
                                raise ValueError("Select a completed result for this revision")
                            self.send_bytes(200, export_pass2_editorial_result(db, result_id), "application/json")
                            return
                    self.send_json(200, {"runs": runs})
                except (ValueError, OSError, sqlite3.Error) as exc:
                    self.send_json(400, {"error": str(exc)})
                return
            if native and parsed.path.startswith("/api/pass2"):
                self.send_json(404, {"error": "This action is unavailable in the native review editor."})
                return
            if parsed.path == "/api/session":
                try:
                    with lock:
                        active = state["session"]
                        snapshot = load_native_review_state(active) if native else None
                        if snapshot:
                            decisions, version = snapshot.decisions, snapshot.version
                        else:
                            decisions, version = legacy_review_state(active)
                        display_name = snapshot.display_name if snapshot else active.scene_title
                        if not native and snapshot_run_id is not None:
                            with closing(connect_database(active.project_database)) as db:
                                registered = db.execute("""
                                    SELECT project_id,coalesce(json_extract(configuration_json,'$.review_scope_id'),
                                                               dsa_request_id)
                                    FROM model_run WHERE model_run_id=? AND workflow_type='dsa'
                                """, (snapshot_run_id,)).fetchone()
                                if registered:
                                    display_name = scene_display_name(db, *registered, display_name)
                        grouped = _session_groups(active, decisions)
                        output_groups = {}
                        for name, records in grouped.items():
                            enriched = []
                            previous_batch = None
                            for record in records:
                                payload_frames = []
                                for frame in record["frames"]:
                                    window_start = active.model_id != "No model loaded" and (
                                        previous_batch is None
                                        or frame.batch_index != previous_batch
                                    )
                                    payload_frames.append(
                                        _frame_payload(frame, decisions, window_start)
                                    )
                                    previous_batch = frame.batch_index
                                enriched.append(
                                    {
                                        "id": record["id"],
                                        "index": record.get("index", len(enriched)),
                                        "frame_count": record["frame_count"],
                                        "reviewed_count": record["reviewed_count"],
                                        "frames": payload_frames,
                                    }
                                )
                            output_groups[name] = enriched
                        performance = _performance(active, decisions)
                        counts = {
                            "total": len(active.frames),
                            "flagged": sum(
                                f.model_classification == "flagged" for f in active.frames
                            ),
                            "cleared": sum(
                                f.model_classification == "cleared" for f in active.frames
                            ),
                            "unassessed": sum(
                                f.model_classification == "unassessed" for f in active.frames
                            ),
                            "human_reviewed": len(decisions),
                            "errors": sum(group["frame_count"] for group in grouped["errors"]),
                        }
                        self.send_json(
                            200,
                            {
                                "run_id": active.run_id,
                                "movie_path": active.movie_path,
                                "scene_id": active.scene_id,
                                "scene_title": display_name,
                                "exact_export_filename": _filename(display_name, "-cut-intervals.json") if native else None,
                                "scene_start": str(active.scene_start),
                                "scene_end": str(active.scene_end),
                                "pass2_default_model": BoundaryVisionConfig().model,
                                "model_id": active.model_id,
                                "sampling_rate": active.sampling_rate,
                                "batch_size": active.batch_size,
                                "groups": output_groups,
                                "counts": {
                                    **counts,
                                    **{
                                        k: performance[k]
                                        for k in (
                                            "true_hits",
                                            "true_rejections",
                                            "false_positives",
                                            "false_rejections",
                                            "evaluated",
                                            "model_unassessed",
                                            "review_coverage",
                                        )
                                    },
                                },
                                "metrics": performance["metrics"],
                                "manages_snapshots": manages_snapshots,
                                "review_version" if snapshot else "legacy_review_version": version,
                            },
                        )
                except (ValueError, sqlite3.Error, OSError) as exc:
                    self.send_json(409, {"error": str(exc)})
                return
            if parsed.path == "/api/pass2/status":
                with pass2_job_lock:
                    self.send_json(
                        200,
                        {"job": dict(state["pass2_job"]) if state["pass2_job"] else None},
                    )
                return
            if parsed.path == "/api/pass2/results":
                with pass2_job_lock:
                    job = dict(state["pass2_job"]) if state["pass2_job"] else None
                if not job or job.get("status") not in {"completed", "completed_with_failures"}:
                    self.send_json(409, {"error": "Pass 2 results are not complete yet."})
                    return
                output_value = job.get("output_directory")
                if not isinstance(output_value, str) or not output_value:
                    self.send_json(404, {"error": "Pass 2 output directory is unavailable."})
                    return
                output_directory = Path(output_value).resolve()
                manifest_path = output_directory / "pass2-manifest.json"
                summary_path = output_directory / "run-summary.json"
                try:
                    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                    summary = json.loads(summary_path.read_text(encoding="utf-8"))
                    if not isinstance(manifest, dict) or not isinstance(summary, dict):
                        raise TypeError("Pass 2 manifest and summary must be JSON objects.")
                    if manifest.get("run_id") != job.get("run_id"):
                        raise ValueError("Pass 2 run identity does not match the active job.")
                    blocks = []
                    records = manifest.get("blocks", {})
                    if not isinstance(records, dict):
                        raise TypeError("Pass 2 manifest block records are invalid.")
                    for block_id, record in records.items():
                        if not isinstance(record, dict):
                            continue
                        item = {
                            "block_id": block_id,
                            "status": record.get("status", "unknown"),
                            "error": record.get("error"),
                            "payload": None,
                        }
                        artifact = record.get("artifact")
                        if item["status"] == "completed" and isinstance(artifact, str):
                            artifact_path = (output_directory / artifact).resolve()
                            try:
                                artifact_path.relative_to(output_directory)
                            except ValueError:
                                raise ValueError(
                                    "Pass 2 artifact path escapes its run directory."
                                ) from None
                            payload = json.loads(artifact_path.read_text(encoding="utf-8"))
                            if not isinstance(payload, dict) or payload.get("block_id") != block_id:
                                raise ValueError(f"Pass 2 artifact identity is invalid: {block_id}")
                            item["payload"] = payload
                        blocks.append(item)
                    self.send_json(
                        200,
                        {
                            "run_id": summary.get("run_id"),
                            "status": summary.get("status"),
                            "completed_blocks": summary.get("completed_blocks"),
                            "failed_blocks": summary.get("failed_blocks"),
                            "total_blocks": summary.get("total_blocks"),
                            "cut_preview": summary.get("cut_preview", {}),
                            "blocks": blocks,
                        },
                    )
                except (OSError, ValueError, json.JSONDecodeError) as exc:
                    LOGGER.exception("Unable to load Pass 2 evidence for run %s", job.get("run_id"))
                    self.send_json(500, {"error": f"Unable to load Pass 2 results: {exc}"})
                return
            if parsed.path == "/api/blocks":
                try:
                    with lock:
                        active = state["session"]
                        if native:
                            self.send_json(200, native_block_draft(active))
                        else:
                            draft = build_block_draft(active, load_human_decisions(active))
                            self.send_json(200, {"draft": block_draft_payload(draft)})
                except (ValueError, OSError, sqlite3.Error) as exc:
                    self.send_json(409, {"error": str(exc)})
                return
            if parsed.path == "/api/blocks/revisions":
                try:
                    with lock:
                        active = state["session"]
                        if native:
                            with closing(connect_database(active.project_database)) as db:
                                self.send_json(200, {"revisions": native_block_revisions(db, active)})
                            return
                        directory = (
                            (active.archive_directory or active.run_directory)
                            / "review"
                            / "block-configurations"
                        )
                        revisions = []
                        for revision_path in (
                            sorted(directory.glob("revision-*.json")) if directory.is_dir() else []
                        ):
                            try:
                                payload = json.loads(revision_path.read_text(encoding="utf-8"))
                                revision = int(
                                    payload.get(
                                        "revision", revision_path.stem.removeprefix("revision-")
                                    )
                                )
                                if (
                                    payload.get("archive_id") != active.archive_id
                                    or payload.get("source_run_id") != active.run_id
                                ):
                                    continue
                                revisions.append(
                                    {
                                        "revision": revision,
                                        "created_at": payload.get("created_at", ""),
                                        "cut_count": len(payload.get("cut_frame_keys", [])),
                                    }
                                )
                            except (OSError, ValueError, TypeError):
                                continue
                    self.send_json(200, {"revisions": revisions})
                except (ValueError, OSError, sqlite3.Error) as exc:
                    self.send_json(409, {"error": str(exc)})
                return
            if parsed.path == "/api/reference":
                try:
                    with lock:
                        active = state["session"]
                        reference = export_human_reference(active)
                        if not native:
                            write_human_reference(active)
                    self.send_json(200, reference)
                except (DirectedReviewError, OSError) as exc:
                    self.send_json(409, {"error": str(exc)})
                return
            if parsed.path == "/api/pass2/cut-preview/preview":
                with pass2_job_lock:
                    job = dict(state["pass2_job"]) if state["pass2_job"] else None
                output_value = job.get("output_directory") if job else None
                if not isinstance(output_value, str) or not output_value:
                    self.send_json(404, {"error": "Edited cut preview is unavailable."})
                    return
                output_directory = Path(output_value).resolve()
                summary_path = output_directory / "run-summary.json"
                try:
                    summary = json.loads(summary_path.read_text(encoding="utf-8"))
                    video = summary.get("cut_preview", {}) if isinstance(summary, dict) else {}
                    relative_path = (
                        video.get("path") if video.get("status") == "completed" else None
                    )
                    if not isinstance(relative_path, str) or not relative_path:
                        self.send_json(404, {"error": "Edited cut preview is unavailable."})
                        return
                    video_path = (output_directory / relative_path).resolve()
                    video_path.relative_to(output_directory)
                    if not video_path.is_file():
                        self.send_json(404, {"error": "Edited cut preview file is missing."})
                        return
                    size = video_path.stat().st_size
                    start, end, status = 0, size - 1, 200
                    range_header = self.headers.get("Range")
                    if range_header:
                        if not range_header.startswith("bytes=") or "," in range_header:
                            self.send_response(416)
                            self.send_header("Content-Range", f"bytes */{size}")
                            self.end_headers()
                            return
                        spec = range_header[6:]
                        first, separator, last = spec.partition("-")
                        if not separator:
                            first, last = spec, ""
                        try:
                            if first:
                                start = int(first)
                                end = int(last) if last else size - 1
                            else:
                                suffix = int(last)
                                if suffix <= 0:
                                    raise ValueError
                                start = max(0, size - suffix)
                                end = size - 1
                        except ValueError:
                            start, end = size, size - 1
                        if start < 0 or start >= size or end < start:
                            self.send_response(416)
                            self.send_header("Content-Range", f"bytes */{size}")
                            self.end_headers()
                            return
                        end = min(end, size - 1)
                        status = 206
                    length = end - start + 1
                    self.send_response(status)
                    self.send_header("Content-Type", "video/mp4")
                    self.send_header("Content-Length", str(length))
                    self.send_header("Accept-Ranges", "bytes")
                    self.send_header("Cache-Control", "private, no-store")
                    self.send_header("X-Content-Type-Options", "nosniff")
                    self.send_header("Content-Disposition", 'inline; filename="scene-context.mp4"')
                    if status == 206:
                        self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
                    self.end_headers()
                    with video_path.open("rb") as stream:
                        stream.seek(start)
                        remaining = length
                        while remaining:
                            chunk = stream.read(min(1024 * 1024, remaining))
                            if not chunk:
                                break
                            self.wfile.write(chunk)
                            remaining -= len(chunk)
                except (OSError, ValueError, json.JSONDecodeError) as exc:
                    LOGGER.exception("Unable to stream Pass 2 scene context preview.")
                    self.send_json(500, {"error": f"Unable to stream scene context preview: {exc}"})
                return
            if parsed.path.startswith("/api/image/"):
                if manages_snapshots:
                    key = unquote(parsed.path.removeprefix("/api/image/"))
                    frame = next((item for item in session.frames if item.frame_key == key), None)
                    if frame is None:
                        self.send_json(404, {"error": "Frame image not found."})
                        return
                    try:
                        query = parse_qs(parsed.query)
                        view = query.get("view", ["review"])[0]
                        revision = query.get("revision", [None])[0]
                        with closing(connect_database(session.project_database)) as db:
                            scope = self.snapshot_scope(db, view, revision)
                            acquisition = self.snapshot_bindings(db, [key])[0]
                            image = snapshot_image(db, scope, acquisition)
                            if image is None and not native and frame.image_path is not None:
                                image = archived_snapshot(db, scope, acquisition, frame.image_path,
                                                          session.archive_directory or session.run_directory)
                    except (ValueError, OSError, sqlite3.Error, MediaSamplingError) as exc:
                        self.send_json(409, {"error": str(exc)})
                    else:
                        if image is None:
                            self.send_json(404, {"error": "Snapshot missing. Use Regenerate frames."})
                        else:
                            self.send_bytes(200, image.payload, "image/jpeg", image=image)
                    return
                with lock:
                    active = state["session"]
                    key = unquote(parsed.path.removeprefix("/api/image/"))
                    frame = next((item for item in active.frames if item.frame_key == key), None)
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
                raise ValueError(f"Request body must be between 1 byte and {MAX_BODY} bytes.")
            body = json.loads(self.rfile.read(length))
            if not isinstance(body, dict):
                raise TypeError("Request body must be a JSON object.")
            return body

        def do_POST(self):
            if not self.authorized():
                return
            path = urlparse(self.path).path
            if native and path not in {
                "/api/group-decisions", "/api/selected-decisions", "/api/blocks", "/api/blocks/load", "/api/pass2/native", "/api/snapshots",
            }:
                self.send_json(404, {"error": "This action is unavailable in the native review editor."})
                return
            try:
                body = self._read_body()
                if path == "/api/selected-decisions":
                    keys, action = body.get("keys"), body.get("action")
                    labels = {"flag": "flagged", "clear": "cleared", "reset": None}
                    if (not isinstance(keys, list) or not keys or
                            any(not isinstance(key, str) for key in keys) or len(set(keys)) != len(keys)
                            or action not in labels):
                        raise ValueError("Select distinct frame keys and a valid review action.")
                    version = self.headers.get("X-AEyes-Review-Version")
                    if not version:
                        raise ReviewConflict("Refresh the editor before saving.")
                    with lock:
                        active = state["session"]
                        if native:
                            outcome = {"flag": "FLAG", "clear": "CLEAR", "reset": "WITHDRAW"}[action]
                            updated = apply_native_review(
                                active, dict.fromkeys(keys, outcome), version, skip_unchanged=True,
                            )
                        else:
                            updated = save_human_classifications(
                                active, dict.fromkeys(keys, labels[action]), expected_version=version,
                            )
                    self.send_json(200, {"updated": len(updated), "unchanged": len(keys) - len(updated)})
                    return
                if manages_snapshots and path == "/api/snapshots":
                    action = body["action"]
                    if action == "delete" and body.get("confirmed") is not True:
                        raise ValueError("Confirm deletion of the selected snapshots")
                    with closing(connect_database(session.project_database)) as db:
                        scope = self.snapshot_scope(db, body["view"], body.get("revision"))
                        if action == "stop":
                            self.send_json(200, stop_snapshot_update(db, scope, body.get("request_id")))
                            return
                        acquisitions = self.snapshot_bindings(db, body["keys"])
                        display_ids = {}
                        for key, acquisition in zip(body["keys"], acquisitions, strict=True):
                            display_ids.setdefault(acquisition, []).append(key)
                        result = snapshot_response(self, action, lambda progress: update_snapshots(
                            db, scope, acquisitions, action, decoder=body.get("decoder", "d3d11va"),
                            progress=progress, display_ids=display_ids, request_id=body.get("request_id"),
                        ))
                    if result is not None:
                        self.send_json(200, result)
                    return
                if native and path == "/api/pass2/native":
                    self.native_pass2_action(body)
                    return
                if path == "/api/manifest":
                    manifest = body.get("manifest")
                    if not isinstance(manifest, dict):
                        raise ValueError("Uploaded file must contain a JSON run-manifest object.")
                    with lock:
                        current = state["session"]
                        archive_root = current.archive_directory or current.run_directory
                        runs = archive_root / "runs"
                        runs.mkdir(parents=True, exist_ok=True)
                        temp_dir = Path(tempfile.mkdtemp(prefix=".review-manifest-", dir=runs))
                        try:
                            temporary_manifest = temp_dir / "run-manifest.json"
                            temporary_manifest.write_text(
                                json.dumps(manifest, ensure_ascii=False), encoding="utf-8"
                            )
                            validated_session = load_directed_review_session_from_archive(
                                archive_root, temporary_manifest
                            )

                            # Reuse the archive's existing manifest whenever possible.
                            # Browser uploads do not expose the client's local file path,
                            # so only an upload with no archive match needs durable storage.
                            existing_path = None
                            for candidate in runs.glob("*/run-manifest.json"):
                                if candidate.parent == temp_dir:
                                    continue
                                try:
                                    existing = json.loads(candidate.read_text(encoding="utf-8"))
                                except (OSError, json.JSONDecodeError):
                                    continue
                                if existing == manifest:
                                    existing_path = candidate.resolve()
                                    break

                            if existing_path is None:
                                run_id = validated_session.run_id
                                if (
                                    not run_id
                                    or Path(run_id).name != run_id
                                    or run_id in {".", ".."}
                                ):
                                    raise DirectedReviewError(
                                        "Uploaded model manifest has an invalid run_id for archive storage."
                                    )
                                run_directory = runs / run_id
                                run_directory.mkdir(parents=True, exist_ok=True)
                                persisted_manifest = run_directory / "run-manifest.json"
                                if persisted_manifest.exists():
                                    raise DirectedReviewError(
                                        f"A different manifest is already stored for run {run_id!r}."
                                    )
                                staged_manifest = run_directory / ".run-manifest.json.tmp"
                                staged_manifest.write_text(
                                    json.dumps(manifest, ensure_ascii=False), encoding="utf-8"
                                )
                                staged_manifest.replace(persisted_manifest)
                                existing_path = persisted_manifest.resolve()

                            state["session"] = replace(
                                validated_session, manifest_path=existing_path,
                                project_database=session.project_database,
                                persist_editorial=session.persist_editorial,
                            )
                        finally:
                            shutil.rmtree(temp_dir, ignore_errors=True)
                    self.send_json(200, {"loaded": True, "run_id": state["session"].run_id})
                    return
                if path == "/api/blocks/load":
                    revision = body.get("revision")
                    if isinstance(revision, bool) or not isinstance(revision, int) or revision <= 0:
                        raise ValueError("A positive saved revision number is required.")
                    with lock:
                        active = state["session"]
                        if native:
                            self.send_json(200, load_native_block_revision(active, revision))
                            return
                        directory = (
                            (active.archive_directory or active.run_directory)
                            / "review"
                            / "block-configurations"
                        )
                        revision_path = directory / f"revision-{revision:03d}.json"
                        if not revision_path.is_file():
                            raise DirectedReviewError(
                                f"Saved block revision {revision:03d} was not found."
                            )
                        payload = json.loads(revision_path.read_text(encoding="utf-8"))
                        current = build_block_draft(active, load_human_decisions(active))
                        if (
                            payload.get("archive_id") != active.archive_id
                            or payload.get("source_run_id") != active.run_id
                        ):
                            raise DirectedReviewError(
                                "Saved block revision belongs to a different archive or model run."
                            )
                        if payload.get("decision_fingerprint") != current.decision_fingerprint:
                            raise DirectedReviewError(
                                "Content decisions have changed since this block revision was saved. Build a new revision instead."
                            )
                        overrides = payload.get("editorial_overrides", {})
                        if not isinstance(overrides, dict):
                            raise DirectedReviewError(
                                "Saved block revision has invalid editorial overrides."
                            )
                        draft = build_block_draft(active, load_human_decisions(active), overrides)
                    self.send_json(200, {"draft": block_draft_payload(draft), "revision": revision})
                    return
                if path == "/api/blocks":
                    overrides = body.get("editorial_overrides", {})
                    if not isinstance(overrides, dict) or not all(
                        isinstance(key, str) and isinstance(value, str)
                        for key, value in overrides.items()
                    ):
                        raise ValueError(
                            "editorial_overrides must map frame keys to cut/keep statuses."
                        )
                    with lock:
                        active = state["session"]
                        if native:
                            thresholds = body.get("block_thresholds", {})
                            if not isinstance(thresholds, dict):
                                raise ValueError("Block thresholds must map block IDs to decimal values.")
                            result = (save_native_block_revision(
                                active, overrides, thresholds, self.headers.get("X-AEyes-Review-Version"),
                            ) if body.get("save") is True else native_block_draft(active, overrides))
                            self.send_json(200, result)
                            return
                        draft = build_block_draft(
                            active,
                            load_human_decisions(active),
                            overrides,
                        )
                        path = save_block_draft(active, draft) if body.get("save") is True else None
                        if path is not None and active.persist_editorial:
                            _mirror_editorial_save(active, path)
                    self.send_json(
                        200,
                        {
                            "draft": block_draft_payload(draft),
                            "path": str(
                                path.relative_to(active.archive_directory or active.run_directory)
                            )
                            if path
                            else None,
                        },
                    )
                    return
                if path == "/api/pass2/run":
                    revision = body.get("revision")
                    decoder = body.get("decoder", "d3d11va")
                    model = body.get("model", BoundaryVisionConfig().model)
                    requested_run_id = body.get("run_id")
                    resume = body.get("resume", False)
                    padding_value = body.get("cut_preview_padding_seconds", "5")
                    try:
                        cut_preview_padding_seconds = Decimal(str(padding_value))
                    except (InvalidOperation, TypeError, ValueError):
                        raise ValueError(
                            "Cut preview padding must be a non-negative number."
                        ) from None
                    if (
                        not cut_preview_padding_seconds.is_finite()
                        or cut_preview_padding_seconds < 0
                    ):
                        raise ValueError("Cut preview padding must be a non-negative number.")
                    if isinstance(revision, bool) or not isinstance(revision, int) or revision <= 0:
                        raise ValueError("A positive saved Block Builder revision is required.")
                    if decoder not in {"d3d11va", "software"}:
                        raise ValueError("Decoder must be d3d11va or software.")
                    if not isinstance(model, str) or not model.strip():
                        raise ValueError("A local Ollama vision model is required.")
                    if requested_run_id is not None and (
                        not isinstance(requested_run_id, str) or not requested_run_id.strip()
                    ):
                        raise ValueError("run_id must be a non-empty string when supplied.")
                    if not isinstance(resume, bool):
                        raise ValueError("resume must be true or false.")
                    job = start_pass2_job(
                        revision,
                        decoder,
                        model.strip(),
                        requested_run_id.strip() if requested_run_id else None,
                        resume,
                        cut_preview_padding_seconds,
                    )
                    self.send_json(202, {"job": job})
                    return
                if path != "/api/group-decisions":
                    self.send_json(404, {"error": "Not found."})
                    return
                group_id, action, filter_name = (
                    body.get("group_id"),
                    body.get("action"),
                    body.get("filter"),
                )
                if not isinstance(group_id, str) or action not in {
                    "flag",
                    "clear",
                    "confirm",
                    "reject",
                    "mark_flagged",
                    "mark_cleared",
                }:
                    raise ValueError("A group_id and valid review action are required.")
                if filter_name is None:
                    filter_name = group_id.split(":", 1)[0]
                with lock:
                    active = state["session"]
                    snapshot = load_native_review_state(active) if native else None
                    if snapshot and self.headers.get("X-AEyes-Review-Version") != snapshot.version:
                        raise ReviewConflict("Review decisions changed. Refresh the editor before saving.")
                    decisions = snapshot.decisions if snapshot else load_human_decisions(active)
                    groups = _session_groups(active, decisions)
                    records = {r["id"]: r for r in groups.get(filter_name, [])}
                    record = records.get(group_id)
                    if record is None:
                        raise DirectedReviewError(f"Unknown review group: {group_id!r}.")
                    members = record["frames"]
                    classifications = {}
                    for frame in members:
                        if frame.frame_key in decisions:
                            continue
                        if action in {"flag", "clear"}:
                            classification = "flagged" if action == "flag" else "cleared"
                        elif filter_name == "all" or frame.model_classification == "unassessed":
                            if action not in {"mark_flagged", "mark_cleared"}:
                                raise DirectedReviewError(
                                    "Mixed or unassessed groups require Mark flagged or Mark cleared."
                                )
                            classification = "flagged" if action == "mark_flagged" else "cleared"
                        else:
                            if action not in {"confirm", "reject"}:
                                raise DirectedReviewError(
                                    "Flagged/cleared groups require Confirm or Reject."
                                )
                            classification = frame.model_classification
                            if action == "reject":
                                classification = (
                                    "cleared" if classification == "flagged" else "flagged"
                                )
                        classifications[frame.frame_key] = classification
                    if native:
                        updated = self.native_review_edit(active, {
                            key: "FLAG" if label == "flagged" else "CLEAR"
                            for key, label in classifications.items()
                        })
                    else:
                        updated = save_human_classifications(
                            active, classifications, expected_version=self.headers.get("X-AEyes-Review-Version"),
                        ) if classifications else {}
                self.send_json(
                    200, {"updated": len(updated), "preserved_existing_human_decisions": True}
                )
            except (ReviewConflict, LegacyReviewConflict, OperationConflictError) as exc:
                self.send_json(409, {"error": str(exc)})
            except (
                sqlite3.Error,
                ValueError,
                TypeError,
                OSError,
                KeyError,
                MediaSamplingError,
                json.JSONDecodeError,
            ) as exc:
                status = (
                    409
                    if path == "/api/blocks/load" and isinstance(exc, DirectedReviewError)
                    else 400
                )
                self.send_json(status, {"error": str(exc)})

        def snapshot_scope(self, db, view, revision):
            run = snapshot_run_id or session.run_id
            if view == "review" and revision is None:
                return f"dsa-review:{run}"
            if view == "blocks":
                if revision is not None:
                    self.check_native_revision(db, revision)
                return f"dsa-blocks:{revision or run}"
            raise ValueError("Unknown snapshot view")

        def snapshot_bindings(self, db, keys):
            from aeyes.project.dsa_native import _load_run
            from aeyes.project.dsa_writer import _id

            if not isinstance(keys, list) or not all(isinstance(key, str) for key in keys):
                raise ValueError("Select snapshots from this scene")
            bindings = {frame.frame_key: frame.frame_id for frame in session.frames}
            if not set(keys) <= bindings.keys():
                raise ValueError("Select snapshots from this scene")
            if native:
                _, config = _load_run(db, session.native_project_id, session.run_id)
            else:
                config = json.loads(db.execute("""
                    SELECT configuration_json FROM model_run WHERE model_run_id=?
                """, (snapshot_run_id,)).fetchone()[0])
            return [_id("acquisition", config["review_scope_id"], bindings[key]) for key in keys]

        def check_native_revision(self, db, revision_id):
            for row in native_block_revisions(db, session):
                if row["revision_id"] == revision_id:
                    return row
            raise DirectedReviewError("Select a saved Block Builder revision from this scene.")

        def native_pass2_action(self, body):
            revision_id = body["revision_id"]
            database = session.project_database
            project = session.native_project_id
            with closing(connect_database(database)) as db:
                self.check_native_revision(db, revision_id)
                if body.get("run_id"):
                    run_id = body["run_id"]
                    if run_id not in {row["run_id"] for row in native_pass2_runs(db, project, revision_id)}:
                        raise DirectedReviewError("Select a Pass 2 run for this saved revision.")
                    if body.get("cancel") is True:
                        request_cancellation(db, run_id)
                        self.send_json(202, {"status": "cancellation requested"})
                        return
                else:
                    try:
                        padding = Decimal(str(body.get("cut_preview_padding_seconds", "5")))
                    except InvalidOperation as exc:
                        raise ValueError("Preview padding must be a non-negative decimal.") from exc
                    settings = Pass2RunConfig(
                        decoder="software", cut_preview_padding_seconds=padding,
                        vision=BoundaryVisionConfig(
                            base_url=body.get("ollama_url", BoundaryVisionConfig().base_url),
                            model=body.get("model", BoundaryVisionConfig().model),
                        ),
                    )
                    run_id = create_native_pass2(db, database, project, revision_id, settings)
                state = execute_native_pass2(db, database, project, run_id)
            self.send_json(200, {"run_id": run_id, **state})

        def native_review_edit(self, active, changes):
            return apply_native_review(active, changes, self.headers.get("X-AEyes-Review-Version"))

        def do_PUT(self):
            if not self.authorized():
                return
            path = urlparse(self.path).path
            prefix = "/api/decisions/"
            if not path.startswith(prefix):
                self.send_json(404, {"error": "Not found."})
                return
            key = unquote(path.removeprefix(prefix))
            try:
                body = self._read_body()
                action = body.get("action")
                with lock:
                    active = state["session"]
                    frame = next((f for f in active.frames if f.frame_key == key), None)
                    if frame is None:
                        raise DirectedReviewError(f"Unknown frame key: {key!r}.")
                    if action in {"flag", "clear"}:
                        classification = "flagged" if action == "flag" else "cleared"
                    elif frame.model_classification == "unassessed":
                        if action not in {"mark_flagged", "mark_cleared"}:
                            raise DirectedReviewError(
                                "Unassessed frames require Mark flagged or Mark cleared."
                            )
                        classification = "flagged" if action == "mark_flagged" else "cleared"
                    else:
                        if action not in {"confirm", "reject"}:
                            raise DirectedReviewError("Assessed frames require Confirm or Reject.")
                        classification = frame.model_classification
                        if action == "reject":
                            classification = "cleared" if classification == "flagged" else "flagged"
                    if native:
                        decision = self.native_review_edit(active, {
                            key: "FLAG" if classification == "flagged" else "CLEAR",
                        })[key]
                    else:
                        decision = save_human_classification(
                            active, key, classification, expected_version=self.headers.get("X-AEyes-Review-Version"),
                        )
                self.send_json(
                    200,
                    {
                        "human_classification": decision.classification,
                        "updated_at": decision.updated_at,
                    },
                )
            except (ReviewConflict, LegacyReviewConflict) as exc:
                self.send_json(409, {"error": str(exc)})
            except (ValueError, TypeError, OSError, sqlite3.Error) as exc:
                self.send_json(400, {"error": str(exc)})

        def do_DELETE(self):
            if not self.authorized():
                return
            prefix = "/api/decisions/"
            path = urlparse(self.path).path
            if not path.startswith(prefix):
                self.send_json(404, {"error": "Not found."})
                return
            key = unquote(path.removeprefix(prefix))
            try:
                with lock:
                    if native:
                        self.native_review_edit(state["session"], {key: "WITHDRAW"})
                    else:
                        clear_human_classification(
                            state["session"], key, expected_version=self.headers.get("X-AEyes-Review-Version"),
                        )
                self.send_json(200, {"cleared": True})
            except (ReviewConflict, LegacyReviewConflict) as exc:
                self.send_json(409, {"error": str(exc)})
            except (ValueError, OSError, sqlite3.Error) as exc:
                self.send_json(400, {"error": str(exc)})

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    server.review_token = access_token
    return server


def _resolve_initial_session(archive_directory: str | Path, manifest_path: str | Path | None):
    supplied = Path(archive_directory).expanduser().resolve()
    if supplied.is_dir() and (supplied / "run-manifest.json").is_file():
        session = load_directed_review_session(supplied)
        archive_root = session.archive_directory or supplied.parent.parent
        if manifest_path is not None:
            session = load_directed_review_session_from_archive(archive_root, manifest_path)
        return session
    if supplied.is_file() and supplied.name == "archive-manifest.json":
        supplied = supplied.parent
    return load_directed_review_session_from_archive(supplied, manifest_path)


def _mirror_editorial_save(session, path):
    from aeyes.project.database import connect_database
    from aeyes.project.dsa_editorial import persist_dsa_editorial

    try:
        if session.archive_directory is None or session.manifest_path is None:
            raise ValueError("Editorial persistence requires a canonical DSA archive and model run")
        database = session.project_database.resolve(strict=True)
        with closing(connect_database(database, timeout=2)) as db:
            revision = persist_dsa_editorial(
                db, session.archive_directory, session.manifest_path.parent, path
            )
        LOGGER.info("DSA database editorial revision saved: %s", revision)
    except Exception as exc:  # noqa: BLE001 - legacy saves remain authoritative.
        LOGGER.warning("DSA database editorial projection incomplete or divergent: %s", exc)


def serve_directed_review_session(
    archive_directory: str | Path,
    *,
    manifest_path: str | Path | None = None,
    open_browser: bool = True,
    project_database: Path | None = None,
    persist_editorial: bool = False,
) -> None:
    session = _resolve_initial_session(archive_directory, manifest_path)
    session = replace(session, project_database=project_database, persist_editorial=persist_editorial)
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
        description="Review canonical directed-scene images and optionally load a model run manifest."
    )
    parser.add_argument(
        "archive_directory",
        type=Path,
        help="Experiment directory containing archive-manifest.json (or legacy run directory).",
    )
    parser.add_argument(
        "--manifest",
        type=Path,
        help="Optional run-manifest.json for a model assessment to review.",
    )
    parser.add_argument("--project-database", type=Path, help="Opt in to DSA review persistence.")
    parser.add_argument("--persist-editorial", action="store_true",
                        help="Mirror new Block Builder saves to the opted-in project database.")
    args = parser.parse_args(argv)
    if args.persist_editorial and args.project_database is None:
        parser.error("--persist-editorial requires --project-database")
    try:
        serve_directed_review_session(args.archive_directory, manifest_path=args.manifest,
                                      project_database=args.project_database,
                                      persist_editorial=args.persist_editorial)
    except DirectedReviewError as exc:
        parser.error(str(exc))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
