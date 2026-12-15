// Update the two existing Windows hosts from 4.1, after staging the exact files.
// No bridge calls. No changes to admission, profiles, extraction or outstanding receipts.
import fs from 'node:fs';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import {exclusive} from '../../scripts/fleet-v6-lock.mjs';
import {hash,strictRead,check,root,opt,join} from '../rc-sync-v1/core.mjs';
const dir=path.dirname(fileURLToPath(import.meta.url));
const file=name=>join(dir,name);
const archive=file('print-variant-model-10-image-C1717-v4.2.zip');
const packageSha='40733275e424c4be3cc6e9849d289c5aa91e66e0e37ddd7a50b92db0cacb1865';
const modes=['--check','--apply','--restore'];
const mode=process.argv[2];
const worker=process.env.COMPUTERNAME;
check(modes.includes(mode)&&['DESKTOP-3FR0LF0','DESKTOP-KLNUCK8'].includes(worker),'bad_scope');
const changes=[
 ['pilot-v4.mjs','pilot.next42.mjs','4f6daccd2e9d557a738ef1438b98462d925d1bab25eeef1af3bd017e71721b77','f0960daec2bda5337915588114429322ad61cb93770dcec89ef42dd85e70833f'],
 ['skill-plan.test.mjs','skill-plan.next42.test.mjs','0f4b318254e29031613ad836ce5c169d1af5dff985499949dc2f056aeaf9ee86','74cc3f4b7309778eeecdfe219cf13b64c520ba6b44287e09eac0d4a712609e18'],
 ...['dispatch.source-v4.mjs','dispatch.mjs'].map(x=>[x,'dispatch.next42.mjs','2bc93468ab01c5ea2e635e490d8c2fa76c6ff73d1f9670bb762b9ae105ea86f5','b647e9c0ad2a506ac8ae75deb21533f3045e16d9d8aa173645e42b03b7a3e659'])
];
const result=await exclusive('picked-fleet-v2',async()=>{
 const bases=[root,...(worker==='DESKTOP-KLNUCK8'?['chatgpt-03','chatgpt-04'].map(n=>join(root,'profile-workers',n)):[])];
 for(const base of bases)check(!opt(join(base,'.runtime','picked-fleet-v2','pending.json')),'pending_role');
 if(mode!=='--restore'){
  strictRead(file('cam-plan.source-v4-2.mjs'),'42e55b7d33a1a77f538ca127e6269905e0f8194c69d6a43ed1e1aa5e72b5f129');
  strictRead(file('c1717-gildan-moss.json'),'6d3020465d9526b800efc194f4afca60da84a8e4e95c89cf2e8ccf7f4cf015a3');
  strictRead(file('render42.mjs'),'9923a3174b133da1fd9e806357e1fa1f605c8532ae4d80a657df24dd857d9ff4');
  strictRead(file('main42.mjs'),'bfcfa45797f5914d48527dec09a5bd8ce1a3740716265875fa4b3d8d9f6bd6cc');
  strictRead(file('fit42.mjs'),'4d70a13a24935a0221516d4d6a1acff54247f9ac6f49239ca2852e29d2d24f72');
  strictRead(file('wear8.jpg'),'b175fd67aa0cc0f29238122298698e909fabbce43e24dfcc7532a40cc4953d22');
  strictRead(file('wear9.jpg'),'f5fb3d3d5879043664f64b23c6b312324795f8203827b7a91b5e13ff1deafe2c');
  const {rgba,byWorker}=await import('./render42.mjs');
  const n=worker==='DESKTOP-3FR0LF0'?'01':'03';
  for(const slot of [1,4])check(rgba(fs.readFileSync(file('proof42-'+n+'-'+slot+'.png')))===byWorker(n)[slot===1?'main':'fit'],'required_local_pilot');
  strictRead(archive,packageSha);
 }
 const prepared=changes.map(([name,stage,prior,next])=>{
  const dest=file(name),backup=dest+'.before42.bak',current=hash(fs.readFileSync(dest));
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
