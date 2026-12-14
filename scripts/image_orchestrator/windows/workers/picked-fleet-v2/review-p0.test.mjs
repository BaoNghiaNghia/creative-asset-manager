import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
const {settlingDraft,closedJournalName,parkReview,ready,plan,request}=await import(process.argv.includes('--candidate')?'./dispatch.source-v4.mjs':'./dispatch.mjs');
const root=path.dirname(fileURLToPath(import.meta.url));
const rt=path.join(root,'test-review-'+(await import('node:crypto')).randomUUID());
const dir=path.join(rt,'picked-fleet-v2');
fs.mkdirSync(dir,{recursive:true});
const pending=path.join(dir,'pending.json');
const save=(f,x)=>fs.writeFileSync(f,JSON.stringify(x));
const read=f=>JSON.parse(fs.readFileSync(f,'utf8'));
const t={source_reference:{region:'front_center',box:null},listing:'1234567890',slot:4,design:'a'.repeat(64),source:'b'.repeat(64),pack:'sp-'+'1'.repeat(40),title:'Sample listing',placement:'front'};
const p=plan(t,{width:1024,height:1024,ink_rgb:[24,40,30]});
const ids=new Set();
for(let i=1;i<=10;i++){
 const refs=(i===3?[4,5,6,7]:i===1?[0]:[0,1]).map(n=>({role:n?'photo_'+n:'skill_reference_1',sha256:String(n+1).repeat(64)}));
 const {data,child}=request(p,i,refs);
 assert.equal(data.expected_images,1);
 assert(data.instruction.includes('CURRENT ROLE: IMAGE '+i+' / 10 '));
 assert.equal(child,request(p,i,refs).child);ids.add(child);
}
assert.equal(ids.size,10);
const v={t,child:'sg-'+'c'.repeat(40),shas:[t.design]};
const reservation={...v,t:{...t,state:'reserved',child:null,ticket:'a'.repeat(48)}};
assert.match(closedJournalName(reservation,true),/\.expired-reservation\.json$/);
assert.match(closedJournalName(reservation,false),/\.hold\.json$/);
assert.match(closedJournalName({...reservation,t:{...reservation.t,state:'started'}},true),/\.hold\.json$/);
assert.match(closedJournalName({...reservation,t:{...reservation.t,child:v.child}},true),/\.hold\.json$/);
assert.match(closedJournalName(v,true),/\.hold\.json$/);
const j={id:v.child,task_type:'generate_skill_image',expected_images:1,status:'deferred_review',
 prompt:'CAM_CENTRAL_PICKED_ROLE_V2='+t.listing+'|'+t.pack+'\nCURRENT ROLE: IMAGE 4 / 10 ',references:[{sha256:t.design}]};
const draft={...j,updated_at:new Date(0).toISOString(),defer_resolution:{reason:'auto_rotate_10m_v1',previous_status:'prompt_prepared'},timeout_retry_pending:{state:'reconciliation_required'}};
assert(settlingDraft(draft,17000));
assert(settlingDraft(draft,179999));
assert(!settlingDraft(draft,180000));
assert(!settlingDraft({...draft,status:'queued'},17000));
assert(!settlingDraft({...draft,defer_resolution:{...draft.defer_resolution,previous_status:'awaiting_manual_result'}},17000));
assert(!settlingDraft({...draft,timeout_retry_pending:null},17000));
const hold=path.join(dir,v.child+'.hold.json'),ack=path.join(dir,v.child+'.review.json');
const started={...t,child:j.id,state:'started'};
const trace=[];
async function api(c,body){
 trace.push(body.op);
 assert(['status','defer'].includes(body.op));
 if(body.op==='defer')assert.equal(body.reason,'unconfirmed');
 return {task:{...started,state:body.op==='status'?'started':'review'}};
}
try{
 save(pending,v);
 for(const change of [{status:'awaiting_manual_result'},{id:'other'},{expected_images:2},{references:[]},{prompt:'wrong role'}])
  await assert.rejects(parkReview({rt},v,{...j,...change},api));
 assert.equal(trace.length,0);
 await assert.rejects(parkReview({rt},v,j,async()=>({task:{...started,child:'wrong'}})));
 assert.deepEqual(read(pending),v);
 assert.deepEqual(read(hold),v);
 await assert.rejects(parkReview({rt},v,j,async(c,b)=>{if(b.op==='defer')throw Error('timeout');return api(c,b)}));
 await assert.rejects(parkReview({rt},v,j,async()=>({task:started})));
 assert.deepEqual(read(pending),v);
 assert(!fs.existsSync(ack));
 trace.length=0;
 assert.equal((await parkReview({rt},v,j,api)).state,'review_parked');
 assert.deepEqual(trace,['status','defer']);
 assert.equal(read(pending),null);assert(read(ack).no_replay);
 save(pending,v);
 await parkReview({rt},v,j,api);assert.equal(trace.length,2);
 save(pending,v);save(hold,{other:true});
 await assert.rejects(parkReview({rt},v,j,api));
 assert.deepEqual(read(pending),v);
 assert(!ready({}));
 console.log('PASS draft reconciliation, grant expiry fences, 10 deterministic single roles, identity, timeout, mismatched ACK, resume, hold conflict, no enqueue');
}finally{fs.rmSync(rt,{recursive:true,force:true})}
if(process.argv.includes('--inspect')){
 const {context}=await import('../rc-sync-v1/core.mjs');
 for(const n of process.env.COMPUTERNAME==='DESKTOP-KLNUCK8'?['02','03']:['01']){
  const c=await context(n);
  const v=read(path.join(c.rt,'picked-fleet-v2','pending.json'));
  if(!v)continue;
  const fake=fs.mkdtempSync(path.join(root,'test-binding-'));
  try{
   const d=path.join(fake,'picked-fleet-v2');fs.mkdirSync(d);
   save(path.join(d,'pending.json'),v);
   const r=await parkReview({rt:fake},v,c.jobs.get(v.child),async(_,b)=>({task:{...v.t,child:v.child,state:b.op==='status'?'started':'review'}}));
   console.log('Dry run only',n,r.state,r.listing,r.slot);
  }finally{fs.rmSync(fake,{recursive:true,force:true})}
 }
}