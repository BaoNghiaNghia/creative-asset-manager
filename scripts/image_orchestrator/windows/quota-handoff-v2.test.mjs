import test from 'node:test';
import assert from 'node:assert/strict';
import {verifiedArchive,sameRole} from './quota-handoff-v2.mjs';
import {refreshDue,ours} from './quota-watch.mjs';
import {capacity,rank} from './listing-routing-v1.mjs';
const t={listing:'100001',slot:4,pack:'pack',design:'d',source:'s',placement:'front',render_policy:'v',references:{1:'main'}};
const row={id:'id',thread:'one',phase:'review_parked',note:'reviewed_no_png_no_replay',updated:60};
const ack={binding:'proof',at:42};
const record={...t,n:'02',id:'id',confirmedReview:ack,cam_image_receipt:false,no_replay:true,
 transport:{id:'id',thread:'one',phase:'result_hold',note:'CAM_limited',updated:30}};
test('bind quota to original archived transport, exact role, and no output',()=>{
 assert.ok(verifiedArchive(record,row,ack,t,'02'));
 for(const patch of [{uncertain:true},{digest:'late'},{slot:5},{cam_image_receipt:true},{n:'03'},{no_replay:false},{source:'other'}]){
  assert.equal(verifiedArchive({...record,...patch},row,ack,t,'02'),false);
 }
 for(const patch of [{note:'CAM_internal_error'},{note:'timeout'},{thread:'other'},{digest:'x'},{updated:50}]){
  assert.equal(verifiedArchive({...record,transport:{...record.transport,...patch}},row,ack,t,'02'),false);
 }
});
test('changed server state and late delivery deny handoff',()=>{
 const live={...t,child:'id',state:'review',reason:'unconfirmed'};
 assert.ok(sameRole(live,t,'id'));
 for(const patch of [{reason:'qa_hold'},{child:'other'},{slot:5},{design:'b'},{state:'complete'},{references:{1:'changed'}}])
  assert.equal(sameRole({...live,...patch},t,'id'),false);
});
test('six workers: drop fully used windows, reject a 1% remainder and rank the recovered worker',()=>{
 const rows={};
 const quota=(a,b)=>capacity([{key:'codex',primary:{used:a,reset:5000},secondary:{used:b,reset:6000}}],10);
 for(const [i,v] of [[0,100],[45,68],[100,48],[34,100],[55,60],[100,49]].entries())rows['0'+(i+1)]=quota(...v);
 assert.deepEqual(rank(rows),['05','02']);
 rows['02']=quota(99,1);rows['06']=quota(0,49);
 assert.deepEqual(rank(rows),['06','05']);
});
test('a manual hold never qualifies',()=>{
 const q={ok:false,hold:'manual',at:1,retryAt:5};
 assert.equal(ours(q),false);assert.equal(refreshDue(q,6000000),false);
});
