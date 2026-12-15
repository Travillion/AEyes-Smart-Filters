from __future__ import annotations

import argparse
import json
import logging
import mimetypes
import secrets
import shutil
import tempfile
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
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
    clear_human_classification,
    export_human_reference,
    load_directed_review_session,
    load_directed_review_session_from_archive,
    load_human_decisions,
    review_groups,
    save_human_classification,
    save_human_classifications,
    write_human_reference,
)

LOGGER = logging.getLogger(__name__)
MAX_BODY = 20 * 1024 * 1024
IMAGE_TYPES = {"image/jpeg", "image/png", "image/webp"}


def _page(token: str) -> bytes:
    page = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>AEyes · Directed Scene Review</title>
<style>
:root{color-scheme:dark;--bg:#101318;--panel:#191e26;--panel2:#222936;--line:#343d4a;--text:#edf1f7;--muted:#a7b1c0}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--text);font:14px/1.45 system-ui,Segoe UI,sans-serif}
header{position:sticky;top:0;z-index:5;background:#151a21;border-bottom:1px solid var(--line);padding:14px 20px}
h1{font-size:20px;margin:0 0 3px}header p{margin:0;color:var(--muted);overflow-wrap:anywhere}
main{max-width:1600px;margin:auto;padding:18px}.toolbar{display:flex;flex-wrap:wrap;gap:9px;align-items:center;margin-bottom:14px}
.tabs{display:flex;gap:8px;flex-wrap:wrap}button{font:inherit;color:var(--text);background:var(--panel2);border:1px solid var(--line);border-radius:7px;padding:8px 12px;cursor:pointer}
button:disabled{opacity:.45;cursor:not-allowed}.tab.active{border-color:#85a9d7;background:#263c56}
button.confirm{background:#244d39;border-color:#397b5b}button.reject{background:#572d30;border-color:#a84e4e}button.clear{background:transparent}
#manifestButton{margin-left:auto}.summary{color:var(--muted);font-size:13px;width:100%}.review-legend{display:flex;gap:14px;flex-wrap:wrap;width:100%;color:var(--muted);font-size:12px}.review-legend span{display:inline-flex;align-items:center;gap:6px}.legend-mark{display:inline-block;width:13px;height:13px;border:1px solid var(--line);border-radius:3px}.legend-mark.agreement{border-left:4px solid #3f9b68}.legend-mark.disagreement{border-left:4px solid #d65b5b}.legend-mark.neutral{background:#11161d}.legend-mark.window{border-top:4px solid #d2a85d}
.metrics{background:var(--panel);border:1px solid var(--line);border-radius:10px;padding:14px;margin:14px 0 18px}
.metrics h2{font-size:16px;margin:0 0 10px}.metric-grid{display:grid;grid-template-columns:repeat(4,minmax(120px,1fr));gap:9px}
.metric{background:#11161d;border-radius:8px;padding:10px}.metric strong{display:block;font-size:22px;font-variant-numeric:tabular-nums}
.metric span{color:var(--muted);font-size:12px}.metric-sub{margin-top:10px;color:var(--muted);font-size:12px}
.group{background:var(--panel);border:1px solid var(--line);border-radius:10px;margin:14px 0;padding:14px}
.grouphead{display:flex;align-items:center;gap:10px;flex-wrap:wrap;margin-bottom:12px}.grouphead h2{font-size:15px;margin:0}
.groupmeta{color:var(--muted);font-size:12px}.groupactions{display:flex;gap:8px;margin-left:auto}
.frames{display:grid;grid-template-columns:repeat(auto-fill,minmax(190px,1fr));gap:12px}
.frame{background:#11161d;border:1px solid var(--line);border-radius:8px;padding:8px;min-width:0}
.frame.human{border-color:#7396c5}.frame.agreement{border-left:4px solid #3f9b68}.frame.disagreement{border-left:4px solid #d65b5b}.frame.window-start{border-top:4px solid #d2a85d}
.frame img{display:block;width:100%;aspect-ratio:16/9;object-fit:contain;background:#080a0d;border-radius:5px}
.time{font-variant-numeric:tabular-nums;font-weight:650;margin-top:7px}.labels{display:flex;gap:6px;flex-wrap:wrap;margin:5px 0 8px}
.pill{font-size:11px;padding:2px 7px;border-radius:20px;background:#303a48;color:#dce5f0}
.pill.flagged{background:#563235}.pill.cleared{background:#284638}.pill.human{background:#344d6b}.pill.window{background:#594727}
.actions{display:flex;gap:6px}.actions button{flex:1;padding:6px 5px;font-size:12px}
.reason{color:var(--muted);font-size:12px;margin:7px 0 0;max-height:3.6em;overflow:auto}
.block-timeline{background:var(--panel);border:1px solid var(--line);border-radius:10px;padding:14px;margin:14px 0}.timeline-track{height:34px;position:relative;background:#303844;border-radius:6px;margin:14px 0}.timeline-segment{position:absolute;top:0;height:100%;min-width:4px;cursor:pointer;border:1px solid rgba(255,255,255,.22);border-radius:4px}.timeline-segment.sequence{background:#286d49}.timeline-segment.gap{background:#657080}.timeline-segment.unresolved{background:#9a6331}.timeline-segment.excluded{background:#9b5558}.block-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(320px,1fr));gap:12px}.block-card{background:#11161d;border:1px solid var(--line);border-radius:9px;padding:10px;scroll-margin-top:90px}.block-cardhead{display:flex;justify-content:space-between;gap:8px}.thumbstrip{display:flex;gap:6px;overflow-x:auto;padding:4px 0 8px}.thumb{flex:0 0 112px;width:112px;cursor:zoom-in;background:#080a0d;border:1px solid var(--line);border-radius:5px;padding:3px;color:var(--muted);text-align:left}.thumb img{display:block;width:100%;height:62px;object-fit:contain}.thumb span,.block-meta{display:block;color:var(--muted);font-size:11px;margin-top:4px}.block-gap{display:block;background:#11161d;border:1px solid var(--line);border-radius:8px;padding:10px;margin:10px 0}.block-section-title{display:flex;justify-content:space-between;gap:10px;flex-wrap:wrap}.block-unresolved{border-left:4px solid #b8793c}.block-excluded{border-left:4px solid #b85c61}.sequence-frames{display:flex;gap:8px;overflow-x:auto;padding:4px 0 8px}.sequence-frame{flex:0 0 124px;min-width:124px}.sequence-frame .thumb{width:100%}.sequence-frame label{display:flex;align-items:center;gap:5px;font-size:11px;color:var(--muted);padding:4px 2px}.sequence-frame input{accent-color:#b85c61}@media(max-width:700px){.block-grid{grid-template-columns:1fr}}
.empty{padding:40px;text-align:center;color:var(--muted);background:var(--panel);border-radius:10px}
dialog#imageDialog{width:min(96vw,1500px);max-width:1500px;max-height:94vh;padding:14px;background:var(--panel);color:var(--text);border:1px solid var(--line);border-radius:10px}
dialog#imageDialog::backdrop{background:rgba(0,0,0,.86)}#largeImage{display:block;max-width:100%;max-height:76vh;margin:auto;object-fit:contain}
.dialogbar{display:flex;align-items:center;gap:10px;flex-wrap:wrap;margin-top:10px}#largeCaption{color:var(--muted);flex:1;min-width:220px}
@media(max-width:700px){main{padding:10px}.metric-grid{grid-template-columns:repeat(2,minmax(0,1fr))}.groupactions{width:100%;margin-left:0}.groupactions button{flex:1}#manifestButton{margin-left:0}}
</style></head><body>
<header><h1>AEyes · Directed Scene Review</h1><p id="run">Loading canonical image archive…</p></header>
<main>
<div class="toolbar"><div class="tabs">
<button class="tab active" data-filter="all">All images</button>
<button class="tab" data-filter="flagged">All flagged</button>
<button class="tab" data-filter="cleared">All cleared</button>
<button class="tab" data-filter="errors">Errors</button>
<button class="tab" data-filter="blocks">Block Builder</button>
</div>
<button id="manifestButton">Load model manifest…</button><input id="manifestFile" type="file" accept=".json,application/json" hidden>
<span class="summary" id="summary">Loading classifications…</span><div class="review-legend"><span><i class="legend-mark agreement"></i>Model and human agree</span><span><i class="legend-mark disagreement"></i>Model and human disagree</span><span><i class="legend-mark neutral"></i>Not yet comparable</span><span><i class="legend-mark window"></i>Model window start</span></div></div>
<section class="metrics" id="metrics"><h2>Model performance against human review</h2><div id="metricContent">Load a model manifest and review frames to calculate performance.</div></section>
<div id="groups"></div></main>
<dialog id="imageDialog"><img id="largeImage" alt="Enlarged review frame"><div class="dialogbar">
<button id="previousImage">← Previous</button><span id="largeCaption"></span><button id="nextImage">Next →</button><button id="closeImage">Close</button>
</div></dialog>
<script>
const TOKEN=__TOKEN__;let data=null,filter='all',imageIndex=0,mergeSelections=[],excludedFrameKeys=[];
const $=id=>document.getElementById(id);
const esc=s=>String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
function time(s){let n=Number(s);if(!Number.isFinite(n))return s;let h=Math.floor(n/3600),m=Math.floor(n%3600/60),v=(n%60).toFixed(3);return [h,m,v].map((x,i)=>String(x).padStart(i===2?6:2,'0')).join(':')}
async function api(path,opt={}){let r=await fetch(path,{...opt,headers:{'X-AEyes-Token':TOKEN,'Content-Type':'application/json',...(opt.headers||{})}});let b=await r.json().catch(()=>({error:'Invalid response'}));if(!r.ok)throw Error(b.error||'Request failed');return b}
function setFilter(next){filter=next;document.querySelectorAll('.tab').forEach(x=>x.classList.toggle('active',x.dataset.filter===filter));render()}
function metric(value){return value===null||value===undefined?'N/A':(value*100).toFixed(1)+'%'}
function renderMetrics(){
 if(data.model_id==='No model loaded'){$('metricContent').textContent='Load a model run manifest to calculate performance against the human review.';return}
 const c=data.counts,m=data.metrics;
 $('metricContent').innerHTML='<div class="metric-grid">'+
 [['True hits',c.true_hits],['True rejections',c.true_rejections],['False positives',c.false_positives],['False rejections',c.false_rejections]].map(x=>'<div class="metric"><strong>'+x[1]+'</strong><span>'+x[0]+'</span></div>').join('')+
 '</div><div class="metric-sub">Human review coverage: '+c.human_reviewed+' / '+c.total+' ('+metric(c.review_coverage)+') · Evaluated model frames: '+c.evaluated+' · Model unassessed: '+c.model_unassessed+
 '<br>Accuracy: '+metric(m.accuracy)+' · Precision: '+metric(m.precision)+' · Recall: '+metric(m.recall)+' · Specificity: '+metric(m.specificity)+' · F1: '+metric(m.f1)+
 '<br>Metrics compare the current model run with human labels. Unreviewed frames and model-unassessed frames are excluded from the confusion matrix.</div>';
}
function render(){
 if(!data)return;renderMetrics();
 if(filter==='blocks'){ $('groups').innerHTML='<div class="empty">Building block preview…</div>';loadBlockBuilder();return; }
 const c=data.counts;$('summary').textContent=c.flagged+' flagged · '+c.cleared+' cleared · '+c.unassessed+' model-unassessed · '+c.human_reviewed+'/'+c.total+' human reviewed · '+c.errors+' disagreements';
 const host=$('groups');host.replaceChildren();const groups=data.groups[filter]||[];
 if(!groups.length){host.innerHTML='<div class="empty">No frames in this view.</div>';return}
 for(const group of groups){
  const section=document.createElement('section');section.className='group';
  const head=document.createElement('div');head.className='grouphead';
  const title=document.createElement('h2');title.textContent=(filter==='all'?'Chronological group ':filter==='flagged'?'Flagged group ':filter==='errors'?'Disagreements':'Cleared group ')+(group.index+1);
  const meta=document.createElement('span');meta.className='groupmeta';meta.textContent=group.frame_count+' frames · '+group.reviewed_count+' reviewed';
  const controls=document.createElement('div');controls.className='groupactions';
  const confirmButton=document.createElement('button');confirmButton.className='confirm';
  const rejectButton=document.createElement('button');rejectButton.className='reject';
  if(filter==='all'){confirmButton.textContent='Mark remaining flagged';rejectButton.textContent='Mark remaining cleared';confirmButton.onclick=()=>groupDecision(group.id,'mark_flagged');rejectButton.onclick=()=>groupDecision(group.id,'mark_cleared')}
  else{confirmButton.textContent='Confirm remaining';rejectButton.textContent='Reject remaining';confirmButton.onclick=()=>groupDecision(group.id,'confirm');rejectButton.onclick=()=>groupDecision(group.id,'reject')}
  confirmButton.disabled=group.reviewed_count===group.frame_count;rejectButton.disabled=group.reviewed_count===group.frame_count;
  controls.append(confirmButton,rejectButton);head.append(title,meta,controls);section.append(head);
  const grid=document.createElement('div');grid.className='frames';
  for(const frame of group.frames){
   const card=document.createElement('article');card.className='frame'+(frame.human_classification?' human':'')+(frame.review_status==='agreement'?' agreement':frame.review_status==='disagreement'?' disagreement':'')+(frame.window_start?' window-start':'');
   const image=document.createElement('img');image.loading='lazy';image.alt='Frame '+frame.frame_id;image.src='/api/image/'+encodeURIComponent(frame.frame_key)+'?token='+encodeURIComponent(TOKEN);image.tabIndex=0;image.style.cursor='zoom-in';image.onclick=()=>openImage(frame.frame_key);image.onkeydown=e=>{if(e.key==='Enter'||e.key===' '){e.preventDefault();openImage(frame.frame_key)}};
   const timestamp=document.createElement('div');timestamp.className='time';timestamp.textContent='Requested '+time(frame.requested_timestamp)+' · decoded '+time(frame.actual_timestamp);
   const labels=document.createElement('div');labels.className='labels';const model=document.createElement('span');model.className='pill '+frame.model_classification;model.textContent='Model: '+frame.model_classification;labels.append(model);
   if(frame.window_start){const window=document.createElement('span');window.className='pill window';window.textContent='Window '+(frame.batch_index+1);labels.append(window)}
   if(frame.human_classification){const human=document.createElement('span');human.className='pill human';human.textContent='Human: '+frame.human_classification;labels.append(human)}
   const actions=document.createElement('div');actions.className='actions';const confirmFrame=document.createElement('button');confirmFrame.className='confirm';const rejectFrame=document.createElement('button');rejectFrame.className='reject';
   if(frame.model_classification==='unassessed'){confirmFrame.textContent='Mark flagged';rejectFrame.textContent='Mark cleared';confirmFrame.onclick=()=>frameDecision(frame.frame_key,'mark_flagged');rejectFrame.onclick=()=>frameDecision(frame.frame_key,'mark_cleared')}
   else{confirmFrame.textContent='Confirm';rejectFrame.textContent='Reject';confirmFrame.onclick=()=>frameDecision(frame.frame_key,'confirm');rejectFrame.onclick=()=>frameDecision(frame.frame_key,'reject')}
   actions.append(confirmFrame,rejectFrame);
   if(frame.human_classification){const clear=document.createElement('button');clear.className='clear';clear.textContent='Clear';clear.title='Remove human decision';clear.onclick=()=>clearDecision(frame.frame_key);actions.append(clear)}
   card.append(image,timestamp,labels,actions);if(frame.reason){const reason=document.createElement('p');reason.className='reason';reason.textContent=frame.reason;card.append(reason)}grid.append(card);
  }
  section.append(grid);host.append(section);
 }
}
async function refresh(){const y=window.scrollY;data=await api('/api/session');$('run').textContent=data.movie_path+' · '+data.scene_title+' · '+time(data.scene_start)+'–'+time(data.scene_end)+' · '+data.model_id+' · '+data.sampling_rate+' · batch '+data.batch_size;render();window.scrollTo(0,y)}
function blockThumbs(keys,frameMap){
 let html='<div class="thumbstrip">';
 for(const key of keys){
  const frame=frameMap.get(key);
  if(!frame)continue;
  html+='<button class="thumb" data-frame-key="'+esc(key)+'"><img loading="lazy" src="/api/image/'+encodeURIComponent(key)+'?token='+encodeURIComponent(TOKEN)+'" alt="Frame '+esc(frame.frame_id)+'"><span>'+time(frame.requested_timestamp)+'</span></button>';
 }
 return html+'</div>';
}
function sequenceThumbs(keys,frameMap,excluded){
 let html='<div class="sequence-frames">';
 for(const key of keys){const frame=frameMap.get(key);if(!frame)continue;const checked=excluded.has(key);
  html+='<div class="sequence-frame"><button class="thumb" data-frame-key="'+esc(key)+'"><img loading="lazy" src="/api/image/'+encodeURIComponent(key)+'?token='+encodeURIComponent(TOKEN)+'" alt="Frame '+esc(frame.frame_id)+'"><span>'+time(frame.requested_timestamp)+'</span></button><label><input type="checkbox" data-exclude-frame="'+esc(key)+'" '+(checked?'checked':'')+'> Keep in movie</label></div>';
 }
 return html+'</div>';
}
function blockTimeline(d,frameMap){
 const items=[];
 const interval=.25,sceneStart=Number(data.scene_start),span=Math.max(.001,Number(data.scene_end)-sceneStart);
 const add=(kind,target,start,end,label)=>{const left=Math.max(0,(Number(start)-sceneStart)/span*100);const width=Math.max(.4,(Number(end)-Number(start))/span*100);items.push({kind,target,left,width,label,start})};
 d.sequences.forEach((s,i)=>add('sequence','sequence-'+i,s.start_timestamp,Number(s.end_timestamp)+interval,'Sequence '+(i+1)));
 d.gaps.forEach((g,i)=>add(g.classification==='excluded'?'excluded':'gap','gap-'+i,g.start_timestamp,Number(g.end_timestamp)+interval,(g.classification==='excluded'?'Excluded flagged frame(s) ':'Cleared gap ')+(i+1)));
 const excludedInGaps=new Set(d.gaps.filter(g=>g.classification==='excluded').flatMap(g=>g.frame_keys));
 d.excluded_frame_keys.forEach((key,i)=>{const frame=frameMap.get(key);if(frame&&!excludedInGaps.has(key))add('excluded','excluded-'+i,frame.requested_timestamp,Number(frame.requested_timestamp)+interval,'Excluded frame kept in movie')});
 d.unresolved_frame_keys.forEach((key,i)=>{const frame=frameMap.get(key);if(frame)add('unresolved','unresolved-'+i,frame.requested_timestamp,Number(frame.requested_timestamp)+interval,'Unresolved')});
 items.sort((x,y)=>Number(x.start)-Number(y.start));
 let html='<section class="block-timeline"><h2>Scene timeline</h2><div class="block-meta">'+time(data.scene_start)+' – '+time(data.scene_end)+' · Select a segment to jump to its details.</div><div class="timeline-track">';
 for(const item of items)html+='<button class="timeline-segment '+item.kind+'" data-jump="'+item.target+'" style="left:'+item.left+'%;width:'+item.width+'%" title="'+esc(item.label)+' · '+time(item.start)+'"></button>';
 return html+'</div><div class="timeline-legend">🟩 Flagged sequence　 ⬜ Cleared gap　 🟥 Kept in movie　 🟧 Unresolved</div></section>';
}
async function loadBlockBuilder(){
 try{
  const result=await api('/api/blocks',{method:'POST',body:JSON.stringify({merged_sequence_pairs:mergeSelections,excluded_frame_keys:excludedFrameKeys,save:false})});
  const d=result.draft,host=$('groups'),frames=allArchiveFrames(),frameMap=new Map(frames.map(frame=>[frame.frame_key,frame]));
  const pairs=new Set(d.merged_sequence_pairs.map(pair=>pair.join('|')));
  const excluded=new Set(d.excluded_frame_keys);
  excludedFrameKeys=d.excluded_frame_keys.slice();
  let sequenceHtml='';
  d.sequences.forEach((s,i)=>{
   sequenceHtml+='<article class="block-card" id="sequence-'+i+'"><div class="block-cardhead"><h3>Sequence '+(i+1)+'</h3><span class="pill flagged">'+s.frame_keys.length+' frames</span></div>'+sequenceThumbs(s.frame_keys,frameMap,excluded)+'<div class="block-meta">'+time(s.start_timestamp)+' – '+time(s.end_timestamp)+' · '+s.frame_keys.length+' frames</div><div class="block-meta">'+s.model_only_count+' model-only · '+s.human_overridden_count+' human-overridden</div></article>';
  });
  let gapHtml='';
  d.gaps.forEach((g,i)=>{
   const pair=[g.left_sequence_id,g.right_sequence_id],key=pair.join('|');
   const excludedGap=g.classification==='excluded';
   gapHtml+='<article class="block-gap '+(excludedGap?'block-excluded':'')+'" id="gap-'+i+'">' +(excludedGap?'<strong>Excluded flagged frame(s) — retained in the movie</strong>':'<label><input type="checkbox" data-left="'+esc(pair[0])+'" data-right="'+esc(pair[1])+'" '+(pairs.has(key)?'checked':'')+'> Merge adjacent sequences across this cleared gap</label>')+(excludedGap?'':blockThumbs(g.frame_keys,frameMap))+'<div class="block-meta">'+time(g.start_timestamp)+' – '+time(g.end_timestamp)+' · '+g.frame_keys.length+(excludedGap?' excluded flagged frame(s)':' cleared frames')+'</div></article>';
  });
  let blockHtml='';
  d.blocks.forEach((block,i)=>{
   blockHtml+='<article class="block-card"><div class="block-cardhead"><h3>Block '+(i+1)+'</h3><span class="pill flagged">'+block.sequence_ids.length+' sequences</span></div>'+blockThumbs(block.frame_keys,frameMap)+'<div class="block-meta">'+time(block.start_timestamp)+' – '+time(block.end_timestamp)+' · '+block.frame_keys.length+' flagged frames</div><div class="block-meta">'+block.model_only_count+' model-only · '+block.human_overridden_count+' human-overridden</div></article>';
  });
  let excludedHtml='';
  d.excluded_frame_keys.forEach((key,i)=>{
   const frame=frameMap.get(key);if(!frame)return;
   excludedHtml+='<article class="block-card block-excluded" id="excluded-'+i+'"><h3>Kept in movie</h3>'+blockThumbs([key],frameMap)+'<label><input type="checkbox" data-restore-frame="'+esc(key)+'" checked> Keep this frame in the movie</label><div class="block-meta">'+time(frame.requested_timestamp)+' · model/human classification remains flagged</div></article>';
  });
  let unresolvedHtml='';
  d.unresolved_frame_keys.forEach((key,i)=>{
   const frame=frameMap.get(key);if(!frame)return;
   unresolvedHtml+='<article class="block-card block-unresolved" id="unresolved-'+i+'"><h3>Unresolved frame</h3>'+blockThumbs([key],frameMap)+'<div class="block-meta">'+time(frame.requested_timestamp)+' · excluded as a hard boundary</div></article>';
  });
  host.innerHTML='<section class="metrics"><h2>Block Builder</h2><div class="metric-grid"><div class="metric"><strong>'+d.sequences.length+'</strong><span>Flagged sequences</span></div><div class="metric"><strong>'+d.blocks.length+'</strong><span>Resulting blocks</span></div><div class="metric"><strong>'+d.gaps.length+'</strong><span>Separating gaps</span></div><div class="metric"><strong>'+d.unresolved_frame_keys.length+'</strong><span>Unresolved frames</span></div><div class="metric"><strong>'+d.excluded_frame_keys.length+'</strong><span>Frames kept in movie</span></div></div><div class="metric-sub">Effective classifications use human decisions when present and otherwise the active model result. Model-only decisions are included; human review is optional. Changing frame inclusion resets gap-merge selections; reselect any cleared gaps you still want to bridge.</div></section>'+
   blockTimeline(d,frameMap)+
   '<section class="group"><div class="block-section-title"><h2>Detected sequences</h2><span class="groupmeta">Thumbnails open the full-size viewer</span></div><div class="block-grid">'+(sequenceHtml||'<div class="empty">No flagged sequences found.</div>')+'</div></section>'+
   '<section class="group"><div class="block-section-title"><h2>Gaps and exclusions</h2><span class="groupmeta">Only cleared gaps can be bridged</span></div>'+(gapHtml||'<div class="empty">No cleared gaps connect adjacent flagged sequences.</div>')+'</section>'+
   (excludedHtml?'<section class="group"><div class="block-section-title"><h2>Frames kept in movie</h2><span class="groupmeta">Uncheck to restore the frame to the cut</span></div><div class="block-grid">'+excludedHtml+'</div></section>':'')+
   (unresolvedHtml?'<section class="group"><h2>Unresolved frames</h2><div class="block-grid">'+unresolvedHtml+'</div></section>':'')+
   '<section class="group"><div class="block-section-title"><h2>Resulting blocks</h2><button id="saveBlockDraft" class="confirm">Save block revision</button></div><div class="block-grid">'+(blockHtml||'<div class="empty">No blocks to save.</div>')+'</div></section>';
  host.querySelectorAll('.thumb[data-frame-key]').forEach(button=>button.onclick=()=>openBlockImage(button.dataset.frameKey));
  const updateExclusions=(key,keep)=>{if(keep){if(!excludedFrameKeys.includes(key))excludedFrameKeys.push(key)}else{excludedFrameKeys=excludedFrameKeys.filter(item=>item!==key)}mergeSelections=[];loadBlockBuilder()};
  host.querySelectorAll('input[data-exclude-frame]').forEach(input=>input.onchange=()=>updateExclusions(input.dataset.excludeFrame,input.checked));
  host.querySelectorAll('input[data-restore-frame]').forEach(input=>input.onchange=()=>updateExclusions(input.dataset.restoreFrame,input.checked));
  host.querySelectorAll('.timeline-segment[data-jump]').forEach(button=>button.onclick=()=>{const target=$(button.dataset.jump);if(target)target.scrollIntoView({behavior:'smooth',block:'center'})});
  host.querySelectorAll('.block-gap input').forEach(input=>input.onchange=()=>{const pair=[input.dataset.left,input.dataset.right];mergeSelections=mergeSelections.filter(item=>item.join('|')!==pair.join('|'));if(input.checked)mergeSelections.push(pair);loadBlockBuilder()});
  const save=$('saveBlockDraft');
  if(save)save.onclick=async()=>{try{const saved=await api('/api/blocks',{method:'POST',body:JSON.stringify({merged_sequence_pairs:mergeSelections,excluded_frame_keys:excludedFrameKeys,save:true})});alert('Saved '+saved.path)}catch(error){alert('Could not save block revision: '+error.message)}};
 }catch(error){$('groups').innerHTML='<div class="empty">Unable to build blocks: '+esc(error.message)+'</div>'}
}
async function frameDecision(key,action){try{await api('/api/decisions/'+encodeURIComponent(key),{method:'PUT',body:JSON.stringify({action})});excludedFrameKeys=[];mergeSelections=[];await refresh()}catch(e){alert('Could not save human decision: '+e.message)}}
async function clearDecision(key){try{await api('/api/decisions/'+encodeURIComponent(key),{method:'DELETE'});excludedFrameKeys=[];mergeSelections=[];await refresh()}catch(e){alert('Could not clear human decision: '+e.message)}}
async function groupDecision(groupId,action){if(!window.confirm('Apply this decision to all remaining frames in this group? Existing human decisions will be preserved.'))return;try{await api('/api/group-decisions',{method:'POST',body:JSON.stringify({group_id:groupId,action,filter})});excludedFrameKeys=[];mergeSelections=[];await refresh()}catch(e){alert('Could not save group decision: '+e.message)}}
document.querySelectorAll('.tab').forEach(x=>x.onclick=()=>setFilter(x.dataset.filter));
$('manifestButton').onclick=()=>$('manifestFile').click();
$('manifestFile').onchange=async()=>{const file=$('manifestFile').files[0];if(!file)return;try{const manifest=JSON.parse(await file.text());mergeSelections=[];excludedFrameKeys=[];await api('/api/manifest',{method:'POST',body:JSON.stringify({manifest})});await refresh();}catch(e){alert('Could not load model manifest: '+e.message)}finally{$('manifestFile').value=''}};
function activeFrames(){return (data?.groups?.[filter]||[]).flatMap(group=>group.frames)}
let imageFrames=null;
function showImageAt(index,frames=activeFrames()){if(!frames.length)return;imageFrames=frames;imageIndex=(index+frames.length)%frames.length;const frame=frames[imageIndex];$('largeImage').src='/api/image/'+encodeURIComponent(frame.frame_key)+'?token='+encodeURIComponent(TOKEN);$('largeCaption').textContent=frame.frame_id+' · requested '+time(frame.requested_timestamp)+' · decoded '+time(frame.actual_timestamp)+' · '+(imageIndex+1)+' of '+frames.length;$('previousImage').disabled=frames.length<2;$('nextImage').disabled=frames.length<2}
function openImage(key,frames=activeFrames()){const index=frames.findIndex(x=>x.frame_key===key);if(index<0)return;showImageAt(index,frames);$('imageDialog').showModal()}
function allArchiveFrames(){return (data?.groups?.all||[]).flatMap(group=>group.frames)}
function openBlockImage(key){openImage(key,allArchiveFrames())}
$('previousImage').onclick=()=>showImageAt(imageIndex-1,imageFrames||activeFrames());$('nextImage').onclick=()=>showImageAt(imageIndex+1,imageFrames||activeFrames());$('closeImage').onclick=()=>$('imageDialog').close();
$('imageDialog').addEventListener('keydown',e=>{if(e.key==='ArrowLeft'){e.preventDefault();showImageAt(imageIndex-1)}if(e.key==='ArrowRight'){e.preventDefault();showImageAt(imageIndex+1)}});
refresh().catch(e=>{$('groups').innerHTML='<div class="empty">Unable to load review session: '+esc(e.message)+'</div>'});
</script></body></html>"""
    return page.replace("__TOKEN__", json.dumps(token)).encode("utf-8")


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


def create_directed_review_server(session, *, token=None):
    access_token = token or secrets.token_urlsafe(32)
    lock = threading.RLock()
    state = {"session": session}

    class Handler(BaseHTTPRequestHandler):
        server_version = "AEyesDirectedReview/2.0"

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
                "default-src 'none'; img-src 'self'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; connect-src 'self'; base-uri 'none'; frame-ancestors 'none'",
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
                        active = state["session"]
                        decisions = load_human_decisions(active)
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
                                "scene_title": active.scene_title,
                                "scene_start": str(active.scene_start),
                                "scene_end": str(active.scene_end),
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
                            },
                        )
                except DirectedReviewError as exc:
                    self.send_json(409, {"error": str(exc)})
                return
            if parsed.path == "/api/blocks":
                try:
                    with lock:
                        active = state["session"]
                        draft = build_block_draft(active, load_human_decisions(active))
                        self.send_json(200, {"draft": block_draft_payload(draft)})
                except (DirectedReviewError, ValueError) as exc:
                    self.send_json(409, {"error": str(exc)})
                return
            if parsed.path == "/api/reference":
                try:
                    with lock:
                        active = state["session"]
                        reference = export_human_reference(active)
                        write_human_reference(active)
                    self.send_json(200, reference)
                except (DirectedReviewError, OSError) as exc:
                    self.send_json(409, {"error": str(exc)})
                return
            if parsed.path.startswith("/api/image/"):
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
            try:
                body = self._read_body()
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
                            (temp_dir / "run-manifest.json").write_text(
                                json.dumps(manifest), encoding="utf-8"
                            )
                            state["session"] = load_directed_review_session_from_archive(
                                archive_root, temp_dir / "run-manifest.json"
                            )
                        finally:
                            shutil.rmtree(temp_dir, ignore_errors=True)
                    self.send_json(200, {"loaded": True, "run_id": state["session"].run_id})
                    return
                if path == "/api/blocks":
                    pairs = body.get("merged_sequence_pairs", [])
                    if not isinstance(pairs, list) or any(
                        not isinstance(pair, list)
                        or len(pair) != 2
                        or not all(isinstance(value, str) for value in pair)
                        for pair in pairs
                    ):
                        raise ValueError(
                            "merged_sequence_pairs must be a list of two-item sequence ID lists."
                        )
                    excluded = body.get("excluded_frame_keys", [])
                    if not isinstance(excluded, list) or not all(
                        isinstance(key, str) for key in excluded
                    ):
                        raise ValueError("excluded_frame_keys must be a list of frame-key strings.")
                    with lock:
                        active = state["session"]
                        draft = build_block_draft(
                            active,
                            load_human_decisions(active),
                            tuple((pair[0], pair[1]) for pair in pairs),
                            tuple(excluded),
                        )
                        path = save_block_draft(active, draft) if body.get("save") is True else None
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
                if path != "/api/group-decisions":
                    self.send_json(404, {"error": "Not found."})
                    return
                group_id, action, filter_name = (
                    body.get("group_id"),
                    body.get("action"),
                    body.get("filter"),
                )
                if not isinstance(group_id, str) or action not in {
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
                    decisions = load_human_decisions(active)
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
                        if filter_name == "all" or frame.model_classification == "unassessed":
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
                    updated = (
                        save_human_classifications(active, classifications)
                        if classifications
                        else {}
                    )
                self.send_json(
                    200, {"updated": len(updated), "preserved_existing_human_decisions": True}
                )
            except (
                ValueError,
                TypeError,
                DirectedReviewError,
                OSError,
                json.JSONDecodeError,
            ) as exc:
                self.send_json(400, {"error": str(exc)})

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
                    if frame.model_classification == "unassessed":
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
                    decision = save_human_classification(active, key, classification)
                self.send_json(
                    200,
                    {
                        "human_classification": decision.classification,
                        "updated_at": decision.updated_at,
                    },
                )
            except (ValueError, TypeError, DirectedReviewError, json.JSONDecodeError) as exc:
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
                    clear_human_classification(state["session"], key)
                self.send_json(200, {"cleared": True})
            except (DirectedReviewError, OSError) as exc:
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


def serve_directed_review_session(
    archive_directory: str | Path,
    *,
    manifest_path: str | Path | None = None,
    open_browser: bool = True,
) -> None:
    session = _resolve_initial_session(archive_directory, manifest_path)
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
    args = parser.parse_args(argv)
    try:
        serve_directed_review_session(args.archive_directory, manifest_path=args.manifest)
    except DirectedReviewError as exc:
        parser.error(str(exc))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
