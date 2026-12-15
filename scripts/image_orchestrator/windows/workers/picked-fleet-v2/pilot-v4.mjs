// Read-only rehearsal of the real worker path, including the saved input PNG and source.
import fs from 'node:fs';
import assert from 'node:assert/strict';
import {context,join,hash,strictRead} from '../rc-sync-v1/core.mjs';
import {byWorker,rgba,compose} from './render42.mjs';
import {prepare,checkPackage,visualCheck} from './dispatch.next42.mjs';
import {edition,labelRevision} from './cam-plan.source-v4-2.mjs';
import {inspectSkillCollage} from '../../bridge/skill-collage-qa.mjs';
import {PNG} from './codec42/pngjs/lib/png.js';
const n=process.argv[2],slot=Number(process.argv[3]),v=byWorker(n);
assert(v&&[1,4].includes(slot),'one_role_required');
globalThis.fetch=()=>{throw Error('offline_rehearsal')};
const c=await context(n);
const prior=[...c.jobs.values()].find(j=>j.status==='completed'&&j.prompt?.includes('CAM_CENTRAL_PICKED_ROLE_V2='+v.listing+'|'+v.pack+'\n')&&j.prompt.includes('CURRENT ROLE: IMAGE 1 / 10 ')&&j.references?.[0]?.sha256===v.design);
assert(prior&&/^sg-[a-f0-9]{40}$/.test(prior.id),'missing_retained_input');
const ink=strictRead(join(c.rt,'refs',prior.id,'00-artwork-1.png'),v.design);
const t={listing:v.listing,pack:v.pack,source:v.source,design:v.design,title:'C1717 visual regression',placement:'front',slot,visual_policy:labelRevision,source_reference:{region:'front_center',box:v.box},references:{}};
const archive=new URL('./proof42-'+n+'-1.png',import.meta.url);
let main;
if(slot===4){
 main=fs.readFileSync(archive);
 assert.equal(rgba(main),v.main);
 t.references[1]=t.main_pass=hash(main);
}
assert(!visualCheck(prior,t));
const input=async(k,sha)=>{assert([0,1].includes(k));const b=k?main:ink;assert.equal(hash(b),sha);return b};
const {p,output,data}=await prepare({...c,preview:true},t,input);
assert.equal(data.expected_images,1);assert(data.instruction.split('\n').includes(edition));
const refs=data.references.map(x=>Buffer.from(x.base64,'base64'));
assert.equal(refs.length,slot===1?4:3);assert.equal(p.base_color,'Moss');
assert.throws(()=>compose(t,p,refs.slice().reverse()),/wrong_references/);
assert.throws(()=>compose({...t,design:'f'.repeat(64)},p,refs),/recheck_composite_inputs/);
assert.equal(inspectSkillCollage(output.data,{role:slot}).status,'no_center_seam_detected');
let neck=0;
if(slot===1){
 const shirt=PNG.sync.read(refs[2]),main=PNG.sync.read(output.data);
 for(let y=335;y<585;y++)for(let x=830;x<1180;x++){
  const i=(2000*y+x)*4;if(shirt.data[i+3]!==255)continue;
  assert.equal(shirt.data.readUInt32BE(i),main.data.readUInt32BE(i-2000*250*4));neck++;
 }
 assert.equal(neck,86523);
 await assert.rejects(prepare({...c,preview:true},{...t,slot:4,references:{1:prior.output_sha256}},input),/main_not_approved/);
}
const file=new URL('./proof42-'+n+'-'+slot+'.png',import.meta.url);
if(!fs.existsSync(file))fs.writeFileSync(file,output.data,{flag:'wx'});
assert.equal(rgba(fs.readFileSync(file)),output.evidence.pixels);
console.log(JSON.stringify({profile:n,id:v.listing,slot,edition,package:checkPackage(),refs:refs.length,neck,mainSource:slot===4?'reviewed_pixels':'original',pixels:output.evidence.pixels,output:hash(output.data),review:output.evidence.visual,staleBlocked:true,sends:0,claims:0}));
