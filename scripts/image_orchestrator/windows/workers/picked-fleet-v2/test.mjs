import assert from 'node:assert/strict';
import fs from 'node:fs';
import {plan,request,ready,referencePassed} from './dispatch.mjs';
import {context,join,read,hash} from '../rc-sync-v1/core.mjs';
import {TEN_ORDER} from '../../bridge/skill-ten-policy.mjs';
const t={source_reference:{region:'front_center',box:null},listing:'1234567890',design:'a'.repeat(64),source:'b'.repeat(64),pack:'sp-'+'1'.repeat(40),title:'Sample listing',placement:'front'};
const ids=new Set();
for(const slot of TEN_ORDER){
 const p=plan({...t,slot},{width:1024,height:1024,ink_rgb:[24,40,30]});
 const {data,child}=request(p,slot,(slot===3?[4,5,6,7]:[0]).map(i=>({role:'r'+i,sha256:hash('a'+i)})));
 assert(!ids.has(child));ids.add(child);assert(data.instruction.includes('CURRENT ROLE: IMAGE '+slot+' / 10 '));
 assert(data.instruction.includes('CAM_CENTRAL_PICKED_ROLE_V2='+t.listing+'|'+p.id));
}
assert.equal(ids.size,10);
assert.equal(ready({}),false);
const scene={status:'no_center_seam_detected'};
assert.equal(referencePassed(1254,1254,scene,{}),true);
for(const job of [{output_assistant_qa:{status:'hold'}},{output_quality_status:'assistant_qa_failed'},
  {output_scene_qa:{status:'suspected_collage'}}])assert.equal(referencePassed(1254,1254,scene,job),false);
console.log('verified 10 distinct roles and reference holds');
if(process.argv.includes('--inspect')){
 for(const n of process.env.COMPUTERNAME==='DESKTOP-KLNUCK8'?['02','03']:['01']){
 const c=await context(n),token=fs.readFileSync(join(c.rt,'bridge-token.txt'),'utf8').trim();
 const r=await fetch('http://127.0.0.1:'+(n==='03'?8801:8791)+'/v1/extension/status',{headers:{Authorization:'Bearer '+token},redirect:'error'});
 const s=await r.json();
 const fields=['extension_agent','queue_gate','job_counts','skill_picked_packs'];
 console.log(n,Object.keys(s),fields.slice(0,3).map(k=>Object.keys(s[k]||{})),s.extension_agent?.auto_enabled,s.skill_picked_packs?.picked_scope?.status,
 s.job_counts,s.skill_picked_packs?.manual_image_qa?.enabled,typeof c.inspectRasterQa);
 const js=fs.readFileSync(join(c.base,'bridge','server.mjs'),'utf8');
 if(n!=='03')for(const k of ['skill-image-jobs','skill-picked-auto']){
  const i=js.indexOf('/v1/extension/'+k);console.log(js.slice(i,i+800));
 }
 }
}