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
const backup=join(home,'before-routing-eight-1222');
const hash=data=>createHash('sha256').update(data).digest('hex');
const regular=file=>{
 assert.ok(fs.lstatSync(file).isFile()&&fs.realpathSync(file).toLowerCase()===file.toLowerCase());
 return fs.readFileSync(file);
};
const changes=[
  {
    "name": "binding.mjs",
    "sha256": "44bedc8e8c8e86b5b7f303e31e3c1c2389a4cc7b03aefa05501b0dc536a160e7",
    "ed": [
      [
        "/^0[1-6]$/",
        "/^0[1-8]$/"
      ],
      [
        "must(w.admission&&cfg.enabled",
        "if(!single&&['07','08'].includes(id)){\n  const expected=id==='07'?8851:8861;\n  must(w.profile==='Profile '+Number(id)&&w.bridge===expected&&w.monitor===expected+1&&w.listing==='verified-skill','new_slot_binding');\n }\n must(w.admission&&cfg.enabled"
      ]
    ]
  },
  {
    "name": "review-tick.mjs",
    "sha256": "16c3575e33d1ba59435e14149aaf39267b608e463ad50d9bdba48d23d9e0e07a",
    "ed": [
      [
        "/^0[1-6]$/",
        "/^0[1-8]$/"
      ]
    ]
  },
  {
    "name": "dispatch.mjs",
    "sha256": "0aed7165883edbe6f93a43eac7d625733f9afe5b3725eb9d5f43780cd437b9c2",
    "ed": [
      [
        "8831:'05',8841:'06'",
        "8831:'05',8841:'06',8851:'07',8861:'08'"
      ],
      [
        "camCliReady(c.rt,s,registry?registry.bridgePort(c.n):8791)",
        "camCliReady(c.rt,s,registry?registry.bridgePort(c.n):8791,c.n)"
      ],
      [
        "function camCliReady(rt,s,port){",
        "function camCliReady(rt,s,port,id){"
      ],
      [
        "if(!expected[port]||cliExists",
        "if(!expected[port]||expected[port]!==id||cliExists"
      ]
    ]
  },
  {
    "name": "worker.test.mjs",
    "sha256": "5885ec2b6735775cce11479f951194f10a8b133f63d26078e557724745d83ed1",
    "ed": [
      [
        "only the six assigned ChatGPT profiles are routable on machine 2",
        "only registered and bound CLI profiles 01 through 08 can route on machine 2"
      ],
      [
        " assert.deepEqual([...ids].sort(),['01','02','03','04','05','06']);",
        " const base=['01','02','03','04','05','06'];\n const added=['07','08'].filter(id=>ids.includes(id));\n assert.deepEqual([...ids].sort(),[...base,...added]);\n for(const id of added){\n  const b=binding(id);\n  assert.equal(b.chrome,'Profile '+Number(id));\n  assert.equal(b.port,id==='07'?8851:8861);\n }"
      ],
      [
        ".size,6);",
        ".size,ids.length);"
      ],
      [
        "['00','07','08','1','../01','01 ']",
        "['00','09','10','1','../01','01 ',...['07','08'].filter(id=>!ids.includes(id))]"
      ]
    ]
  },
  {
    "name": "review-tick.test.mjs",
    "sha256": "a070ce6b7812630891ab86a886bae3e0c6183243611d872720b3070668d7815b",
    "ed": [
      [
        "'05','06','07'],fn,tmp",
        "'05','06','07','08','09'],fn,tmp"
      ],
      [
        "assert.deepEqual(seen,['01','04','05','06']);",
        "assert.deepEqual(seen,['01','04','05','06','07','08']);",
        2
      ],
      [
        "'06':'not_single'",
        "'06':'not_single','07':'not_single','08':'not_single'"
      ]
    ]
  },
  {
    "name": "router-v2-check.test.mjs",
    "sha256": "96c10b3f3392fdc4a88285faf45f843eca8df5f02f0b1ecebad75407645a261a",
    "ed": [
      [
        "'./router-v2-check.mjs'",
        "'./listing-routing-v1.mjs'"
      ],
      [
        "const bucket=",
        "test('new slots participate independently and an exhausted one is skipped',()=>{\n const rows={'07':capacity(bucket(21,10),1),'08':capacity(bucket(11,5),1),'03':capacity(bucket(20,100),1)};\n assert.deepEqual(rank(rows),['08','07']);\n assert.throws(()=>gate({worker:'07',at:10,until:3000},'08',100));\n});\nconst bucket="
      ]
    ]
  },
  {
    "name": "listing-routing-v1.mjs",
    "sha256": "05d1d83f7e72162c5172bc57b3c07dfca011af6c41a97ebbf366172086c5761c",
    "ed": [
      [
        " const s=read('state'),now=Date.now();\n return authorized(b,read('route'),s,read('qualification'))&&s.phase==='ready'&&",
        " const s=read('state'),q=read('qualification'),now=Date.now();\n return q.ok===true&&authorized(b,read('route'),s,q)&&s.phase==='ready'&&"
      ],
      [
        " if(info.expires<=Date.now())",
        " if(!Number.isSafeInteger(info.expires)||info.expires<=Date.now())"
      ]
    ]
  }
];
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
