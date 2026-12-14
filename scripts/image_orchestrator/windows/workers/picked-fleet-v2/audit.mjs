import fs from 'node:fs';
import {context,join,opt,read,hash} from '../rc-sync-v1/core.mjs';
for (const n of process.env.COMPUTERNAME==='DESKTOP-KLNUCK8'?['02','03']:['01']){
 const c=await context(n),d=join(c.rt,'picked-fleet-v2'),inv=opt(join(d,'inventory.json')),v=opt(join(d,'pending.json'));
 const j=v?c.jobs.get(v.child):null;
 console.log(JSON.stringify({n,picked:inv?.picked?.length,at:inv?.at,listing:v?.t?.listing,slot:v?.t?.slot,status:j?.status,
  progress:j?.phase,submitted:!!j?.submitted_at,last_error:j?.last_error_code??j?.error_code,expected:j?.expected_images,
  role:j?.prompt?.includes('CAM_CENTRAL_PICKED_ROLE_V2='+v?.t?.listing+'|'+v?.t?.pack+'\n'),
  reference:j?.references?.[0]?.sha256===v?.t?.design,
  png:!!j?.output_sha256,scene:j?.output_scene_qa?.status,hold:j?.output_assistant_qa?.status}));
 const l=read(join(c.rt,'skill-packs','jobs.json'));
 if(n==='01'){
  const accepted=new Set(inv.picked.filter(x=>x[3]==='ready'&&!x[4].length).map(x=>x[0]));
  console.log('legacy',l.auto.enabled,l.generation_paused,l.packs.filter(p=>accepted.has(p.listing_id)).map(p=>[p.listing_id,p.status,p.skill_version,p.current_slot,Object.keys(p.jobs||{}),Object.keys(p.outputs||{}),p.design_sha256===inv.picked.find(x=>x[0]===p.listing_id)[2],p.placement]));
  const queued=[...c.jobs.values()].filter(j=>j.status==='queued');
  console.log('queued',queued.map(j=>[j.task_type,!!j.submitted_at,j.attempts,l.packs.find(p=>Object.values(p.jobs||{}).includes(j.id))?.listing_id]));
 }
}