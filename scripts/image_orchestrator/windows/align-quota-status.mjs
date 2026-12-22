import {regular,sha,home,host} from './binding.mjs';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import {join} from 'node:path';
import {spawnSync} from 'node:child_process';
const mode=process.argv[2];
assert.equal(host,'DESKTOP-KLNUCK8');
assert.ok(['check','install','rollback'].includes(mode));
const target=join(home,'fleet-metrics.mjs'),copy=join(home,'before-quota-auto-1222','fleet-metrics.mjs');
const current=regular(target,150000);
const old=fs.existsSync(copy)?regular(copy,150000):current;
assert.equal(sha(old),'57704290c1c2ee28095ff3a951573bf5196853ded42cc4848253249bb667891c');
let data=old.toString('utf8');
for(const [a,b] of [
  [
    "import {signal} from './cli-signal.mjs';",
    "import {signal} from './cli-signal.mjs';\nimport {gate} from './listing-routing-v1.mjs';\n\nfunction capacityLabel(state,slot,cooldown,now){\n if(state!=='ready'||!cooldown)return {state};\n try{\n  const remaining=gate(cooldown,slot,now);\n  if(remaining>0)return {state:'quota',retryAt:now+remaining};\n  return {state};\n }catch{return {state:'paused'}}\n}"
  ],
  [
    " const label=stop?'STOP':!off?'extension_conflict':!live?'offline':!a.fresh?'stale':a.state;",
    " const initial=stop?'STOP':!off?'extension_conflict':!live?'offline':!a.fresh?'stale':a.state;\n const cf=join(b.dir,'listing-cooldown-v1.json');\n const hold=initial==='ready'&&!uncertain&&exists(cf)?read('listing-cooldown-v1'):null;\n const shown=capacityLabel(initial,slot,hold,sampledAt);\n const label=shown.state;"
  ],
  [
    "retryAt:a.cooldownUntil||null",
    "retryAt:shown.retryAt||a.cooldownUntil||null"
  ],
  [
    "if(mode==='test'){",
    "if(mode==='test'){\n const hold={worker:'05',at:1,until:100};\n assert.deepEqual(capacityLabel('ready','05',hold,10),{state:'quota',retryAt:100});\n assert.deepEqual(capacityLabel('ready','05',hold,100),{state:'ready'});\n assert.equal(capacityLabel('ready','03',hold,10).state,'paused');\n assert.equal(capacityLabel('processing','05',hold,10).state,'processing');\n assert.equal(capacityLabel('STOP','05',hold,10).state,'STOP');"
  ],
  [
    "18 checks OK",
    "23 checks OK"
  ]
]){
 assert.equal(data.split(a).length,2);
 data=data.replace(a,()=>b);
}
const updated=Buffer.from(data);
assert.ok(current.equals(old)||current.equals(updated));
const temp=join(home,'metrics-check-'+process.pid+'.mjs');
fs.writeFileSync(temp,mode==='rollback'?old:updated,{flag:'wx',flush:true});
const run=spawnSync(process.execPath,['--no-warnings',temp,'test'],{cwd:home,windowsHide:true,encoding:'utf8'});
assert.equal(run.status,0,run.stderr);
console.log(run.stdout.trim());
if(!fs.existsSync(copy))fs.writeFileSync(copy,old,{flag:'wx',flush:true});
assert.ok(regular(copy,150000).equals(old)&&regular(target,150000).equals(current));
if(mode!=='check')fs.renameSync(temp,target);
else fs.unlinkSync(temp);
console.log(mode,sha(regular(target,150000)));
