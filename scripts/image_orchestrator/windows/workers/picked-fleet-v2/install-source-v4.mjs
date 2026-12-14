// Versioned entrypoint cutover. No scheduling or queue modifications.
import fs from 'node:fs';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import {hash,join,check,strictRead,root,opt} from '../rc-sync-v1/core.mjs';
import {exclusive} from '../../scripts/fleet-v6-lock.mjs';
import {supplierPhotos} from './dispatch.source-v4.mjs';
const folder=path.dirname(fileURLToPath(import.meta.url));
const next='b8ed2983dc84a06a135a0751128862aa0e87782a6237b4639aedb782a69a81f8';
const old={'DESKTOP-3FR0LF0':'247ded8749e91c6e9b21155f01e9d8ac3e4cad95aea031c8c0426bb2cd18bdff','DESKTOP-KLNUCK8':'942c1ed9378c8656221aa89b9fb7af3d6412f727f92fb9c397d5a1bd44c714ec'}[process.env.COMPUTERNAME];
const action=process.argv[2];
check(old&&['--check','--apply','--restore'].includes(action),'bad_scope');
const out=await exclusive('picked-fleet-v2',async()=>{
 const entry=join(folder,'dispatch.mjs'),backup=join(folder,'dispatch.pre-v4-'+old.slice(0,12)+'.mjs');
 const prior=hash(fs.readFileSync(entry));
 check(prior===old||prior===next,'changed_entrypoint');
 const dirs=[root,...(process.env.COMPUTERNAME==='DESKTOP-KLNUCK8'?['chatgpt-03','chatgpt-04'].map(x=>join(root,'profile-workers',x)):[])];
 for(const base of dirs)check(!opt(join(base,'.runtime','picked-fleet-v2','pending.json')),'pending_role');
 const restore=action==='--restore';
 const want=restore?old:next;
 const content=strictRead(restore?backup:join(folder,'dispatch.source-v4.mjs'),want);
 check(supplierPhotos().length===2,'blank_or_neck_changed');
 if(action!=='--check'&&prior!==want){
  if(!restore){
   if(!fs.existsSync(backup))fs.copyFileSync(entry,backup,fs.constants.COPYFILE_EXCL);
   strictRead(backup,old);
  }
  const tmp=entry+'.'+process.pid+'.new';
  fs.writeFileSync(tmp,content,{flag:'wx',flush:true});
  strictRead(tmp,want);
  strictRead(entry,prior);
  fs.renameSync(tmp,entry);
  strictRead(entry,want);
 }
 return {action,prior,installed:hash(fs.readFileSync(entry)),pending:false};
},12000);
console.log(JSON.stringify(out));
if(out.state==='busy')process.exitCode=2;