import fs from 'node:fs';import path from 'node:path';
import assert from 'node:assert/strict';import {createHash} from 'node:crypto';import {Script} from 'node:vm';
const j=path.join,dir=j('workers','fleet-267-c1717'),mod=j('workers','picked-fleet-v2'),read=f=>fs.readFileSync(f,'utf8'),sha=s=>createHash('sha256').update(s).digest('hex');
function save(f,s){fs.mkdirSync(path.dirname(f),{recursive:true});if(!fs.existsSync(f))fs.writeFileSync(f,s,{flag:'wx',flush:true});assert.equal(sha(read(f)),sha(s))}
const prior=JSON.parse(read(j('workers','fleet-266-c1717','candidate.json'))),workers=[];
function validSkillFile(ref,buf){
 const name=ref.file_name,mime=ref.mime_type;
 const png=mime==='image/png'&&name.endsWith('.png')&&buf.length>8&&[137,80,78,71,13,10,26,10].every((v,i)=>buf[i]===v);
 if(png)return true;
 if(/^garment-source\.jpe?g$/.test(name))
  return mime==='image/jpeg'&&buf.length>3&&buf[0]===255&&buf[1]===216&&buf[2]===255;
 if(name==='garment-source.webp')
  return mime==='image/webp'&&buf.length>12&&String.fromCharCode(...buf.subarray(0,4))==='RIFF'&&String.fromCharCode(...buf.subarray(8,12))==='WEBP';
 return false;
}
for(const old of prior.workers){
 const id=old.id,base=['01','02'].includes(id)?'.':j('profile-workers','chatgpt-'+id);
 const files=old.files.map(it=>{
 const src=read(j(base,it.path));assert.equal(sha(src),it.after);
 let out=src.replaceAll('0.11.266','0.11.267');
 if(it.path.endsWith('chatgpt-assist.js')){
 const part="h!==r.sha256||r.mime_type!=='image/png'";
 assert.equal(out.split(part).length,2);
 out=out.replace("  async function attach(message) {",validSkillFile.toString()+"\n  async function attach(message) {")
 .replace(part,"h!==r.sha256||!validSkillFile(r,new Uint8Array(await f.arrayBuffer()))");
 assert(out.includes('function validSkillFile(')&&out.includes('camTenRoleNames(message.skill_prompt,'));
 const check=new Script(out.slice(out.indexOf("function validSkillFile("),out.indexOf("  async function attach(message) {"))+";validSkillFile").runInNewContext();
 const jpg=Buffer.from([255,216,255,224]),png=Buffer.from([137,80,78,71,13,10,26,10,0]),web=Buffer.from('RIFF0000WEBP0');
 for(const [name,type,buf] of [['artwork-1.png','png',png],['garment-source.png','png',png],['garment-source.jpg','jpeg',jpg],['garment-source.jpeg','jpeg',jpg],['garment-source.webp','webp',web],['c1717-moss-neck.png','png',png]]){
 const v={file_name:name,mime_type:'image/'+type};assert(check(v,buf));assert(!check(v,type==='png'?jpg:png));assert(!check({...v,mime_type:'image/gif'},buf));
 }
 assert(!check({file_name:'artwork-1.jpg',mime_type:'image/jpeg'},jpg));
 }
 if(it.path.endsWith('.js'))new Script(out);else assert.equal(JSON.parse(out).version,'0.11.267');
 assert.notEqual(src,out);save(j(dir,id,it.path),out);return {path:it.path,before:sha(src),after:sha(out)};
 });
 workers.push({...old,files,version_from:'0.11.266',version_to:'0.11.267'});
}
save(j(dir,'candidate.json'),JSON.stringify({workers},null,2)+'\n');
for(const name of ['upgrade','receiver']){
 const orig=read(j(mod,name+'266.mjs'));let out=orig.replaceAll('0.11.266','0.11.267').replaceAll('fleet-266-c1717','fleet-267-c1717').replaceAll('receiver266','receiver267').replaceAll('cam266','cam267').replace("n==='01'?'0.11.263':'0.11.265'","'0.11.266'");
 if(name==='upgrade')assert(out.includes("before='0.11.266',after='0.11.267'"));
 save(j(mod,name+'267.mjs'),out);
}
console.log('staged',workers.map(x=>x.id),'hash, signatures and mime ok');
