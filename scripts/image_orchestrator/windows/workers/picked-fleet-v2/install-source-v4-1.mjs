// Update the two existing Windows hosts from V4, after staging the exact files.
// No bridge calls. No changes to admission, profiles, extraction or outstanding receipts.
import fs from 'node:fs';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import {exclusive} from '../../scripts/fleet-v6-lock.mjs';
import {hash,strictRead,check,root,opt,join} from '../rc-sync-v1/core.mjs';
const dir=path.dirname(fileURLToPath(import.meta.url));
const file=name=>join(dir,name);
const archive=file('print-variant-model-10-image-C1717-v4.1.zip');
const packageSha='6ec86ea13f069746d7fe8edc603a0f08b02c06edd932642f3f3adffa4bc06b8b';
const modes=['--check','--apply','--restore'];
const mode=process.argv[2];
const worker=process.env.COMPUTERNAME;
check(modes.includes(mode)&&['DESKTOP-3FR0LF0','DESKTOP-KLNUCK8'].includes(worker),'bad_scope');
const changes=[
 ['pilot-v4.mjs','pilot.next41.mjs','491a61074e5d69754cc22aff9985d1e2cb5b1a2e799c1ce2b156de032324cb67','4f6daccd2e9d557a738ef1438b98462d925d1bab25eeef1af3bd017e71721b77'],
 ['skill-plan.test.mjs','skill-plan.next41.test.mjs','0d5fde93171bc5449a031a4ea47b1ca3302ac4b2b7a08ecc7db88aa29e01fff0','0f4b318254e29031613ad836ce5c169d1af5dff985499949dc2f056aeaf9ee86'],
 ...['dispatch.source-v4.mjs','dispatch.mjs'].map(x=>[x,'dispatch.next41.mjs','b8ed2983dc84a06a135a0751128862aa0e87782a6237b4639aedb782a69a81f8','2bc93468ab01c5ea2e635e490d8c2fa76c6ff73d1f9670bb762b9ae105ea86f5'])
];
const result=await exclusive('picked-fleet-v2',async()=>{
 const bases=[root,...(worker==='DESKTOP-KLNUCK8'?['chatgpt-03','chatgpt-04'].map(n=>join(root,'profile-workers',n)):[])];
 for(const base of bases)check(!opt(join(base,'.runtime','picked-fleet-v2','pending.json')),'pending_role');
 if(mode!=='--restore'){
  strictRead(file('cam-plan.source-v4-1.mjs'),'fcaf90d43d925fad8913d695f8c83cee2ecdd71cad70a00e050312a619b767b1');
  strictRead(file('c1717-supplier-v4.json'),'1f37a4460b994cc0985ac3b38a7dbb6fa577f4b4824413884e7921107fec49b0');
  strictRead(archive,packageSha);
 }
 const prepared=changes.map(([name,stage,prior,next])=>{
  const dest=file(name),backup=dest+'.before41.bak',current=hash(fs.readFileSync(dest));
  check(current===prior||current===next,'unexpected_version');
  const restore=mode==='--restore',want=restore?prior:next;
  const bytes=restore&&current===prior?strictRead(dest,prior):strictRead(restore?backup:file(stage),want);
  if(!restore&&fs.existsSync(backup))strictRead(backup,prior);
  return {name,dest,backup,prior,current,bytes,want};
 });
 for(const item of prepared){
  const {dest,backup,prior,current,bytes,want}=item;
  if(mode==='--check'||current===want)continue;
  if(current===prior){
   if(!fs.existsSync(backup))fs.copyFileSync(dest,backup,fs.constants.COPYFILE_EXCL);
   strictRead(backup,prior);
  }
  const tmp=dest+'.'+process.pid+'.next';
  fs.writeFileSync(tmp,bytes,{flag:'wx',flush:true});
  strictRead(tmp,want);
  strictRead(dest,current);
  fs.renameSync(tmp,dest);
  strictRead(dest,want);
 }
 return {worker,mode,pending:false,files:prepared.map(x=>[x.name,hash(fs.readFileSync(x.dest))])};
},12000);
console.log(JSON.stringify(result));
if(result.state==='busy')process.exitCode=2;
