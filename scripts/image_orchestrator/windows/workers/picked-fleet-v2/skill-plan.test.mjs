import assert from 'node:assert/strict';
import {mkdtempSync,rmSync,writeFileSync,readFileSync} from 'node:fs';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
import {createHash} from 'node:crypto';
import {normalizeAssistantImageQa} from '../../bridge/assistant-image-qa.mjs';
import {TEN_CONTRACT,TEN_ORDER} from '../../bridge/skill-ten-policy.mjs';
import {buildSkillImageJob} from '../../bridge/skill-image.mjs';
import {listingImageRoleMetadata} from '../../bridge/listing-image-color-metadata.mjs';
import {revision,digest,labelRevision,referenceList,checks,reviewReasons,edition,packageSha,sourceNote} from './cam-plan.source-v4-2.mjs';
const {plan,request,verifyReferences,referencePassed,visualCheck,prepare,supplierPhotos,checkPackage}=await import('./dispatch.next42.mjs');
const dir=mkdtempSync(join(tmpdir(),'cam-plan-'));
const t={source_reference:{region:'front_center',box:[.1,.18,.8,.67]},visual_policy:labelRevision,listing:'7777777700',title:'Love Valentine C1717 gift',design:digest('art'),source:digest('source'),pack:'sp-'+digest('pack').slice(0,40),placement:'front',slot:1};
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
 assert.equal(plan({...t,source_reference:{region:'left_chest',box:null},placement:'left_chest'},g).ten_plan.main,'folded_flatlay');
 assert.equal(plan({...t,source_reference:{region:'back',box:null},placement:'back'},g).ten_plan.main,'open_flatlay');
 const jobs=new Set();
 for(const slot of TEN_ORDER){
  const grant={...t,slot,references:{1:digest(1),4:digest(4),5:digest(5),6:digest(6),7:digest(7)}};
  const refs=referenceList(grant).map(r=>r.role==='skill_reference_2'?{...r,file_name:'garment-source.jpg',mime_type:'image/jpeg'}:r);
  assert.equal(refs.length,slot===3||slot===1?4:3);
  if(slot!==3)assert.equal(refs[slot===1?1:2].sha256,t.source);
  assert.throws(()=>verifyReferences(grant,refs.map((r,i)=>i===1?{...r,sha256:digest('wrong')}:r)),/wrong_skill_reference/);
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
   if(slot===1)assert.match(s,/DESIGN LOCK/);
   else assert.match(s,/Inspect attachment 2 .*before any image call/);
   if(slot>=4){
    assert.match(s,slot===5||slot===8?/both shoes/:/head to mid thigh/);
    assert(s.includes('outfit-catalog.json'));
    assert(s.includes(v.wearers[slot].castKey));
   }
  }
  assert.match(s,/C1717_SOURCE_V4/);
  assert(s.split('\n').includes(edition));
  assert(!s.includes(reviewReasons[4]));
  if([1,4,5,6,7].includes(slot))assert(s.includes('fifth string'));
  if(slot===1)assert(s.includes('first and last ink'));
  if(slot!==3){
   assert.match(s,/Print position: front_center\./);assert.match(s,/ORIGINAL garment/);assert.match(s,/center front/);
   assert.match(s,/\[0.1,0.18,0.8,0.67\]/);
  }
  assert.doesNotMatch(s,/No written QA|unbranded neckline/);
  if([1,4,5,6,7].includes(slot))assert.match(s,/CAM_IMAGE_QA_V1/);
  if(slot===1)assert.match(s,/sewn twill label/);
  assert.match(s,/references\/workflow\.md/);
  assert.match(s,/references\/render-handoff\.md/);
  assert.doesNotMatch(s,/cam-single\.md|assets\/c1717\/|C1717_TAG_REF_V2|clearly visible sewn|line 1 COMFORT|approved tag references/i);
  if(slot===1)assert.match(s,/references\/main-shot-handoff\.md/);
  if(slot!==3)assert.match(s,/DESIGN LOCK/);
  if(slot===3)assert.match(s,/Do not invent or overlay any neck tag/);
  const back=request(plan({...grant,placement:'back',source_reference:{region:'back',box:null}},g),slot,refs).data.instruction;
  if(slot!==3)assert.match(back,/inner label concealed/);
  assert.doesNotMatch(back,/clearly visible sewn|line 1 COMFORT/);
  if(slot===1)for(const placement of ['left_chest','right_chest']){
   const chest=request(plan({...grant,placement,source_reference:{region:placement,box:null}},g),slot,refs).data.instruction;
   assert.match(chest,/DESIGN LOCK/);
   assert.match(chest,/folded_flatlay/);
  }
  jobs.add(child);
 }
 assert.equal(jobs.size,10);
 assert.throws(()=>plan({...t,source_reference:{region:'back',box:null}},g),/source_region/);
 assert.throws(()=>plan({...t,source_reference:{region:'front',box:[0,0,2,2]}},g),/source_view/);
 assert.equal(referenceList({...t,placement:'back'}).length,2);
 await assert.rejects(prepare({}, {...t,slot:4,references:{1:digest(1)}}),/main_not_approved/);
 await assert.rejects(prepare({}, {...t,slot:4,references:{1:digest(1)},main_pass:digest(2)}),/main_not_approved/);
 const proof={protocol:'CAM_IMAGE_QA_V1',job_id:'sg-'+digest('a').slice(0,40),role:1,status:'pass',lighting:'pass',reasons:reviewReasons};
 const j={id:proof.job_id,skill_name:'print-variant-model-10-image',
  prompt:[TEN_CONTRACT,'CURRENT ROLE: IMAGE 1 / 10 Main',labelRevision,edition].join('\n'),
  output_quality_status:'assistant_qa_passed'};
 j.output_assistant_qa=normalizeAssistantImageQa(j,proof);
 assert(!visualCheck({...j,skill_name:'legacy'},t));
 assert(!visualCheck({...j,prompt:labelRevision},t));
 assert(!visualCheck({...j,output_assistant_qa:normalizeAssistantImageQa(j,null)},t));
 assert(visualCheck(j,t));
 assert.equal(checkPackage(),packageSha);
 assert.throws(()=>checkPackage(Buffer.from('v13')),/skill_package_changed/);
 assert(!visualCheck(j,{...t,visual_policy:''}));
 assert(!visualCheck({...j,prompt:j.prompt.replace(edition,'')},t));
 assert(!visualCheck({...j,prompt:j.prompt+'\n'+edition},t));
 assert(!visualCheck({...j,output_assistant_qa:{...proof,reasons:checks}},t));
 assert(!visualCheck({...j,output_assistant_qa:{...proof,reasons:[...checks,'legacy']}},t));
 for(const patch of [{role:4},{status:'hold'},{status:'unverified'},{lighting:'unverified'},{job_id:'sg-0'},{reasons:[]},{reasons:checks.slice(0,3)}])
  assert(!visualCheck({...j,output_assistant_qa:{...proof,...patch}},t));
 assert(!visualCheck({...j,prompt:'C1717_SKILL_REF_V3'},t));
 assert(!visualCheck({...j,output_assistant_qa:null},t));
 assert.equal(supplierPhotos().length,2);
 const files=referenceList({...t,slot:1}).slice(-2);
 assert.deepEqual(files.map(e=>e.file_name),['c1717-moss-blank.png','c1717-moss-neck.png']);
 assert(files.every(e=>e.mime_type==='image/png'));
 for(const sample of [{"source":"d66ca210c8aec821da6ffd6a413f56b4d437511d8526e23853afd85870e82a2e","design":"84f8da8be7bb1ab80ba0465836e18984c94fff887336555144ce6c4cad1365f1","region":"front_center","box":[0.358,0.261,0.677,0.596]},{"source":"88e5d2db69b8060b3fa90ce9b29ac55a70e875d4c8057682221a511161c86469","design":"1683f63f2e9736a506a177a68fc3989f777be28d6e30026a6454bde45f7b30cc","region":"front_center","box":[0.288,0.308,0.668,0.812]}]){
  const testCase={source_sha256:sample.source,design_sha256:sample.design,view:{region:sample.region,box:sample.box}};
  assert(sourceNote(testCase));
  assert.equal(sourceNote({...testCase,source_sha256:t.source}),undefined);
  assert.equal(sourceNote({...testCase,design_sha256:t.design}),undefined);
  assert.equal(sourceNote({...testCase,view:{region:sample.region,box:null}}),undefined);
 }
 const candidate=await import('./dispatch.next42.mjs');
 assert(!visualCheck({...j,prompt:j.prompt+'\nC1717_SINGLE_4_1'},t));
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
