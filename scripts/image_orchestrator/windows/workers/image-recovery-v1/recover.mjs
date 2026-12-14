// CAM Imagegen recovery companion. No generation, browser Send or lease mutation.
import fs from 'node:fs';
import path from 'node:path';
import {fileURLToPath,pathToFileURL} from 'node:url';
import {spawnSync} from 'node:child_process';
import {setTimeout as wait} from 'node:timers/promises';
import {context,read,save,opt,join,root,check,verify,tag,hash,receiptKey} from '../rc-sync-v1/core.mjs';
import {syncPreviews} from './private-previews.mjs';
import {transmit} from '../rc-sync-v1/upload.mjs';
import {exclusive} from '../../scripts/fleet-v6-lock.mjs';
import {dueIdle,ordered,classify,validSlot,focusNeeded,geminiAction,doubleCheck} from './policy.mjs';
const here=path.dirname(fileURLToPath(import.meta.url));
const profiles={'DESKTOP-3FR0LF0':['01','G'],'DESKTOP-KLNUCK8':['02','03']}[process.env.COMPUTERNAME];
const stateDir=join(root,'.runtime','image-recovery-v1');
const stopped=()=>fs.existsSync(join(here,'STOP'))||fs.existsSync(join(root,'workers','cam-local-upscale-v1','stop-listing-monitor-v1'));
const now=Date.now;

const uid=/^[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}$/;
const exec=(cmd,args,timeout=20000)=>spawnSync(cmd,args,{cwd:root,timeout,encoding:'utf8',windowsHide:true,maxBuffer:131072});
const local=(n,p)=>join(stateDir,n+'-'+p+'.json');
const ageMs=ms=>Number.isFinite(ms)&&now()>=ms?now()-ms:Infinity;
const locked=(x)=>x?.hold===true||x?.until>now();
async function fetchList(cfg){
 const u=new URL(cfg.cam_origin);
 check(u.protocol==='https:'&&u.origin===cfg.cam_origin&&cfg.enabled===true,'origin');
 const url=new URL('/api/v1/etsy-spy/image-agents/'+encodeURIComponent(cfg.agent_id)+'/recovery',u);
 let after='',rows=[],seen=new Set();
 for(let n=0;n<80;n++){
  if(after)url.searchParams.set('after',after);
  const r=await fetch(url,{headers:{Authorization:'Bearer '+cfg.token},cache:'no-store',redirect:'error',signal:AbortSignal.timeout(14000)});
  check(r.ok,'inbox_http_'+r.status);
  const body=await r.json();
  check(body.protocol==='cam-image-recovery-v1'&&body.allow_send===false&&Array.isArray(body.entries),'protocol');
  for(const x of body.entries){
   check(uid.test(x.id)&&!seen.has(x.id)&&/^[0-9]{5,20}$/.test(x.listing)&&/^[a-f0-9]{64}$/.test(x.source)&&
     ['picked','eligible'].includes(x.group)&&typeof x.source_hold==='boolean','invalid_row');
   seen.add(x.id);rows.push(x);
  }
  if(body.next===null)return rows;
  check(/^[pe]\/[0-9a-f-]{36}$/.test(body.next)&&after!==body.next,'invalid_cursor');after=body.next;
 }
 throw Error('inbox_limit');
}
function primaryAck(c,r){
 const a=opt(join(c.archive,'acknowledged',r.id+'.json'));
 check(a?.task?.id===r.id&&a.task.tenant_id===c.cfg.tenant_id&&a.task.listing_key===r.listing&&
     a.state==='acknowledged'&&a.result?.source_sha256===r.source,'ack_mismatch');
 return a;
}
async function bridge(c,action=null){
 const token=fs.readFileSync(join(c.rt,'bridge-token.txt'),'utf8').trim();
 const suffix=action?'foreground-v6':'status';
 const res=await fetch('http://127.0.0.1:'+(c.n==='03'?8801:8791)+'/v1/extension/'+suffix,{
  headers:{Authorization:'Bearer '+token,'Content-Type':'application/json'},method:action?'POST':'GET',
  body:action?JSON.stringify(action):undefined,redirect:'error',signal:AbortSignal.timeout(3000)});
 check(res.ok,'bridge_status');return res.json();
}
async function focus(c,s,prev,live){
 const eligible=focusNeeded(s);
 let out={eligible,at:now(),attempt:prev?.attempt??0,state:eligible?'observe':(s.job_counts?.queued??0)===0?'idle':'normal'};
 if(!live||!doubleCheck(prev,eligible,now())||stopped())return out;
 if(!focusNeeded(await bridge(c)))return out;
 const grant=await bridge(c,{action:'acquire'});
 if(!grant.granted||grant.hold_ms!==12000||!/^[a-f0-9]{48}$/.test(grant.token))return {...out,state:'ticket_busy'};
 try{
  const again=await bridge(c);
  if(!focusNeeded(again)||stopped())return out;
  const r=exec('powershell.exe',['-NoProfile','-NonInteractive','-File',join(here,'focus.ps1'),c.n],6000);
  out={...out,attempt:now(),state:r.status===0&&r.stdout.trim()==='verified'?'window_verified':'window_guarded'};
 }finally{await bridge(c,{action:'release',token:grant.token}).catch(()=>{})}
 return out;
}
async function geminiContext(){
 const base=join(root,'workers/gemini-independent-v1'),ex=join(base,'.runtime/extraction');
 const client=await import(pathToFileURL(join(base,'agent/cam-client.mjs')));
 const cfg=client.validateConfig(read(join(ex,'cam-gemini-config.json')));
 check(cfg.enabled&&cfg.tenant_id==='creative-assets-prod'&&hash(cfg.agent_id).slice(0,16)==='f39a757f4b0c42c1','gemini_identity');
 const mod=await import(pathToFileURL(join(base,'agent/gemini-production-bridge.mjs')));
 return {n:'G',cfg,ex,archive:join(ex,'cam',cfg.agent_id),client,mod};
}
function lite(action){
 const r=exec(process.execPath,['scripts/gemini-lite.mjs',action],action==='start'?45000:13000);
 check(r.status===0,'lite_'+action+'_failed');
 return JSON.parse(r.stdout.trim().split('\n').at(-1));
}
async function reconnect(prev,live){
 let s;
 const deadline=now()+24000;
 for(let i=0;i<5&&now()<deadline;i++){
  try{s=lite('status')}catch{s=null}
  if(geminiAction(s)!=='hold'||s?.journal_present||s?.auto===false)break;
  if(s?.browser?.reason!=='gemini_own_queue_unverified'&&i>=2)break;
  if(i<4)await wait(Math.min(1200*2**i,4000));
 }
 let state=geminiAction(s),eligible=state==='start',attempt=prev?.attempt??0;
 if(live&&doubleCheck(prev,eligible,now())&&!stopped()&&geminiAction(lite('status'))==='start'){
  attempt=now();lite('start');state=geminiAction(lite('status'));
 }
 return {state,eligible,attempt,at:now(),reason:state==='hold'?s?.browser?.reason??s?.phase??'unknown':null};
}
async function publish(c,r,slot,live){
 const id=r.id,j=c.jobs.get(slot.browser_job_id),p=c.parents.get(id);
 if(!validSlot(p,j,slot,r))return 'pending';
 const key=receiptKey({job_id:id,position:slot.position,variant:slot.variant,output_sha256:j.output_sha256});
 const retry=join(c.dir,'retry',key+'.json');
 const done=()=>fs.existsSync(join(c.dir,'receipts',key+'.json'))||fs.existsSync(join(c.ex,'design-mappings',id,'orchestrator-published.json'));
 if(done())return 'recorded';
 if(locked(opt(retry)))return 'backoff';
 const payload=verify(c,id,slot,j,j.output_sha256);
 if(!live)return 'verified';
 const gate=await c.gate.probeCamImagegenDrive(c.cfg);
 check(gate.ready&&gate.native_master_supported,'drive_not_ready');
 const result=await c.gate.withPublisherAdmission(c.ex,async()=>{
  if(done()||locked(opt(retry))||stopped())return 'paused';
  const cur=await context(c.n);primaryAck(cur,r);
  const q=cur.parents.get(id),s=q.placement_children.find(x=>x.browser_job_id===j.id),child=cur.jobs.get(j.id);
  check(s&&validSlot(q,child,s,r)&&child.output_sha256===j.output_sha256,'slot_changed');
  check((await bridge(cur)).runtime_maintenance?.active===false,'maintenance');
  const freshBody=verify(cur,id,s,child,j.output_sha256);
  check(receiptKey(freshBody)===key&&hash(JSON.stringify(freshBody))===hash(JSON.stringify(payload)),'payload_changed');
  if(stopped())return 'paused';
  try{return await transmit(cur,freshBody)}
  catch(e){
   const reason=tag(e),tries=(opt(retry)?.tries??0)+1;
   save(retry,{id,sha:j.output_sha256,reason,tries,at:new Date(),hold:/^http_40[139]|^http_422|conflict|mismatch/.test(reason),
     until:now()+Math.min(21600000,60000*2**Math.min(tries,9))});throw e;
  }
 });
 return result?.publisher_busy?'busy':result;
}
function inspectChat(c,r,index,events){
 const parent=c.parents.get(r.id);
 check(parent?.references?.[0]?.sha256===r.source,'source_mismatch');
 primaryAck(c,r);
 const slots=parent.placement_children??[],ids=new Set([parent.browser_job_id,parent.scan_browser_job_id,...slots.map(s=>s.browser_job_id)]);
 const kids=[...ids].map(id=>c.jobs.get(id)).filter(Boolean);
 const late=kids.some(j=>j.status!=='completed'&&(index.has(j.id)||j.native_upscale?.source_sha256||j.output_sha256||
   events.has(j.id)));
 return classify(r,kids,late);
}
async function inspectGemini(c,r){
 primaryAck(c,r);
 if(r.source_hold||r.reason==='gemini_provider_refusal')return 'source_hold';
 const status=await c.mod.recoverGeminiArchivedMappings({root:c.ex,config:c.cfg,parentId:r.id,remote:c.client.remoteRequest,apply:false});
 // The existing Listing Monitor owns Gemini's session-bound upload. Never race it.
 if(status.source_hold)return 'source_hold';
 if(status.pending)return 'awaiting_gemini_publisher';
 if(r.reason==='gemini_send_receipt_unverified')return 'verify_send';
 return status.recovered?'gemini_ack':'verify_original';
}
async function cycle(n,live,init){
 const gem=n==='G',c=gem?await geminiContext():await context(n);
 const prev=opt(local(n,'health')),s=gem?null:await bridge(c);
 const h=gem?await reconnect(prev,live):await focus(c,s,prev,live);
 if(live)save(local(n,'health'),h);
 const agent=opt(join(c.archive,'agent-runtime-status.json'));
 const idle=dueIdle(agent,now())&&!fs.existsSync(join(c.archive,'active.json'));
 const unavailable=gem?h.state!=='ready':s.runtime_maintenance?.active!==false;
 const file=local(n,'queue'),prior=opt(file)??{checks:{}};
 // The owner can look for existing files even during quota. It cannot render on this path.
 const recent=ageMs(prior.at)<300000;
 let rows=prior.rows,at=prior.at;
 if(init||!recent||!rows){
  rows=await fetchList(c.cfg);at=now();
 }
 const memo=prior.checks??{},results={},sync={},index=new Set(),events=new Set();
 if(!gem){
  for(const f of fs.readdirSync(join(c.rt,'results'))){
   const m=/^(or-[0-9a-f]{40})-[a-f0-9]{16}\.png$/.exec(f);if(m)index.add(m[1]);
  }
  const inventory=opt(join(root,'workers','cam-local-upscale-v1','listing-monitor-v1',n,'observations.json'));
  for(const e of inventory?.events??[])if(['verified_original','quarantine'].includes(e.code))events.add(e.child);
 }
 const count=(m,k)=>m[k]=(m[k]??0)+1;
 // Upload work is independent from generation and cannot consume a new-job slot.
 // Match verified children even if a sibling is awaiting QA, a retry or a late result.
 if(!gem&&!unavailable){
  let attempts=0;
  for(const r of rows){
   if(attempts>=8||stopped())break;
   const p=c.parents.get(r.id);
   if(!p||r.source_hold)continue;
   for(const slot of p.placement_children??[]){
    const j=c.jobs.get(slot.browser_job_id);
    if(!validSlot(p,j,slot,r))continue;
    if(attempts>=8)break;
    try{
     primaryAck(c,r);
     const result=await publish(c,r,slot,live);count(sync,result);
     if(!['recorded','backoff'].includes(result))attempts++;
    }catch(e){const code=tag(e);count(sync,code);attempts++;if(/^http_(401|403|429|50)/.test(code)){attempts=8;break}}
   }
  }
 }
 // Review PNGs never become mapped designs or consume a generation slot.
 if(!gem&&!unavailable&&!stopped()){
  try{sync.private_previews=await syncPreviews(c,rows,{live,stopped})}
  catch(e){sync.private_preview_error=tag(e)}
 }
 // A first inventory is read-only. Slow checks run after a fresh empty claim.
 // Offline/paused owners may only index file evidence, never acquire a lease.
 const checkable=init||idle||(!gem&&s.queue_gate?.state==='cooldown');
 let checked=0;
 if(checkable){
  // An explicit inventory run rechecks the current Picked evidence immediately.
  // Periodic ticks retain the per-source cooldown.
  for(const r of ordered(rows,init?{}:memo,now(),init?48:16)){
   if(stopped())break;
   let outcome;
   try{outcome=gem?await inspectGemini(c,r):inspectChat(c,r,index,events)}catch(e){outcome=tag(e)}
   const at=now();
   memo[r.id]={at,source:r.source,group:r.group,outcome,until:at+(r.group==='picked'?900000:7200000),send:false};
   checked++;count(results,outcome);
  }
 }
 const current=new Set(rows.map(r=>r.id));
 const checks=Object.fromEntries(Object.entries(memo).filter(([id])=>current.has(id)));
 const summary={n,at:now(),picked:rows.filter(x=>x.group==='picked').length,total:rows.length,
  idle,health:h.state,checked,seen:Object.keys(checks).length,results,sync,send:false,live};
 if(live){save(file,{at,rows,checks});save(local(n,'status'),summary)}
 return summary;
}
export async function tick(op){
 check(profiles&&['--preview','--tick','--initialize'].includes(op),'scope');
 if(stopped())return {state:'stopped'};
 return exclusive('recovery-v1',async()=>{
  // A stalled Windows Task Scheduler instance may swallow every new trigger.
  // Keep the same verified monitor and its immutable receipt checks.
  if(op==='--tick'&&profiles.includes('02')&&!stopped()){
   const home=join(root,'workers','cam-local-upscale-v1');
   const stale=profiles.some(n=>ageMs(opt(join(home,'listing-monitor-v1',n,'status.json'))?.at)>105000);
   if(stale){
    const result=exec(process.execPath,[join(home,'observe-listings.mjs'),'--tick'],45000);
    if(result.status!==0)console.log(JSON.stringify({monitor:'refresh_failed',code:result.status}));
   }
  }
  for(const n of profiles){
   try{console.log(JSON.stringify(await cycle(n,op!=='--preview',op!=='--tick')))}
   catch(e){console.log(JSON.stringify({n,error:tag(e),send:false}));process.exitCode=1}
  }
  return {state:'done'};
 });
}
if(process.argv[1]&&pathToFileURL(path.resolve(process.argv[1])).href===import.meta.url)
 console.log(JSON.stringify(await tick(process.argv[2])));