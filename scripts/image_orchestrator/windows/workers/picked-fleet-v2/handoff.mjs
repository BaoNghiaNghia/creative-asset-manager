// One-time volunteer handoff on the original owner only. No edits to any ledger.
import fs from 'node:fs';
import {context,join,read,save,opt,hash,check,hex,tag} from '../rc-sync-v1/core.mjs';
import {exclusive} from '../../scripts/fleet-v6-lock.mjs';
import {fetchSlotCoverage} from '../../bridge/daily-listing-reconcile.mjs';
import {TEN_VERSION,TEN_CONTRACT} from '../../bridge/skill-ten-policy.mjs';
const protocol='cam-picked-fleet-v2';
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

function unsent(c,scan){
 const ledger=read(join(c.rt,'skill-packs','jobs.json'));
 check(ledger.auto?.enabled===false,'legacy_automatic_admission_still_on');
 const result={}, byId=new Map(scan.picked.map(r=>[r[0],r]));
 for(const p of ledger.packs){
  const k=String(p.listing_id),x=byId.get(k);
  if(!x||x[3]!=='ready'||x[2]!==p.design_sha256||x[4].length||x[5]||
    p.status!=='queued'||p.skill_version!==TEN_VERSION||p.role_contract!==TEN_CONTRACT||
    p.garment_code!=='C1717'||p.current_slot!=null||p.current_qa_slot!=null||p.main_revision||
    p.daily_resume||Object.keys(p.daily_pending||{}).length||!p.jobs||Object.keys(p.jobs).length||
    !p.outputs||Object.keys(p.outputs).length||p.quality_attention?.length||
    ledger.packs.filter(other=>String(other.listing_id)===k).length!==1||
    [...c.jobs.values()].some(j=>j.prompt?.includes(p.id))) continue;
  result[k]=x[2];
 }
 return result;
}
const mode=process.argv[2];
try{
 check(process.env.COMPUTERNAME==='DESKTOP-3FR0LF0'&&['--preview','--offer','--confirm'].includes(mode),'scope');
 const res=await exclusive('picked-fleet-v2',async()=>{
  const c=await context('01'),s=await bridge(c);
  check(!s.runtime_maintenance?.active&&s.skill_picked_packs?.picked_scope?.status==='verified'&&
   !s.extension_agent?.active_job&&!s.blocking_count&&!opt(join(c.rt,'picked-fleet-v2','pending.json')),'in_use');
  const scan=await cam(c,{op:'scan',...roster(c)});
  const offers=unsent(c,scan);
  check(Object.keys(offers).length>0,'no_offer');
  const file=join(c.rt,'picked-fleet-v2','handoff.json');
  const out={listings:Object.keys(offers),mode};
  if(mode==='--preview')return out;
  if(mode==='--offer'){
   const ack=await cam(c,{op:'offer',offers});
   check(ack.count===out.listings.length,'wrong_count');
   save(file,{at:Date.now(),offers});
   return {...out,count:ack.count};
  }
  const prev=read(file);
  check(Date.now()-prev.at>=91000&&JSON.stringify(prev.offers)===JSON.stringify(offers),'verify_again');
  const cov=await fetchSlotCoverage({root:c.rt});
  check(out.listings.every(k=>!cov.picked.has(k)),'scope_not_released');
  const status=await bridge(c),current=status.skill_picked_packs?.picked_scope;
  check(current?.status==='verified'&&current.picked_count===cov.picked.size&&
   Date.parse(current.verified_at)>prev.at&&!status.extension_agent?.active_job&&!status.blocking_count,'refresh_required');
  const fresh=await context('01');
  check(JSON.stringify(unsent(fresh,scan))===JSON.stringify(offers),'legacy_changed');
  const ack=await cam(fresh,{op:'confirm',offers});
  check(ack.confirmed,'not_confirmed');
  save(file,{...prev,confirmed:Date.now()});
  return {...out,count:ack.count,verified:true};
 },12000);
 console.log(JSON.stringify(res));
}catch(e){console.error(tag(e));process.exitCode=1}
