// Reconcile terminal, quota-denied CAM roles on their original CLI only.
// Never start an image, change a lease, or modify a previous Send.
import fs from 'node:fs';
import {join} from 'node:path';
import {DatabaseSync} from 'node:sqlite';
import {binding,home,browserOff,request,sha,regular,atomic} from './binding.mjs';
import {settled} from './settle-quota-v1.mjs';
import {context,check,tag} from '../CAM Image Extension/workers/rc-sync-v1/core.mjs';
import {validate} from '../CAM Image Extension/workers/picked-fleet-v2/sync-transient-1218.mjs';

const read=f=>JSON.parse(regular(f,512000));
const opt=f=>fs.existsSync(f)?read(f):null;
const exists=f=>fs.lstatSync(f,{throwIfNoEntry:false})!==undefined;
const accepted=new Set(['CAM_limited','CAM_no_credits']);
export function verifiedArchive(copy,row,ack,t,n){
 const r=copy?.transport;
 return !!(r&&copy.n===n&&copy.no_replay===true&&copy.cam_image_receipt===false&&
  !copy.uncertain&&!copy.digest&&!copy.quality&&copy.id===row.id&&copy.listing===t.listing&&
  copy.design===t.design&&copy.source===t.source&&copy.pack===t.pack&&copy.slot===t.slot&&
  copy.confirmedReview?.binding===ack.binding&&copy.confirmedReview?.at===ack.at&&
  row.phase==='review_parked'&&row.note==='reviewed_no_png_no_replay'&&!row.digest&&
  r.phase==='result_hold'&&r.id===row.id&&r.thread===row.thread&&accepted.has(r.note)&&
  !r.digest&&r.updated<=ack.at&&row.updated>=ack.at);
}
export function sameRole(state,t,child){
 return !!(state&&state.state==='review'&&state.reason==='unconfirmed'&&state.child===child&&
  ['listing','pack','slot','design','source','placement','render_policy'].every(k=>state[k]===t[k])&&
  JSON.stringify(state.references)===JSON.stringify(t.references));
}

async function verify(c,b,id,archive,dir,stopped){
 const file=s=>join(dir,id+'.'+s+'.json');
 const copy=read(join(archive,id+'.preserved-review.json')),r=copy.transport;
 const v=read(file('hold')),ack=read(file('review')),t=v.t,j=c.jobs.get(id);
 const db=new DatabaseSync(join(b.dir,'execution.sqlite'),{readOnly:true});
 let row;
 try{row=db.prepare('SELECT id,phase,note,thread,digest,updated FROM jobs WHERE id=?').get(id)}
 finally{db.close()}
 check(verifiedArchive(copy,row,ack,t,c.n),'archive_changed');
 check(t.render_policy==='C1717_SKILL_ONLY_V1'&&v.autoTen===true&&v.skillOnly===true&&
  (t.recovery_attempt||0)<2&&Number.isSafeInteger(ack.at)&&Date.now()>=ack.at+60000,'scope');
 validate(c,j,v,ack,t.listing,id);
 const clear=()=>{
  const folder=join(b.profile,'generated_images',r.thread);
  check(!stopped()&&!exists(join(home,'supervisor-state','PAUSE'))&&!exists(join(b.dir,'STOP'))&&
    browserOff(b)&&!opt(join(dir,'pending.json')),'paused_or_busy');
  check(!['internal-review','receipt','empty-confirmed','visual','composite','stock-receipt'].some(k=>exists(file(k)))&&
    !exists(join(b.dir,'result-'+sha(id)+'.json'))&&!exists(join(archive,id+'.handoff.json'))&&
    !exists(join(b.dir,'listing-empty-'+sha(id)+'.json')),'delivery_present');
  check(!exists(folder)||fs.realpathSync(folder).toLowerCase()===folder.toLowerCase()&&
    !fs.lstatSync(folder).isSymbolicLink()&&fs.readdirSync(folder).length===0,'png_present');
 };
 check(/^[0-9a-f-]{36}$/.test(r.thread),'invalid_thread');
 clear();
 const q=await request(b,'/v1/assisted/jobs/'+id);
 check(q.output_count===0&&settled(r,{output_count:q.output_count,...j},v,ack,Date.now())&&
   settled(r,{...q,references:q.references??j.references},v,ack,Date.now()),'late_or_incomplete');
 clear();
 const evidence=sha(JSON.stringify([c.n,id,t.slot,r.thread,r.note,r.updated,ack.at,ack.binding,v.prompt_sha256,v.shas]));
 return {t,evidence,signal:r.note};
}

export async function sweepQuota(c,call,stopped,preview=false){
 const b=binding(c.n),dir=join(c.rt,'picked-fleet-v2'),archive=join(b.dir,'picked-1217-preserved-reviews');
 const out=[];
 if(stopped()||!fs.existsSync(archive)||opt(join(dir,'pending.json')))return out;
 check(c.cfg.tenant_id==='creative-assets-prod'&&c.cfg.cam_origin==='https://creative-assets.ddns.net'&&
  c.cfg.enabled&&sha(c.cfg.agent_id).slice(0,16)===b.fingerprint,'device');
 const items=fs.readdirSync(archive).filter(n=>/^sg-[a-f0-9]{40}\.preserved-review\.json$/.test(n))
  .map(n=>[n,fs.statSync(join(archive,n)).mtimeMs]).sort((a,b)=>b[1]-a[1]);
 for(const [name] of items){
  if(stopped()||(!preview&&out.length>=2))break;
  const id=name.split('.')[0],delay=join(dir,id+'.quota-delay-v2.json'),confirmed=join(dir,id+'.empty-confirmed.json');
  let key,slot;
  try{
   if(exists(confirmed)||(!preview&&opt(delay)?.until>Date.now()))continue;
   const a=read(join(archive,name));
   if(!accepted.has(a.transport?.note)||a.uncertain||!a.confirmedReview||a.confirmedReview.at+60000>Date.now())continue;
   key=a.listing;slot=a.slot;
   const {t,evidence,signal}=await verify(c,b,id,archive,dir,stopped);
   const ref={listing:key,ticket:t.ticket};
   const s=await call(c,{op:'status',...ref});
   check(sameRole(s.task,t,id),'server_changed');
   const fresh=await context(c.n);
   const again=await verify(fresh,b,id,archive,dir,stopped);
   check(again.evidence===evidence&&again.signal===signal&&!stopped(),'receipt_changed');
   if(preview){out.push({key,slot,state:'verified'});continue}
   const result=await call(fresh,{op:'empty_role',...ref,child:id,empty_reason:'quota_exhausted',
    quota_signal:signal,evidence,skill_only:true,visual_policy:t.visual_policy,render_policy:t.render_policy});
   check(result.slot===slot,'role_changed');
   if(result.observing===true&&!result.recorded){
    atomic(delay,{until:Date.now()+61000,state:'recheck'});
    out.push({key,slot,state:'observing'});continue;
   }
   check(result.recorded===true&&[1,2].includes(result.attempt),'receipt_mismatch');
   atomic(confirmed,{child:id,listing:key,slot,reason:'quota_exhausted',at:Date.now(),attempt:result.attempt});
   out.push({key,slot,state:'released',attempt:result.attempt});
  }catch(e){
   const error=tag(e);
   if(!preview)atomic(delay,{until:Date.now()+(/cam_409|server_changed|delivery_present|png_present|scope/.test(error)?21600000:300000),error});
   out.push({key,slot,error});
  }
 }
 return out;
}
