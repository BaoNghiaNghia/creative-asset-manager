// Send local evidence to CAM's private viewer only. Never touch design mappings,
// generation state, source holds or the ledger used by the normal publisher.
import fs from 'node:fs';
import path from 'node:path';
import {check,checkedPlan,hash,hex,join,opt,receiptKey,save,strictRead,tag} from '../rc-sync-v1/core.mjs';


export function deferredDigest(j){
 const u=j?.native_upscale,d=j?.defer_resolution,r=j?.history_send_receipts?.[0];
 if(j?.status!=='deferred_review'||j.output_sha256||j.output_path||j.lease_token||j.browser_lane_pinned||j.send_review_hold||
    u?.schema!=='cam-native-chat-upscale-v1'||u.state!=='source_ready'||u.native_preserved!==true||u.print_ready!==false||
    u.send_fenced_at||!hex(u.source_sha256)||!hex(u.lease_sha256)||!j.prompt||
    !['auto_rotate_10m_v1','local_upscale_queued'].includes(d?.reason)||d.prior_lease_sha256!==u.lease_sha256||
    j.history_send_receipts?.length!==1||j.attempts!==1||r?.schema!=='cam-send-provenance-v1'||
    r.attempt!==1||r.job_id!==j.id||r.lease_sha256!==u.lease_sha256||r.prompt_sha256!==hash(j.prompt)||
    r.source_sha256s?.length!==1||r.source_sha256s[0]!==j.references?.[0]?.sha256)return null;
 const start=Date.parse(d.attempt_started_at),end=Date.parse(d.deferred_at);
 if(![r.dispatched_at,r.acknowledged_at].every(t=>Date.parse(t)>=start-5000&&Date.parse(t)<=end+3000))return null;
 return u.source_sha256;
}

export function candidates(c,rows){
 const out=[];
 for(const r of rows){
  const p=c.parents.get(r.id);
  if(r.source_hold!==false||p?.status!=='needs_attention'||p.source_review||
     p.last_error==='watermark_protected_source'||p.route!=='chatgpt'||p.task_type!=='extract_print'||
     p.references?.length!==1||p.references[0].sha256!==r.source||!hex(r.source))continue;
  const slots=p.placement_children?.length?p.placement_children:[{browser_job_id:p.browser_job_id}];
  for(const slot of slots){
   const j=c.jobs.get(slot.browser_job_id);
   const deferred=deferredDigest(j);
   if(!deferred&&(j?.status!=='completed'||!hex(j.output_sha256)||!j.output_path))continue;
   if(
      j.task_type!=='extract_print'||(j.result_kind??'png')!=='png'||j.source_review||
      j.defer_resolution?.reason==='watermark_protected_source')continue;
   const info={job_id:r.id,listing_id:r.listing,source_sha256:r.source,output_sha256:deferred||j.output_sha256,
      position:slot.position??'unknown',variant:slot.variant??1};
   const key=receiptKey(info);
   if(fs.existsSync(join(c.dir,'receipts',key+'.json'))||
      fs.existsSync(join(c.ex,'design-mappings',r.id,'orchestrator-published.json')))continue;
   out.push({r,p,slot,j,info,key,deferred});
  }
 }
 return out;
}

function evidence(c,{r,p,slot,j,info,deferred}){
 const ack=opt(join(c.archive,'acknowledged',r.id+'.json'));
 check(ack?.state==='acknowledged'&&ack.task?.id===r.id&&ack.task.tenant_id===c.cfg.tenant_id&&
   ack.task.listing_key===r.listing&&ack.orchestrator?.id===p.id&&ack.orchestrator.source_sha256===r.source&&
   ack.result?.source_sha256===r.source&&ack.result.status==='needs_ai'&&ack.result.engine==='ai_review','unbound_ack');
 if(p.placement_children?.length)checkedPlan(p,slot,j);
 else check(j.id===p.browser_job_id&&j.references?.length===1&&j.references[0].sha256===r.source,'unbound_single');
 const originals=['jpg','jpeg','png','webp'].map(ext=>join(c.archive,'sources',r.id+'.'+ext)).filter(f=>fs.existsSync(f));
 check(originals.length===1,'source_count');
 strictRead(originals[0],r.source);
 check(/^or-[a-f0-9]{40}$/.test(j.id),'child_id');
 check(info.output_sha256!==r.source&&info.output_sha256!==j.references[0].sha256,'unchanged_source');
 const f=deferred?join(c.rt,'native-upscale-sources',j.id+'-'+deferred+'.png'):join(c.rt,'results',j.id+'-'+info.output_sha256.slice(0,16)+'.png');
 if(!deferred)check(path.resolve(j.output_path).toLowerCase()===f.toLowerCase(),'child_path');
 const png=strictRead(f,info.output_sha256);
 check(png.toString('hex',0,8)==='89504e470d0a1a0a','invalid_png');
 const qa=c.inspectRasterQa(png,{kind:'extract_print',requirePrintSpec:false});
 if(deferred)check(qa.width===j.native_upscale.source_width&&qa.height===j.native_upscale.source_height,'native_size');
 check(qa.alpha_pixel_verified===true&&Number.isFinite(qa.transparent_fraction)&&Number.isFinite(qa.partial_fraction),'alpha');
 const kind=qa.transparent_fraction===0&&qa.partial_fraction===0?'opaque_design':'held_design';
 return {kind,...info,print_ready:false,review_only:true,png_base64:png.toString('base64')};
}

export async function syncPreviews(c,rows,{live=false,limit=3,stopped=()=>false,report=()=>{}}={}){
 const counts={},count=k=>counts[k]=(counts[k]??0)+1;
 check(c.cfg.enabled&&c.cfg.tenant_id==='creative-assets-prod'&&c.cfg.cam_origin==='https://creative-assets.ddns.net','preview_origin');
 const url=new URL('/api/v1/etsy-spy/image-agents/'+encodeURIComponent(c.cfg.agent_id)+'/internal-review',c.cfg.cam_origin);
 let work=0;
 for(const x of candidates(c,rows)){
  if(work>=limit||stopped())break;
  const file=join(c.rt,'image-recovery-v1','private-previews',x.key+'.json');
  try{
   const old=opt(file);
   if(old?.sha===x.info.output_sha256&&old.source===x.r.source&&old.listing===x.r.listing){
    if(old.review_id){count('recorded');continue}
    if(old.retry>Date.now()){count('backoff');continue}
   }
   work++;
   const data=evidence(c,x);
   if(!live){count(data.kind);report(x.r.listing,data.kind);continue}
   if(stopped())break;
   const res=await fetch(url,{method:'POST',redirect:'error',signal:AbortSignal.timeout(20000),
    headers:{Authorization:'Bearer '+c.cfg.token,'Content-Type':'application/json'},body:JSON.stringify(data)});
   check(res.ok,'preview_http_'+res.status);
   const a=await res.json();
   check(a.ok===true&&a.status==='internal_review'&&a.print_ready===false&&a.listing_id===x.r.listing&&
    a.output_sha256===x.info.output_sha256&&/^[a-f0-9-]{36}$/.test(a.review_id),'preview_ack');
   save(file,{sha:a.output_sha256,source:x.r.source,listing:x.r.listing,review_id:a.review_id,at:Date.now()});
   count(a.already_saved?'existing':'saved');report(x.r.listing,a.already_saved?'existing':'saved');
  }catch(e){
   const reason=tag(e);
   count(reason);report(x.r.listing,reason);
   if(live)save(file,{listing:x.r.listing,sha:x.info.output_sha256,source:x.r.source,reason,
     retry:Date.now()+(/^preview_http_40[139]|^preview_http_422/.test(reason)?21600000:900000)});
   if(/^preview_http_(401|403|429|50)/.test(reason))break;
  }
 }
 return counts;
}
