// Install alongside fleet-metrics.mjs on the paired Windows host. Never edit a CLI profile.
import {regular,sha,home,host} from './binding.mjs';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import {join} from 'node:path';
import {spawnSync} from 'node:child_process';
const mode=process.argv[2];
assert.equal(host,'DESKTOP-KLNUCK8');
assert.ok(['check','install','rollback'].includes(mode));
const target=join(home,'fleet-metrics.mjs'),backup=join(home,'fleet-metrics.before-reserve-1223.mjs');
const current=regular(target,150000);
const old=fs.existsSync(backup)?regular(backup,150000):current;
assert.equal(sha(old),'3c811ab38ae9ac66e1ed1a1a2e7835209088d1f21cffd0b1a57bb13f155886ba');
let data=old.toString('utf8');
for(const [before,after] of [
  [
    "function capacityLabel(",
    "\n// A fresh router veto can remove a false ready signal. It cannot admit a worker.\n// retryAt is a recheck time. Only the dispatcher reads live quota before a claim.\nfunction reflectReserve(shown,slot,snapshot,at){\n if(shown.state!=='ready'||snapshot?.host!==host||!Number.isSafeInteger(snapshot.at)||\n    snapshot.at>at||at-snapshot.at>=90000||!Array.isArray(snapshot.order)||snapshot.order.includes(slot))return shown;\n const row=snapshot.rows?.[slot];\n if(row?.state!=='low'||!Number.isFinite(row.remaining)||row.remaining<=0||row.remaining>1)return shown;\n return {state:'quota',retryAt:snapshot.at+90000};\n}\nfunction latestRouting(){\n try{return JSON.parse(regular(join(root,'listing-routing-v1.json'),16384))}\n catch{return null}\n}\n\nfunction capacityLabel("
  ],
  [
    " const shown=capacityLabel(initial,slot,hold,sampledAt);",
    " const signalLabel=capacityLabel(initial,slot,hold,sampledAt);\n const shown=quiet&&!busy&&!uncertain&&!queued&&signalLabel.state==='ready'\n  ?reflectReserve(signalLabel,slot,latestRouting(),Date.now()):signalLabel;"
  ],
  [
    "if(mode==='test'){",
    "if(mode==='test'){\n const sample={host,at:200000,rows:{'02':{state:'low',remaining:1}},order:['06']};\n const idle={state:'ready'};\n assert.deepEqual(reflectReserve(idle,'02',sample,201000),{state:'quota',retryAt:290000});\n assert.equal(reflectReserve(idle,'06',sample,201000),idle);\n assert.equal(reflectReserve(idle,'02',sample,290000),idle);\n assert.equal(reflectReserve(idle,'02',sample,199999),idle);\n assert.equal(reflectReserve(idle,'02',{...sample,order:['02']},200000),idle);\n assert.equal(reflectReserve(idle,'02',{...sample,host:'other'},200000),idle);\n assert.equal(reflectReserve(idle,'02',null,200000),idle);\n assert.equal(reflectReserve(idle,'02',{...sample,rows:{'02':{state:'low',remaining:19}}},200000),idle);\n for(const state of ['STOP','paused','processing','review','quota','offline']){\n  const original={state,retryAt:1234567};\n  assert.equal(reflectReserve(original,'02',sample,200000),original);\n }\n"
  ],
  [
    "23 checks OK",
    "23 base checks plus 14 reserve checks OK"
  ]
]){
 assert.equal(data.split(before).length,2);
 data=data.replace(before,()=>after);
}
const next=Buffer.from(data);
assert.ok(current.equals(old)||current.equals(next));
const candidate=join(home,'metrics-reserve-test-'+process.pid+'.mjs');
const wanted=mode==='rollback'?old:next;
fs.writeFileSync(candidate,wanted,{flag:'wx',flush:true});
try{
 const test=spawnSync(process.execPath,['--no-warnings',candidate,'test'],{cwd:home,windowsHide:true,encoding:'utf8',timeout:30000});
 assert.equal(test.status,0,test.stderr);
 console.log(test.stdout.trim());
 if(mode==='install'&&!fs.existsSync(backup))fs.writeFileSync(backup,old,{flag:'wx',flush:true});
 if(mode!=='check'&&!current.equals(wanted)){
  assert.ok(regular(backup,150000).equals(old)&&regular(target,150000).equals(current));
  assert.ok(regular(candidate,150000).equals(wanted));
  fs.renameSync(candidate,target);
 }
 if(mode!=='check')assert.ok(regular(target,150000).equals(wanted));
 console.log(mode,sha(wanted));
}finally{if(fs.existsSync(candidate))fs.unlinkSync(candidate)}
