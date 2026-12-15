// Guarded extension-only release. Never post to the Bridge, navigate the work tab,
// edit jobs, alter drafts, reset attempts, or restart a running process.
import fs from 'node:fs';
import path from 'node:path';
import assert from 'node:assert/strict';
import {createHash} from 'node:crypto';
import {Script} from 'node:vm';
import {setTimeout as sleep} from 'node:timers/promises';
import {spawnSync} from 'node:child_process';
import {observe} from '../../scripts/attachment-264-check.mjs';
import {ui} from '../rc-sync-v1/owner-a959cbd628/active.mjs';
const [n,mode]=process.argv.slice(2),root=process.cwd(),j=path.join,sha=b=>createHash('sha256').update(b).digest('hex');
const read=f=>fs.readFileSync(f),json=f=>JSON.parse(read(f).toString().replace(/^\uFEFF/,''));
const dir=j(root,'workers/fleet-266-c1717'),plan=json(j(dir,'candidate.json')).workers.find(x=>x.id===n);
const base=['01','02'].includes(n)?root:j(root,'profile-workers','chatgpt-'+n);
const w=n==='01'?Number(process.argv[4]):{'02':132230,'03':589930,'04':722150}[n];
assert(plan&&w&&['probe','apply','verify'].includes(mode));
assert.equal(fs.realpathSync(base).toLowerCase(),base.toLowerCase());
const before=n==='01'?'0.11.263':'0.11.265',after='0.11.266',pass=['extension/background.js','extension/chatgpt-assist.js','extension/manifest.json'];
assert.deepEqual(plan.files.map(v=>v.path),pass);
const backup=j(dir,'original-'+n);
const atomic=(file,b)=>{const t=file+'.cam266-'+process.pid;fs.writeFileSync(t,b,{flag:'wx',flush:true});fs.renameSync(t,file)};
const records=plan.files.map(it=>{
 const f=j(base,it.path),data=read(j(dir,n,it.path));
 assert.equal(sha(data),it.after);
 if(it.path.endsWith('.js'))new Script(data.toString());else assert.equal(JSON.parse(data).version,after);
 return {f,data,expected:it.before,rel:it.path};
});
function metadata(){
 if(!['03','04'].includes(n))return;
 for(const rel of ['profile-worker.json','.runtime/profile-activation-v1.json']){
  const f=j(base,rel),raw=read(f),v=JSON.parse(raw);
  assert.equal(v.host,process.env.COMPUTERNAME);assert.equal(v.profile,plan.profile);assert.equal(v.version,before);
  v.version=after;
  if(rel==='profile-worker.json'){
   assert.equal(v.bridge_port,n==='03'?8801:8811);assert(v.profile_binding_verified&&v.remote_claims_enabled);
   for(const it of plan.files)v.files[it.path]=it.after;
  }
  records.push({f,rel,data:Buffer.from(JSON.stringify(v,null,2)+'\n'),expected:sha(raw)});
 }
}
function interact(action){
 if(n!=='04')return ui(n,action);
 // Reuse the exact checked-in Windows UI helper with the Profile 2 extension identity.
 const file=read(j(root,'workers/rc-sync-v1/owner-a959cbd628/active.mjs')).toString();
 const part=file.slice(file.indexOf('const src=')+10,file.indexOf(',tab="'));
 const id=json(j(root,'config/imagegen-fleet.json')).workers.find(x=>x.id===n).extensionId;
 assert.equal(id,'bcidoooaoookhkdinnhgfjkjlemobhfl');
 const src=JSON.parse(part).replaceAll('"03"','"04"').replaceAll('Worker 03','Worker 04').replace('mfhcmhgnpjkellcjhpjcnioekmdmhfho',id);
 assert(src.includes(id)&&src.includes('Worker 04'));
 const bin=j(dir,'profile04-'+sha(src).slice(0,12)),fw=j(process.env.WINDIR,'Microsoft.NET','Framework64','v4.0.30319');
 if(!fs.existsSync(bin+'.cs'))fs.writeFileSync(bin+'.cs',src,{flag:'wx'});
 assert.equal(sha(read(bin+'.cs')),sha(src));
 if(!fs.existsSync(bin+'.exe')){
  const c=spawnSync(j(fw,'csc.exe'),['/nologo','/target:exe','/platform:x64','/out:'+bin+'.exe',...['UIAutomationClient','UIAutomationTypes','WindowsBase'].map(x=>'/reference:'+j(fw,'WPF',x+'.dll')),'/reference:System.Windows.Forms.dll',bin+'.cs'],{encoding:'utf8',windowsHide:true,timeout:20000});assert.equal(c.status,0,c.stdout);
  fs.writeFileSync(bin+'.sha256',sha(read(bin+'.exe')),{flag:'wx'});
 }
 assert.equal(sha(read(bin+'.exe')),read(bin+'.sha256').toString());
 const c=spawnSync(bin+'.exe',[n,action],{encoding:'utf8',windowsHide:true,timeout:25000});
 return {msg:c.stdout?.trim(),win:Number(/hwnd=(\d+)/.exec(c.stdout)?.[1]),status:c.status};
}
async function gate(){
 const x=await observe(n);
 assert.equal(x.ident,{'01':'a79cb84f32de9f15','02':'b4c82f055d86d117','03':'f6585659acbc9f13','04':'14c081fa6ab2acb9'}[n]);
 assert(x.fresh&&x.age<55&&x.current&&x.version===before&&x.receiver===before&&x.auto&&x.gate==='ready'&&x.can&&x.blocked===0&&x.deliveries===0&&!x.dual&&!x.maintenance,'not idle '+x.phase);
 const q=x.rows.filter(t=>t.status!=='deferred_review'),a=x.rows.find(t=>t.status==='deferred_review');
 assert(q.length===x.queued&&q.length<=1&&q.every(t=>!t.leased&&!t.receipt&&!t.pin&&!t.output&&!t.send&&
    (t.attempts===0||(t.match&&t.error==='job_timeout_requeued'&&t.age>180))),'outstanding job');
 const archived=a&&a.fast&&a.prior==='prompt_prepared'&&!a.leased&&!a.receipt&&!a.pin&&!a.output&&!a.send&&a.age>70;
 if(x.busy)assert(/^ref_probe_i\d+_s0_p0_r0_/.test(x.phase)&&
  (q.length===1&&q[0].match&&q[0].error==='job_timeout_requeued'||!q.length&&archived),'active browser');
 assert(!/unknown_send|foreign_draft/.test(x.phase),'draft protected');
 return JSON.stringify([x.ident,x.busy,x.queued,x.listing,x.slot,x.rows.map(({age,...rest})=>rest)]);
}
function audit(){
 const a=ui(n,'audit'),lines=a.msg.split(/\r?\n/).filter(l=>l.startsWith('window='+w+' '));assert.equal(lines.length,1,'window not located');
 const line=lines[0];console.log(line);
 assert(/domain=chatgpt_(home|conversation) addresses=1 tabs=[12] selected=1 extensions=[01] cam_toolbar=1 composer=1 nonempty=0 unreadable=0 attachments=0 stop=0 downloads=0 reload=1$/.test(line),'preserve draft');
 return line.includes('tabs=1 ')&&line.includes('extensions=0 ');
}
async function run(){
 if(mode==='verify'){const x=await observe(n);console.log(n,x.version,x.receiver,x.current,x.fresh,x.phase);return}
 for(const r of records)assert.equal(sha(read(r.f)),r.expected,r.rel+' changed');
 if(n!=='01'){const reg=await import('../../scripts/imagegen-fleet-registry.mjs');assert(reg.fleetBinding(n).admission)}
 metadata();
 let stamp,single;
 for(let round=0;round<12;round++){
  try{stamp=await gate();single=audit();await sleep(1150);assert.equal(stamp,await gate());break}
  catch(e){if(round===11||mode==='probe')throw e;if(!round)console.log('Waiting',n,e.message.slice(0,95));await sleep(4800)}
 }
 if(mode==='probe'){console.log(n,'preflight passed');return}
 const probe=interact((single?'show-':'probe-')+w);
 console.log(n,probe.msg);assert(probe.status===0&&probe.win===w,'extension card unconfirmed');
 let invoked=false;const touched=[];
 try{
  assert.equal(stamp,await gate());
  for(const r of records){
   assert.equal(sha(read(r.f)),r.expected);const save=j(backup,r.rel);
   fs.mkdirSync(path.dirname(save),{recursive:true});
   if(!fs.existsSync(save))fs.writeFileSync(save,read(r.f),{flag:'wx',flush:true});
   assert.equal(sha(read(save)),r.expected);
  }
  for(const r of records){
   assert.equal(sha(read(r.f)),r.expected);atomic(r.f,r.data);touched.push(r);assert.equal(sha(read(r.f)),sha(r.data));
  }
  if(n!=='01'){const reg=await import('../../scripts/imagegen-fleet-registry.mjs');assert.equal(reg.fleetBinding(n).version,after)}
  const c=interact('reload-'+w);console.log(n,c.status,c.msg);
  invoked=c.msg?.includes('invoked='+n);assert(invoked,'reload not verified');
  atomic(j(dir,n+'-activation.json'),JSON.stringify({profile:n,at:new Date(),version:after,extensionOnly:true,jobWrites:0}));
 }catch(e){
  if(!invoked)for(const r of touched.reverse()){assert.equal(sha(read(r.f)),sha(r.data));atomic(r.f,read(j(backup,r.rel)))}
  throw e;
 }finally{const b=interact('return-'+w);console.log(n,'restored',b.status,b.msg)}
 for(let i=0;i<12;i++){
  await sleep(3000);const s=await observe(n);
  if(i===4&&s.version===after&&!s.current&&s.gate==='ready'&&!s.deliveries&&!s.blocked){
   const rec=spawnSync(process.execPath,['workers/picked-fleet-v2/receiver266.mjs',n,String(w)],{cwd:root,encoding:'utf8',timeout:48000,windowsHide:true});
   console.log(n,'receiver',rec.status,rec.stdout?.slice(-150))
  }
  if(i%4===0)console.log(n,s.disk,s.version,s.receiver,s.current,s.phase);
  if(s.version===after&&s.current&&s.receiver===after&&s.fresh){console.log(n,'verified',s.phase);return}
 }
 throw Error('awaiting receiver heartbeat');
}
await run();
