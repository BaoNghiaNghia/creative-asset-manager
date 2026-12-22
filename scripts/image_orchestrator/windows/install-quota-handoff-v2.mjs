// Run from CAM-Codex-CLI on machine 2. Verify exact inputs and retain byte-for-byte rollback copies.
import fs from 'node:fs';
import {join,resolve} from 'node:path';
import {createHash} from 'node:crypto';
import {spawnSync} from 'node:child_process';
import assert from 'node:assert/strict';
const mode=process.argv[2];
assert.ok(['check','install','rollback'].includes(mode));
assert.equal(process.env.COMPUTERNAME,'DESKTOP-KLNUCK8');
const home=process.cwd(),fleet=resolve(home,'../CAM Image Extension/workers/picked-fleet-v2');
const backup=join(home,'before-quota-auto-1222');
const hash=data=>createHash('sha256').update(data).digest('hex');
const regular=file=>{
 assert.ok(fs.lstatSync(file).isFile()&&fs.realpathSync(file).toLowerCase()===file.toLowerCase());
 return fs.readFileSync(file);
};
const changes=[
  {
    "name": "quota-watch.mjs",
    "sha256": "f9896f7f4ec2984d87a3096fda9c94aafeacc255c9c7f0da01a3b636865898e6",
    "ed": [
      [
        "now-q.at>=15*60_000",
        "now-q.at>=270_000"
      ],
      [
        "if(ours(q)&&q.retryAt>now&&d.action==='available'&&!freshCapacity(buckets))",
        "if(ours(q)&&d.action==='available'&&(!freshCapacity(buckets)||\n    buckets.some(x=>[x.primary,x.secondary].some(w=>w&&w.used>=99))))"
      ]
    ]
  },
  {
    "name": "quota-watch.test.mjs",
    "sha256": "c08eba2e74157bd8f16b6b06d562d3683b78e7e7c283daba99fc74d84ad667e5",
    "ed": [
      [
        "refreshDue(q,900_999)",
        "refreshDue(q,270_999)"
      ],
      [
        "refreshDue(q,901_000)",
        "refreshDue(q,271_000)"
      ]
    ]
  },
  {
    "name": "listing-routing-v1.mjs",
    "sha256": "8942d6ffee3b8e4e6f3691f186fe1ef18ebaf1b2fd33e578da8cc5b0a6547945",
    "ed": [
      [
        "import {decision,authorized}",
        "import {decision,authorized,ours}"
      ],
      [
        " if(!live(b)||blocked(b))return void(rows[n]={state:'occupied'});",
        " const read=k=>JSON.parse(regular(join(b.dir,k+'.json'),4096));\n const q=read('qualification'),s=read('state');\n if(authorized(b,read('route'),s,q)&&ours(q)){\n  rows[n]={state:'quota',until:q.retryAt,checkAfter:Math.min(q.retryAt,q.at+270000)};\n  return;\n }\n if(!live(b)||blocked(b))return void(rows[n]={state:s.phase==='paused'?'paused':'occupied'});"
      ]
    ]
  },
  {
    "name": "dispatch.mjs",
    "sha256": "3e3317395f41a1f4f84a1828ae40ef95158c3d804ef349b817072f4a2351e607",
    "ed": [
      [
        "       const result=await reconcileEmpty(c,cam);\n       save(log,{at:Date.now(),result});",
        "       const result=await reconcileEmpty(c,cam);\n       save(log,{at:Date.now(),result});\n       try{\n        const {sweepQuota}=await import('../../../CAM-Codex-CLI/quota-handoff-v2.mjs');\n        const outcomes=await sweepQuota(c,cam,stopped);\n        save(join(dir(c),'quota-audit-v2.json'),{at:Date.now(),outcomes});\n       }catch(e){summary.quotaCheck=tag(e)}"
      ]
    ]
  }
];
if(mode!=='rollback')assert.equal(hash(regular(join(home,'quota-handoff-v2.mjs'))),'9f5e957e8af8f266077354842e339d53b7605ce508ecf9a00e5e3b3d8b352387');
fs.mkdirSync(backup,{recursive:true});
assert.equal(fs.realpathSync(backup).toLowerCase(),backup.toLowerCase());
const prepared=[];
for(const {name,sha256,ed} of changes){
 const file=join(name==='dispatch.mjs'?fleet:home,name),saved=join(backup,name);
 const current=regular(file);
 if(!fs.existsSync(saved)){
  assert.equal(hash(current),sha256,name);
  fs.writeFileSync(saved,current,{flag:'wx',flush:true});
 }
 const orig=regular(saved);
 assert.equal(hash(orig),sha256,name);
 let content=orig.toString('utf8');
 for(const [before,after,count=1] of ed){
  assert.equal(content.split(before).length,count+1,name+' pattern: '+before);
  content=content.replaceAll(before,()=>after);
 }
 const revised=Buffer.from(content);
 assert.ok(current.equals(orig)||current.equals(revised),name+' changed outside this rollout');
 const next=mode==='rollback'?orig:revised;
 if(current.equals(next))continue;
 const tmp=join(backup,'stage-'+name);
 if(fs.existsSync(tmp))assert.ok([hash(orig),hash(revised)].includes(hash(regular(tmp))));
 fs.writeFileSync(tmp,next,{flush:true});
 const check=spawnSync(process.execPath,['--check',tmp],{encoding:'utf8',windowsHide:true});
 assert.equal(check.status,0,check.stderr);
 prepared.push({file,tmp,current,next});
}
if(mode!=='check'){
 for(const {file,tmp,current,next} of prepared){
  assert.ok(regular(file).equals(current)&&regular(tmp).equals(next));
  fs.renameSync(tmp,file);
  assert.ok(regular(file).equals(next));
 }
}
console.log(mode,prepared.length,'changes verified');
