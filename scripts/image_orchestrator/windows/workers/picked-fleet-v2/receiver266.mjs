import fs from 'node:fs';
import assert from 'node:assert/strict';
import {setTimeout as sleep} from 'node:timers/promises';
import {observe} from '../../scripts/attachment-264-check.mjs';
import {ui} from '../rc-sync-v1/owner-a959cbd628/active.mjs';
const n=process.argv[2],win=n==='01'?Number(process.argv[3]):{'02':132230,'03':589930,'04':722150}[n];
async function gate(){
 const x=await observe(n);console.log(n,x.version,x.receiver,x.phase,x.gate,x.queued);
 if(x.version==='0.11.266'&&x.receiver===x.version&&x.current)return;
 assert(x.version==='0.11.266'&&x.disk===x.version&&x.fresh&&x.age<55&&x.auto&&x.gate==='ready'&&x.can&&!x.blocked&&!x.deliveries&&!x.dual&&!x.maintenance,'not quiescent');
 assert(!/unknown_send|foreign_draft|generating|waiting_for_chatgpt_image/.test(x.phase));
 const a=x.rows.filter(t=>t.status!=='deferred_review');
 assert(a.length===x.queued&&a.length<=1&&a.every(t=>!t.leased&&!t.receipt&&!t.pin&&!t.output&&!t.send&&(t.attempts===0||t.match&&t.error==='job_timeout_requeued'&&t.age>180)));
 const line=ui(n,'audit').msg.split('\n').find(l=>l.startsWith('window='+win+' '))?.trim();console.log(line);
 assert(/domain=chatgpt_home addresses=1 tabs=2 selected=1 extensions=1 cam_toolbar=1 composer=1 nonempty=0 unreadable=0 attachments=0 stop=0 downloads=0 reload=1$/.test(line),'only empty home is safe');
 return JSON.stringify([x.listing,x.slot,a.map(t=>t.id),line]);
}
const a=await gate();if(a){
 await sleep(1000);const b=await gate();if(b){
 assert(a===b);
 const f='workers/fleet-266-c1717/'+n+'-home-refresh.json';
 fs.writeFileSync(f,JSON.stringify({at:new Date(),trigger:'receiver_missing',jobWrites:0}),{flag:'wx'});
 const z=ui(n,'refresh',win);console.log(z.status,z.msg);assert.equal(z.status,0);
 for(let i=0;i<12;i++){await sleep(2500);const x=await observe(n);if(x.fresh&&x.current&&x.version===x.receiver&&x.version==='0.11.266'){console.log('verified',n,x.phase);break}}
}}
