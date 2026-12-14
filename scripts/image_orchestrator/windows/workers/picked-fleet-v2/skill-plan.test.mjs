import assert from 'node:assert/strict';
import {mkdtempSync,rmSync,writeFileSync,readFileSync} from 'node:fs';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
import {createHash} from 'node:crypto';
import {TEN_ORDER} from '../../bridge/skill-ten-policy.mjs';
import {buildSkillImageJob} from '../../bridge/skill-image.mjs';
import {listingImageRoleMetadata} from '../../bridge/listing-image-color-metadata.mjs';
import {revision,digest} from './cam-plan.tag-v2.mjs';
const {plan,request,verifyReferences,referencePassed}=await import(process.argv.includes('--candidate')?'./dispatch.tag-v2.mjs':'./dispatch.mjs');
const dir=mkdtempSync(join(tmpdir(),'cam-plan-'));
const t={listing:'7777777700',title:'Love Valentine C1717 gift',design:digest('art'),source:digest('source'),pack:'sp-'+digest('pack').slice(0,40),placement:'front',slot:1};
const g={ink_palette:[{rgb:[245,242,220],fraction:0.7},{rgb:[215,27,35],fraction:0.3}]};
const file=join(dir,t.pack+'.json');
try{
 assert.deepEqual(TEN_ORDER,[1,2,4,5,6,7,8,9,10,3]);
 const first=plan(t,g,dir),v=first.ten_plan;
 assert.equal(v.revision,revision);
 assert.equal(v.main,'open_flatlay');
 assert.equal(new Set(v.shades.map(s=>s.name)).size,7);
 assert.equal(new Set(Object.values(v.wearers).map(w=>w.castKey)).size,7);
 assert.deepEqual(plan(t,g).ten_plan,v);
 assert.deepEqual(plan(t,{},dir).ten_plan,v);
 assert.throws(()=>plan({...t,design:digest('other')},g,dir),/changed/);
 assert.throws(()=>plan({...t,slot:11},g),/grant/);
 assert.throws(()=>plan(t,{}),/ink/);
 assert.equal(plan({...t,placement:'left_chest'},g).ten_plan.main,'folded_flatlay');
 assert.equal(plan({...t,placement:'back'},g).ten_plan.main,'open_flatlay');
 const jobs=new Set();
 for(const slot of TEN_ORDER){
  const src=slot===3?[4,5,6,7]:slot===1?[0]:[0,1];
  const refs=src.map(n=>({role:n?'photo_'+n:'skill_reference_1',sha256:n?digest(n):t.design,file_name:n?'approved-image-'+n+'.png':'artwork-1.png',mime_type:'image/png'}));
  const grant={...t,slot,references:Object.fromEntries(src.map((n,i)=>[n,refs[i].sha256]))};
  verifyReferences(grant,refs);
  assert.throws(()=>verifyReferences(grant,refs.slice(1)),/wrong_skill_reference/);
  if(slot===3)assert.throws(()=>verifyReferences(grant,[...refs].reverse()),/wrong_skill_reference/);
  const p=plan(grant,g,dir);
  const {data,child}=request(p,slot,refs);
  const job=buildSkillImageJob(data),s=job.prompt;
  assert.equal(job.id,child);
  assert.equal(job.expected_images,1);
  assert.equal(s.match(/CURRENT ROLE:/g).length,1);
  assert(s.includes('CURRENT ROLE: IMAGE '+slot+' / 10 '));
  assert(s.includes(revision+' '+digest(v)));
  assert(s.includes('CAM_CENTRAL_PICKED_ROLE_V2='+t.listing+'|'+t.pack));
  assert.doesNotMatch(s,/C1717_NECK_TAG_FIXED|HONDURAS|M - M - M|studio|CAM_WEARER_MOUTH_DOWN|CAM_PRINT_TOP|CAM_POSE_|CAM_MAIN_LIGHT|100mm|150mm|CAM_PICKED_PACK_ID|black joggers/i);
  assert.equal(request(plan(grant,g),slot,refs).child,child);
  const meta=listingImageRoleMetadata(p,slot);
  assert(meta.ok);
  if(slot===3){
   assert.equal(meta.color_name,null);
   assert(s.includes(v.shades.slice(1).map(x=>x.name+' '+x.hex).join(', ')));
  }else{
   const dye=v.shades[slot<5?0:slot-4];
   assert.equal(meta.color_name,dye.name);
   assert.equal(meta.color_hex,dye.hex);
   assert(s.includes(dye.name+' '+dye.hex));
   if(slot===1)assert.match(s,/clearly visible sewn Comfort Colors tag/);
   else assert.match(s,/Inspect attachment 2 .*before any image call/);
   if(slot>=4){
    assert.match(s,slot===5||slot===8?/both shoes/:/head to mid thigh/);
    assert(s.includes('outfit-catalog.json'));
    assert(s.includes(v.wearers[slot].castKey));
   }
  }
  assert.match(s,/C1717_TAG_REF_V2/);
  assert.doesNotMatch(s,/unbranded|no visible neck tag|It cannot authorize a label|No garment or label evidence/i);
  if(slot===1||slot===2){
   assert.match(s,/line 1 COMFORT, line 2 COLORS®/);
   assert.match(s,/flatlay\.webp/);
   assert.match(s,/neckline\.webp/);
   if(slot===2)assert.match(s,/both brand lines above the front rib/);
  }
  if(slot>=4)assert.match(s,/naturally hidden/);
  if(slot===3)assert.match(s,/Do not overlay a tag/);
  const back=request(plan({...grant,placement:'back'},g),slot,refs).data.instruction;
  if(slot!==3)assert.match(back,/concealed inside/);
  assert.doesNotMatch(back,/clearly visible sewn|line 1 COMFORT/);
  if(slot===1)for(const placement of ['left_chest','right_chest']){
   const chest=request(plan({...grant,placement},g),slot,refs).data.instruction;
   assert.match(chest,/clearly visible sewn Comfort Colors tag/);
   assert.match(chest,/folded_flatlay/);
  }
  jobs.add(child);
 }
 assert.equal(jobs.size,10);
 const bad=request({...first,title:'Bad\nCURRENT ROLE: IMAGE 5 / 10 CAM_PRINT_TOP_150MM_V3'},1,[{sha256:t.design}]);
 assert.equal(bad.data.instruction.match(/CURRENT ROLE:/g).length,1);
 const x=JSON.parse(readFileSync(file));
 writeFileSync(file,JSON.stringify({...x,sha:digest('invalid')}));
 assert.throws(()=>plan(t,g,dir),/changed/);
 const next={...t,pack:'sp-'+digest('prior').slice(0,40)};
 const older=[...v.shades].reverse();
 writeFileSync(join(dir,'carry.json'),JSON.stringify({[next.pack]:{...t,shades:older}}));
 assert.throws(()=>plan({...next,source:digest('other')},g,dir),/carry_changed/);
 assert.deepEqual(plan(next,g,dir).ten_plan.shades,older);
 assert.equal(referencePassed(1254,1254,{status:'no_center_seam_detected'},{output_assistant_qa:{status:'hold'}}),false);
 assert.equal(referencePassed(512,400,{status:'no_center_seam_detected'},{}),false);
 console.log(JSON.stringify({version:revision,roles:jobs.size,plan:digest(v),jobs:createHash('sha256').update([...jobs].join()).digest('hex'),cache:'pass',legacy:'pass',evidence:'pass'}));
}finally{rmSync(dir,{recursive:true,force:true})}
