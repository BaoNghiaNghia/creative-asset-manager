import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import {join,hash} from '../rc-sync-v1/core.mjs';
import {syncPreviews,deferredDigest} from './private-previews.mjs';

test('private viewer requires a matching source and CAM receipt, never an active or watermark job',async t=>{
 const rt=fs.mkdtempSync(join(os.tmpdir(),'cam-view-test-'));
 t.after(()=>fs.rmSync(rt,{recursive:true,force:true}));
 const id='abcdabcd-abcd-abcd-abcd-abcdefabcdef',listing='1234567890';
 const source=hash('source'),parent='cam-or-'+id.replaceAll('-',''),child='or-'+hash(parent+'|placement-front-v1').slice(0,40);
 const png=Buffer.from('89504e470d0a1a0a','hex'),sha=hash(png);
 for(const name of ['sources','results','acknowledged'])fs.mkdirSync(join(rt,name));
 fs.writeFileSync(join(rt,'sources',id+'.jpg'),'source');
 const f=join(rt,'results',child+'-'+sha.slice(0,16)+'.png');
 fs.writeFileSync(f,png);
 const p={id:parent,status:'needs_attention',route:'chatgpt',task_type:'extract_print',references:[{sha256:source}],
   scan_mode:'placements_v1',placement_children:[{browser_job_id:child,position:'front',region:'front',variant:1}]};
 const j={id:child,status:'completed',task_type:p.task_type,workflow:'chatgpt-assisted',output_path:f,output_sha256:sha,references:p.references};
 const cfg={enabled:true,cam_origin:'https://creative-assets.ddns.net',tenant_id:'creative-assets-prod',agent_id:'test'};
 const c={rt,archive:rt,ex:rt,dir:rt,cfg,parents:new Map([[id,p]]),jobs:new Map([[child,j]]),
    inspectRasterQa:()=>({alpha_pixel_verified:true,transparent_fraction:0.5,partial_fraction:0.25})};
 const row={id,listing,source,source_hold:false};
 fs.writeFileSync(join(rt,'acknowledged',id+'.json'),JSON.stringify({state:'acknowledged',
  task:{id,listing_key:listing,tenant_id:cfg.tenant_id},orchestrator:{id:parent,source_sha256:source},
  result:{source_sha256:source,status:'needs_ai',engine:'ai_review'}}));
 const before=JSON.stringify([p,j]);
 const post=t.mock.method(globalThis,'fetch',async(url,options)=>{
    assert.equal(url.pathname,'/api/v1/etsy-spy/image-agents/test/internal-review');
    const b=JSON.parse(options.body);
    assert.equal(b.kind,'held_design');assert.equal(b.review_only,true);assert.equal(b.print_ready,false);
    return {ok:true,json:async()=>({status:'internal_review',listing_id:listing,ok:true,output_sha256:sha,review_id:id,print_ready:false})};
 });
 assert.deepEqual(await syncPreviews(c,[{...row,source_hold:true}],{live:true}),{});
 assert.deepEqual(await syncPreviews(c,[{...row,listing:'9999999'}]),{unbound_ack:1});
 p.status='running';assert.deepEqual(await syncPreviews(c,[row],{live:true}),{});p.status='needs_attention';
 fs.writeFileSync(f,'changed');
 assert.deepEqual(await syncPreviews(c,[row]),{digest_changed:1});fs.writeFileSync(f,png);
 assert.deepEqual(await syncPreviews(c,[row]),{held_design:1});
 assert.equal(post.mock.callCount(),0);
 assert.deepEqual(await syncPreviews(c,[row],{live:true}),{saved:1});
 assert.deepEqual(await syncPreviews(c,[row],{live:true}),{recorded:1});
 assert.equal(post.mock.callCount(),1);
 assert.equal(JSON.stringify([p,j]),before);
});

test('deferred native PNG must match the original dispatch, child, lease, prompt and source',()=>{
 const lease=hash('lease'),source=hash('original'),sha=hash('png');
 const stamp=new Date().toISOString();
 const j={id:'child',prompt:'prompt',status:'deferred_review',attempts:1,references:[{sha256:source}],
  native_upscale:{schema:'cam-native-chat-upscale-v1',state:'source_ready',native_preserved:true,
   print_ready:false,source_sha256:sha,lease_sha256:lease},
  defer_resolution:{prior_lease_sha256:lease,reason:'local_upscale_queued',attempt_started_at:stamp,deferred_at:stamp},
  history_send_receipts:[{job_id:'child',schema:'cam-send-provenance-v1',attempt:1,lease_sha256:lease,
   prompt_sha256:hash('prompt'),source_sha256s:[source],dispatched_at:stamp,acknowledged_at:stamp}]};
 assert.equal(deferredDigest(j),sha);
 for(const change of [{attempts:2},{prompt:'stale'},{id:'other'},{send_review_hold:true},
   {lease_token:'busy'},{references:[{sha256:sha}]},{history_send_receipts:[]},
   {defer_resolution:{...j.defer_resolution,prior_lease_sha256:hash('another')}}]){
  assert.equal(deferredDigest({...j,...change}),null);
 }
});
