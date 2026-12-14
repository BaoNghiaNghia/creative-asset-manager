// Register a visible, current-user CAM ImageGen worker. No elevated rights and no replacement of existing tasks.
import fs from 'node:fs';import path from 'node:path';import {fileURLToPath} from 'node:url';import {spawnSync} from 'node:child_process';import assert from 'node:assert/strict';
const ctl=path.dirname(fileURLToPath(import.meta.url)),root=path.resolve(ctl,'../..');
const n=process.argv[2],host=process.env.COMPUTERNAME;
assert(['DESKTOP-3FR0LF0','DESKTOP-KLNUCK8'].includes(host)&&n==='picked-fleet-v2');
const task='CAM Picked Fleet v2',exe=process.execPath,script=path.join(ctl,'dispatch.mjs');
for(const f of [exe,script,path.join(ctl,'test.mjs')])assert(fs.lstatSync(f).isFile());
assert(!fs.existsSync(path.join(ctl,'STOP')));
const call=(cmd,args)=>spawnSync(cmd,args,{encoding:'utf8',windowsHide:true,timeout:15000,stdio:['ignore','pipe','pipe']});
const who=call('whoami.exe',['/user','/fo','csv','/nh']);assert.equal(who.status,0);const sid=who.stdout.match(/S-1-5-21-[0-9-]+/g);assert.ok(sid?.length===1,'interactive_identity_unverified');
const escape=s=>String(s).replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('"','&quot;');
const test=call(exe,[path.join(ctl,'test.mjs')]);assert(test.status===0&&test.stdout.includes('verified'),test.stderr?.slice(-300));
const args='"'+script+'" --tick';
const xml='<?xml version="1.0" encoding="UTF-16"?>\n<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">'+
'<RegistrationInfo><Description>CAM. Prepare and submit one authorized Picked image role per available ChatGPT profile and reconcile its receipt.</Description></RegistrationInfo>'+
'<Triggers><TimeTrigger><Repetition><Interval>PT1M</Interval><StopAtDurationEnd>false</StopAtDurationEnd></Repetition><StartBoundary>'+new Date(Date.now()+60_000).toISOString().replace(/\.\d+Z$/,'Z')+'</StartBoundary><Enabled>true</Enabled></TimeTrigger><LogonTrigger><Enabled>true</Enabled><UserId>'+sid[0]+'</UserId><Delay>PT15S</Delay></LogonTrigger></Triggers>'+
'<Principals><Principal id="Author"><UserId>'+sid[0]+'</UserId><LogonType>InteractiveToken</LogonType><RunLevel>LeastPrivilege</RunLevel></Principal></Principals>'+
'<Settings><MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy><DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries><StopIfGoingOnBatteries>false</StopIfGoingOnBatteries><AllowHardTerminate>false</AllowHardTerminate><StartWhenAvailable>true</StartWhenAvailable><AllowStartOnDemand>true</AllowStartOnDemand><Enabled>true</Enabled><Hidden>false</Hidden><ExecutionTimeLimit>PT0S</ExecutionTimeLimit><Priority>7</Priority></Settings>'+
'<Actions Context="Author"><Exec><Command>'+escape(exe)+'</Command><Arguments>'+escape(args)+'</Arguments><WorkingDirectory>'+escape(root)+'</WorkingDirectory></Exec></Actions></Task>';
const xmlFile=path.join(ctl,n+'.xml');fs.writeFileSync(xmlFile,Buffer.concat([Buffer.from([0xff,0xfe]),Buffer.from(xml,'utf16le')]));
function query(){const r=call('schtasks.exe',['/Query','/TN',task,'/XML']);if(r.status!==0)return null;return (r.stdout||'').replace(/\u0000/g,'').replace(/\r/g,'')}
function match(x){if(typeof x!=='string')return false;const get=n=>{const a=[...x.matchAll(new RegExp('<'+n+'>([\\s\\S]*?)</'+n+'>','g'))];return a.length===1?a[0][1].replaceAll('&quot;','"').replaceAll('&lt;','<').replaceAll('&gt;','>').replaceAll('&amp;','&'):null;};return get('Command')===exe&&get('Arguments')===args&&get('WorkingDirectory')===root&&get('LogonType')==='InteractiveToken'&&(get('RunLevel')==='LeastPrivilege'||!/<RunLevel(?:\s|>)/.test(x))&&get('MultipleInstancesPolicy')==='IgnoreNew'&&x.includes(sid[0])&&x.includes('<Interval>PT1M</Interval>')&&x.includes('<LogonTrigger>')}
let existing=query();if(existing){assert.ok(match(existing),'existing_task_not_owned');const run=process.argv.includes('--run-verified')?call('schtasks.exe',['/Run','/TN',task]):null;console.log(JSON.stringify({state:'existing_task_verified',task,claims_jobs:true,replay:false,run_requested:run?run.status===0:null}));process.exit(0)}
if(!process.argv.includes('--apply')){console.log(JSON.stringify({state:'eligible',task,account:'current_interactive_user',period_seconds:60,replay:false}));process.exit(0)}
const r=call('schtasks.exe',['/Create','/TN',task,'/XML',xmlFile]);
if(r.status!==0){console.log(JSON.stringify({state:'task_registration_failed',exit:r.status,error:(r.stderr||r.stdout||'').slice(0,300)}));process.exitCode=1;}else{assert.ok(match(query()),'task_registration_unverified');const run=call('schtasks.exe',['/Run','/TN',task]);console.log(JSON.stringify({state:'task_registered_verified',task,period_seconds:60,logon_trigger:true,run_requested:run.status===0,claims_jobs:true,replay:false}));}