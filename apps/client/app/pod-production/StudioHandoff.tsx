import { useState } from "react";
import { ArtworkDrop, FilePreview, StudioEmpty, StudioHeading, StudioLayout, validateBatch } from "./StudioShared";
import { downloadBlob, MAX_FILES } from "./printPng";
import { podHref } from "./navigation";

type Tool="extract"|"restore"|"personalization";
const tools={
  extract:{title:"Extract Design",hint:"Isolate the original ink. Preserve text, color, position and transparent background."},
  restore:{title:"Restore Design",hint:"Restore existing detail without inventing text, objects or altering the source."},
  personalization:{title:"Personalization",hint:"Record exact spelling, requested changes, and placement. Keep all other artwork unchanged."},
};
export function StudioLibrary({canRun}:{canRun:boolean}){
  const [files,setFiles]=useState<File[]>([]);
  const [message,setMessage]=useState("");
  return <section className="pod-studio"><StudioHeading title="Design Library" description="Inspect master artwork on this device."/><StudioLayout input={<>
    <div className="pod-step-title"><span>01</span><h3>Local master files</h3></div>
    <ArtworkDrop disabled={!canRun||files.length>=MAX_FILES} count={files.length} onFiles={next=>{
      if(!canRun)return;
      const valid=validateBatch(next,files.length);
      setFiles(old=>[...old,...valid.files].slice(0,MAX_FILES));setMessage(valid.message);
    }}/>
    <p className="pod-notice">Temporary gallery. Files are not saved to a shared CAM library. Reopen approved artwork from your storage when needed.</p>
    {message&&<p role="status">{message}</p>}
    <div className="pod-actions"><a href={podHref("print-ready")}>Open Print Ready</a></div>
  </>} results={<>
    <StudioHeading title="Master gallery" description={files.length+" files in this session"}/>
    {files.length?<div className="pod-result-grid">{files.map((f,i)=><article className="pod-result-card" key={i}><FilePreview file={f}/><strong>{f.name}</strong><div className="pod-actions"><button disabled={!canRun} onClick={()=>downloadBlob(f,f.name)}>Download original</button><button disabled={!canRun} onClick={()=>setFiles(old=>old.filter((_,n)=>n!==i))}>Remove</button></div></article>)}</div>:<StudioEmpty section="library" title="No master artwork loaded" text="Add approved local PNG files to inspect and reuse."/>}
  </>}/></section>;
}
export function StudioConfiguration(){
  return <section className="pod-studio"><StudioHeading title="Production configuration" description="Available capabilities and output contracts."/><div className="pod-config-grid">
    {[["Local raster processing","Available","PNG · 4K long edge or 4500 × 5400 · 300 DPI"],["AI extract and restoration","Not connected","Prepare a request and use an authorized worker."],["Real-ESRGAN","Not connected","Current upscale uses conventional browser resampling."],["Shared orders and assets","Not connected","Session-only order drafts and galleries."],["Input validation","Available","PNG / JPG / WebP · 40 MB · 20 files · 32 MP"],["Order approval","Available","Visual review required before order export."]].map(([title,status,desc])=><article key={title} className="pod-result-card pod-config-card"><strong>{title}</strong><span className="pod-chip">{status}</span><p>{desc}</p></article>)}
  </div></section>;
}
export function StudioHandoff({section,canRun,canSpy}:{section:Tool;canRun:boolean;canSpy:boolean}){
  const [files,setFiles]=useState<File[]>([]);
  const [hint,setHint]=useState("");
  const [placement,setPlacement]=useState("detect");
  const [preset,setPreset]=useState("4k");
  const [message,setMessage]=useState("");
  const t=tools[section];
  function add(next:File[]){
    if(!canRun)return;
    const valid=validateBatch(next,files.length);
    setFiles(old=>[...old,...valid.files].slice(0,MAX_FILES));
    setMessage(valid.message);
  }
  function exportRequest(){
    if(!canRun||!files.length)return;
    const request={schema:"cam-pod-studio-handoff-v1",status:"draft_not_submitted",tool:section,
      instructions:hint.trim()||t.hint,placement,preset,dpi:300,
      sources:files.map(f=>({name:f.name,size:f.size,type:f.type}))};
    downloadBlob(new Blob([JSON.stringify(request,null,2)],{type:"application/json"}),section+"_request.json");
    setMessage("Request exported. Send it with the original files to your authorized production worker.");
  }
  return <section className="pod-studio"><StudioHeading title={t.title} description={t.hint}><span className="pod-chip">Draft · Worker not connected</span></StudioHeading>
    <StudioLayout input={<>
      <div className="pod-step-title"><span>01</span><h3>Input &amp; settings</h3></div>
      <ArtworkDrop disabled={!canRun||files.length>=MAX_FILES} count={files.length} onFiles={add}/>
      <label>Artwork instructions<textarea disabled={!canRun} maxLength={4000} value={hint} placeholder={t.hint} onChange={e=>setHint(e.target.value)}/></label>
      <div className="pod-actions"><button disabled={!canRun} onClick={()=>setHint(t.hint)}>Use fidelity prompt</button></div>
      <label>Print position<select disabled={!canRun} value={placement} onChange={e=>setPlacement(e.target.value)}>{["detect","front","back","left-chest","right-chest","other"].map(v=><option key={v}>{v}</option>)}</select></label>
      <label>Output preset<select disabled={!canRun} value={preset} onChange={e=>setPreset(e.target.value)}><option value="4k">4K · 300 DPI</option><option value="shirt">4500 × 5400 · 300 DPI</option></select></label>
      <p className="pod-notice">Local request preparation only. No AI job is submitted from this page.</p>
      <div className="pod-actions"><button className="pod-primary" disabled={!canRun||!files.length} onClick={exportRequest}>Export request</button>{canSpy&&section==="extract"&&<a href="/etsy-spy">Open Tiktok Spy</a>}</div>
      {message&&<p role="status" className="pod-notice">{message}</p>}
    </>} results={<>
      <StudioHeading title="Source gallery" description="Review the original images before handing them off."/>
      {files.length?<div className="pod-result-grid">{files.map((f,i)=><article className="pod-result-card" key={i}><FilePreview file={f}/><strong>{f.name}</strong><div className="pod-actions"><button disabled={!canRun} onClick={()=>setFiles(old=>old.filter((_,n)=>n!==i))}>Remove</button></div></article>)}</div>:<StudioEmpty section={section} title="Add your source images" text="Preview images and prepare a request for your production workflow."/>}
    </>}/>
  </section>;
}
