import fs from 'node:fs';import path from 'node:path';import {createHash} from 'node:crypto';import {spawnSync} from 'node:child_process';import assert from 'node:assert/strict';
import {exclusive} from '../../scripts/fleet-v6-lock.mjs';
const j=path.join,root=process.cwd(),dir=j(root,'workers/fleet-267-c1717'),mod=j(root,'workers/picked-fleet-v2');
const sha=b=>createHash('sha256').update(b).digest('hex'),read=f=>fs.readFileSync(f,'utf8');
const current='b647e9c0ad2a506ac8ae75deb21533f3045e16d9d8aa173645e42b03b7a3e659';
const old=read(j(mod,'dispatch.next42.mjs'));assert.equal(sha(old),current);
assert.equal(old.split('0.11.266').length,3);
const next=old.replaceAll('0.11.266','0.11.267');
const list=['dispatch.source-v4.mjs','dispatch.mjs'];
const asm=JSON.parse(read(j(dir,'candidate.json'))).workers;
assert(asm.length&&asm.every(x=>x.version_to==='0.11.267'));
for(const x of asm)for(const f of x.files)assert.equal(sha(read(j(dir,x.id,f.path))),f.after);
const res=await exclusive('picked-fleet-v2',async()=>{
 for(const n of list)assert([current,sha(next)].includes(sha(read(j(mod,n)))));
 for(const n of list){
 const f=j(mod,n);if(sha(read(f))===sha(next))continue;
 const original=j(dir,n+'.previous');if(!fs.existsSync(original))fs.writeFileSync(original,old,{flag:'wx',flush:true});assert.equal(sha(read(original)),current);
 const t=j(mod,n+'.267.'+process.pid+'.mjs');fs.writeFileSync(t,next,{flag:'wx',flush:true});
 assert.equal(spawnSync(process.execPath,['--check',t],{windowsHide:true}).status,0);
 assert.equal(sha(read(f)),current);fs.renameSync(t,f);assert.equal(sha(read(f)),sha(next));
 }
 return 'ok';
});
console.log(res,sha(next).slice(0,16))