// Companion for CAM Picked. The server owns membership, tickets and slot history.
// No direct writes to the extension's queues, local packs or result files.
import fs from 'node:fs';
import path from 'node:path';
import {fileURLToPath,pathToFileURL} from 'node:url';
import {context,root,read,opt,save,join,check,tag,hash,strictRead,hex} from '../rc-sync-v1/core.mjs';
import {exclusive} from '../../scripts/fleet-v6-lock.mjs';
import {buildSkillImageJob} from '../../bridge/skill-image.mjs';
import {tenColors,tenPlan,tenMain,tenRoleInstruction} from '../../bridge/skill-pack-ten.mjs';
import {TEN_ORDER,TEN_VERSION,TEN_CONTRACT} from '../../bridge/skill-ten-policy.mjs';
import {SKILL_PACK_DRIVE_ROOT_ID} from '../../bridge/picked-skill-pack.mjs';
import {inspectSkillCollage} from '../../bridge/skill-collage-qa.mjs';
import {listingImageRoleMetadata} from '../../bridge/listing-image-color-metadata.mjs';
const protocol='cam-picked-fleet-v2',slug='print-variant-model-10-image';
const here=path.dirname(fileURLToPath(import.meta.url));
const stopped=()=>[join(here,'STOP'),join(root,'workers','image-recovery-v1','STOP'),
 join(root,'workers','cam-local-upscale-v1','stop-listing-monitor-v1')].some(x=>fs.existsSync(x));
const dir=c=>join(c.rt,'picked-fleet-v2');
const journal=c=>join(dir(c),'pending.json');
const key=t=>({listing:t.listing,ticket:t.ticket});
const png=b=>b.length>=57&&b.subarray(0,8).toString('hex')==='89504e470d0a1a0a';
const profiles={'DESKTOP-3FR0LF0':['01'],'DESKTOP-KLNUCK8':['02','03']}[process.env.COMPUTERNAME];

async function bridge(c,route='status',data){
 const token=fs.readFileSync(join(c.rt,'bridge-token.txt'),'utf8').trim();
 check(token.length>=32,'auth_unavailable');
 const url='http://127.0.0.1:'+(c.n==='03'?8801:8791)+'/v1/extension/'+route;
 const r=await fetch(url,{headers:{Authorization:'Bearer '+token,'Content-Type':'application/json'},
  method:data?'POST':'GET',body:data?JSON.stringify(data):undefined,redirect:'error',signal:AbortSignal.timeout(30000)});
 check(r.ok,'bridge_'+r.status);
 return r.json();
}
async function cam(c,data,route='picked-fleet',digest){
 const u=new URL(c.cfg.cam_origin);
 check(u.protocol==='https:'&&u.origin===c.cfg.cam_origin&&c.cfg.enabled===true,'origin');
 const url=new URL('/api/v1/etsy-spy/image-agents/'+encodeURIComponent(c.cfg.agent_id)+'/'+route,u);
 const r=await fetch(url,{method:'POST',cache:'no-store',redirect:'error',signal:AbortSignal.timeout(110000),
  headers:{Authorization:'Bearer '+c.cfg.token,'Content-Type':'application/json'},body:JSON.stringify(data)});
 if(!r.ok){
  const detail=(await r.json().catch(()=>({}))).detail;
  throw Error('cam_'+r.status+(/^[a-z_]{2,40}$/.test(detail)?'_'+detail:''));
 }
 if(digest){
  const b=Buffer.from(await r.arrayBuffer());
  check(b.length<=20*1024**2&&hex(digest)&&hash(b)===digest&&png(b),'reference_invalid');
  return b;
 }
 const out=await r.json();
 check(route==='listing-outputs'||out.protocol===protocol,'protocol');
 return out;
}
function roster(c){
 const packs=read(join(c.rt,'skill-packs','jobs.json')).packs;
 check(Array.isArray(packs),'inventory_missing');
 const ids=ps=>[...new Set(ps.map(p=>String(p.listing_id)))];
 return {local:ids(packs),active:ids(packs.filter(p=>['queued','running'].includes(p.status)))};
}
export function ready(s){
 return s.runtime_maintenance?.active===false && s.mode==='chatgpt_assist' &&
  s.extension_agent?.fresh===true && s.extension_agent?.script_current===true &&
  s.extension_agent.auto_enabled===true && !s.extension_agent.active_job && s.blocking_count===0 &&
  s.job_counts && !(s.job_counts.queued||0) && s.skill_picked_packs?.picked_scope?.status==='verified' &&
  s.queue_gate?.state==='ready' && s.skill_picked_packs?.generation_paused===false && s.skill_picked_packs.manual_image_qa===true;
}
function available(c,s){
 return ready(s)&&!stopped()&&!fs.existsSync(join(c.archive,'active.json'))&&
  ![...c.jobs.values()].some(j=>['queued','running','processing'].includes(j.status));
}
export function plan(t,geometry){
 check(TEN_ORDER.includes(t.slot)&&/^[0-9]{5,20}$/.test(t.listing)&&/^sp-[a-f0-9]{40}$/.test(t.pack)
  &&hex(t.design)&&hex(t.source)&&['front','back','left_chest','right_chest'].includes(t.placement),'grant_invalid');
 const code='C1717',shades=tenColors(code,geometry,'auto'),mode='product_with_background';
 const main=tenMain({main_image_option:mode,main_presentation:'auto'},code,t.placement);
 const p={id:t.pack,listing_id:t.listing,title:t.title,source_sha256:t.source,design_sha256:t.design,
  placement:t.placement,source_placement:t.placement,placements:[t.placement],mockup_size:'M',
  target_garment:code,garment_code:code,skill_name:slug,skill_version:TEN_VERSION,role_contract:TEN_CONTRACT,
  base_color:shades[0].name,base_color_hex:shades[0].hex,variants:shades.slice(1).map(x=>x.name),
  main_image_option:mode,main_presentation:main.resolved,main_presentation_selection:main,
  artwork_geometry:geometry,drive_root_folder_id:SKILL_PACK_DRIVE_ROOT_ID,images_per_generation:1};
 p.ten_plan=tenPlan(p,shades);
 return p;
}
export function request(p,slot,references){
 // A single role has a central owner, no local pack parent. Never attach a
 // local pack ID. CAM authorizes the precise listing + job digest before POST.
 const instruction=tenRoleInstruction(p,slot,{manualQa:true}).replace('CAM_PICKED_PACK_ID='+p.id,
   'CAM_CENTRAL_PICKED_ROLE_V2='+p.listing_id+'|'+p.id);
 const data={skill_name:slug,skill_installed_confirmed:true,expected_images:1,instruction,references};
 return {data,child:buildSkillImageJob(data).id};
}
async function prepare(c,t){
 const get=(slot,sha)=>cam(c,{op:'status',...key(t)},'picked-reference/'+slot,sha);
 const master=await get(0,t.design);
 const qa=c.inspectRasterQa(master,{kind:'remove_background',requirePrintSpec:false});
 check(qa.width>=512&&qa.height>=512&&qa.alpha_pixel_verified&&master.length<=8000000&&
  !qa.flags?.some(x=>['opaque_background','opaque_or_clipped_border','empty_artwork'].includes(x)),'master_qa');
 const p=plan(t,{width:qa.width,height:qa.height,bounds:qa.artwork_bounds,
  ink_rgb:qa.background_qa?.mean_ink_rgb,ink_palette:qa.background_qa?.ink_palette||[]});
 const refs=[],add=(role,file_name,sha256,b)=>refs.push({role,file_name,sha256,mime_type:'image/png',base64:b.toString('base64')});
 if(t.slot!==3)add('skill_reference_1','artwork-1.png',t.design,master);
 for(const n of t.slot===3?[4,5,6,7]:t.slot===1?[]:[1]){
  const h=t.references[n];
  check(hex(h),'reference_missing');
  add('photo_'+n,'approved-image-'+n+'.png',h,await get(n,h));
 }
 return {p,...request(p,t.slot,refs)};
}
export function referencePassed(w,h,scene,j){
 return w>=512&&h>=512&&scene.status==='no_center_seam_detected'&&
  (!j.output_scene_qa||j.output_scene_qa.status==='no_center_seam_detected')&&
  j.output_assistant_qa?.status!=='hold'&&j.output_quality_status!=='assistant_qa_failed'&&
  j.assistant_qa?.status!=='hold'&&j.qa_status!=='hold';
}
async function finish(c,v){
 const {t,child,p}=v,j=c.jobs.get(child);
 if(!j){
  // A lost response can never initiate another POST. Release only an
  // unstarted prepare, after consulting the original server-side grant.
  if(Date.now()-v.at>180000){
   const state=await cam(c,{op:'status',...key(t)}).catch(e=>{
    if(e.message==='cam_409_reservation_expired'||e.message==='cam_409_not_grant_owner')return null;
    throw e;
   });
   if(state?.task?.state==='started')await cam(c,{op:'defer',...key(t),reason:'unconfirmed'});
   save(join(dir(c),child+'.hold.json'),v);
   save(journal(c),null);
  }
  return {state:'submission_unconfirmed',listing:t.listing,slot:t.slot};
 }
 if(j.status!=='completed'){
  if(['failed','canceled','cancelled','rejected'].includes(j.status)){
   await cam(c,{op:'defer',...key(t),reason:'unconfirmed'});
   save(join(dir(c),child+'.hold.json'),v);
   save(journal(c),null);
  }
  return {state:'job_'+j.status,listing:t.listing,slot:t.slot};
 }
 check(j.id===child&&j.task_type==='generate_skill_image'&&j.expected_images===1&&
  j.prompt.includes('CAM_CENTRAL_PICKED_ROLE_V2='+t.listing+'|'+t.pack+'\n')&&
  j.prompt.includes('CURRENT ROLE: IMAGE '+t.slot+' / 10 ')&&
  JSON.stringify(j.references.map(x=>x.sha256))===JSON.stringify(v.shas),'child_mismatch');
 const f=path.resolve(j.output_path);
 check(path.dirname(f).toLowerCase()===join(c.rt,'results').toLowerCase(),'result_path');
 const b=strictRead(f,j.output_sha256);
 check(png(b),'result_png');
 const w=b.readUInt32BE(16),h=b.readUInt32BE(20),scene=inspectSkillCollage(b,{role:t.slot});
 const good=referencePassed(w,h,scene,j);
 const m=listingImageRoleMetadata(p,t.slot);
 const metadata=m.ok?{image_metadata_schema:'cam-listing-image-color-v1',sms_product_id:m.sms_product_id,
  image_role:m.image_role,color_name:m.color_name,color_hex:m.color_hex,color_source:m.color_source,
  color_match_status:m.color_match_status,variant_image:m.variant_image,color_catalog_date:m.catalog_date}:{};
 const body={listing_id:t.listing,pack_id:t.pack,source_job_id:child,slot:t.slot,expected_slots:10,
  source_sha256:t.source,design_sha256:t.design,placement:t.placement,garment_code:'C1717',
  drive_root_folder_id:SKILL_PACK_DRIVE_ROOT_ID,sha256:j.output_sha256,preview_only:w<2000||h<2000,
  fleet_reference_verified:good,fleet_ticket:t.ticket,...metadata,png_base64:b.toString('base64')};
 const ack=await cam(c,body,'listing-outputs');
 check(ack.ok===true&&['listing_id','pack_id','garment_code','design_sha256','sha256','placement','slot']
  .every(k=>ack[k]===body[k])&&ack.storage_root_folder_id===body.drive_root_folder_id&&
  (!body.preview_only||ack.preview_only===true),'ack_mismatch');
 save(join(dir(c),child+'.receipt.json'),ack);
 save(journal(c),null);
 return {state:'saved',listing:t.listing,slot:t.slot,reference:good};
}
async function work(c,mode){
 const v=opt(journal(c));
 if(mode==='--tick'&&v)return finish(c,v);
 const r=roster(c),s=await bridge(c),idle=available(c,s);
 const info={idle,local:r.local.length,active:r.active.length,gate:s.queue_gate?.state,
  maintenance:s.runtime_maintenance?.active,mode:s.mode,fresh:s.extension_agent?.fresh,
  current:s.extension_agent?.script_current,auto:s.extension_agent?.auto_enabled,blocking:s.blocking_count,
  queued:s.job_counts?.queued,paused:s.skill_picked_packs?.generation_paused,
  autoPack:s.skill_picked_packs?.auto?.enabled,live:!!s.extension_agent?.active_job,manual:s.skill_picked_packs?.manual_image_qa,pending:!!v};
 if(mode==='--preview')return {...info,sync:s.skill_picked_packs?.picked_scope?.status};
 const scan=await cam(c,{op:'scan',...r});
 save(join(dir(c),'inventory.json'),{at:Date.now(),...scan});
 const stats={...info,picked:scan.picked.length,recovery:scan.recovery.length,enqueued:scan.enqueued};
 if(mode==='--switch'&&!stopped()){
  check(scan.picked.length>0&&s.skill_picked_packs?.picked_scope?.status==='verified','unverified_scope');
  const old=read(join(c.rt,'skill-packs','jobs.json')).auto;
  const backup=join(dir(c),'previous-admission.json');
  if(old?.enabled===true){
   if(!fs.existsSync(backup))save(backup,old);
   await bridge(c,'skill-picked-auto',{enabled:false});
   check((await bridge(c)).skill_picked_packs.auto.enabled===false,'local_intake_active');
  }
  return {...stats,state:'cam_admission'};
 }
 if(mode!=='--tick'||!idle||stopped())return stats;
 check(s.skill_picked_packs.auto?.enabled===false,'local_intake_active');
 const result=await cam(c,{op:'claim'}),t=result.task;
 if(!t)return {...stats,state:result.reason,counts:result.counts};
 let prepared;
 try{
  check(scan.picked.some(x=>x[0]===t.listing&&x[2]===t.design&&x[3]==='ready'),'not_current');
  prepared=await prepare(c,t);
  check(!c.jobs.has(prepared.child),'existing_child');
  check(available(await context(c.n),await bridge(c)),'busy');
 }catch(e){
  await cam(c,{op:'defer',...key(t),reason:e.message==='busy'?'busy':e.message==='master_qa'?'qa_hold':'source_check'});
  return {state:'deferred',error:tag(e),listing:t.listing,slot:t.slot};
 }
 const {child,data,p}=prepared;
 const item={t,p,child,at:Date.now(),shas:data.references.map(r=>r.sha256)};
 save(journal(c),item);
 const started=await cam(c,{op:'start',child,...key(t)});
 check(started.task?.child===child&&started.task.state==='started'&&started.task.slot===t.slot,'not_started');
 check(!stopped(),'stopped');
 await bridge(c,'skill-image-jobs',data);
 return {state:'submitted',listing:t.listing,slot:t.slot};
}
export async function tick(mode){
 check(profiles&&['--preview','--scan','--tick','--switch'].includes(mode),'scope');
 if(stopped())return {state:'stopped'};
 return exclusive('picked-fleet-v2',async()=>{
  await Promise.all(profiles.map(async n=>{
   let summary;
   try{
    const c=await context(n);
    summary={n,...await work(c,mode),at:Date.now()};
   }catch(e){summary={n,error:tag(e),at:Date.now()};process.exitCode=1}
   if(mode==='--tick')save(join(here,n+'-status.json'),summary);
   console.log(JSON.stringify(summary));
  }));
  return {state:'done'};
 });
}
if(process.argv[1]&&pathToFileURL(path.resolve(process.argv[1])).href===import.meta.url)
 console.log(JSON.stringify(await tick(process.argv[2])));
