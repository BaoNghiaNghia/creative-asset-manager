import { useEffect, useRef, useState, type ChangeEvent } from "react";
import { WorkspacePageHeader } from "../components/WorkspacePageHeader";
import { POD_SECTIONS, podHref, podSectionForPath, type PodSection } from "./navigation";
import { downloadBlob, makePrintPng, MAX_FILES, safeFilePart, validateInput, type PrintPreset, type PrintResult } from "./printPng";
import "./PodProductionPage.css";

type Position = "front"|"back"|"left-chest"|"right-chest"|"left-sleeve"|"right-sleeve"|"other";
const POSITIONS: Position[] = ["front","back","left-chest","right-chest","left-sleeve","right-sleeve","other"];
type BatchItem = { id:string; file:File; side:Position; status:"pending"|"running"|"done"|"error"; result?:PrintResult; error?:string; approved:boolean; preview?:string };
function inferSide(name:string):Position {
  const value=name.toLowerCase();
  if(/back|sau/.test(value))return "back";
  if(/left.chest/.test(value))return "left-chest";
  if(/right.chest/.test(value))return "right-chest";
  if(/left.sleeve/.test(value))return "left-sleeve";
  if(/right.sleeve/.test(value))return "right-sleeve";
  return "front";
}

function BatchTool({section,canRun}: {section:"orders"|"upscale"|"print-ready";canRun:boolean}) {
  const orders=section==="orders";
  const [items,setItems]=useState<BatchItem[]>([]);
  const [preset,setPreset]=useState<PrintPreset>(section==="upscale"?"4k":"shirt");
  const [orderId,setOrderId]=useState("");
  const [request,setRequest]=useState("");
  const [busy,setBusy]=useState(false);
  const [message,setMessage]=useState("");
  const stop=useRef(false), lock=useRef(false), mounted=useRef(true);
  const urls=useRef(new Set<string>());
  useEffect(()=>{mounted.current=true;return()=>{mounted.current=false;stop.current=true;for(const url of urls.current)URL.revokeObjectURL(url);urls.current.clear();};},[]);
  const change=(id:string,patch:Partial<BatchItem>)=>{if(mounted.current)setItems(current=>current.map(x=>x.id===id?{...x,...patch}:x));};
  function onFiles(event:ChangeEvent<HTMLInputElement>){
    const files=Array.from(event.currentTarget.files??[]);
    event.currentTarget.value="";
    if(!canRun||lock.current)return;
    const valid:BatchItem[]=[]; const rejected:string[]=[];
    for(const f of files){
      try{validateInput(f); valid.push({id:crypto.randomUUID(),file:f,side:inferSide(f.name),status:"pending",approved:false});}
      catch(e){rejected.push(f.name+": "+(e instanceof Error?e.message:"Invalid file"));}
    }
    const available=Math.max(0,MAX_FILES-items.length);
    if(valid.length>available)rejected.push("Maximum "+MAX_FILES+" files in one batch.");
    setItems(old=>[...old,...valid.slice(0,available)]);
    setMessage(rejected.join(" | "));
  }
  function remove(item:BatchItem){if(lock.current)return;if(item.preview){URL.revokeObjectURL(item.preview);urls.current.delete(item.preview);}setItems(old=>old.filter(x=>x.id!==item.id));}
  function resetResults(next:PrintPreset){
    if(lock.current)return;setPreset(next);
    for(const item of items)if(item.preview){URL.revokeObjectURL(item.preview);urls.current.delete(item.preview);}
    setItems(old=>old.map(x=>({...x,result:undefined,preview:undefined,error:undefined,status:"pending",approved:false})));
  }
  async function run(){
    if(!canRun||lock.current||!items.length||(orders&&!orderId.trim()))return;
    const pending=items.filter(x=>x.status==="pending"||x.status==="error");
    if(!pending.length)return;
    lock.current=true;stop.current=false;setBusy(true);setMessage("");
    try{
      for(const item of pending){
        if(stop.current||!mounted.current)break;
        change(item.id,{status:"running",error:undefined,approved:false});
        try{
          const result=await makePrintPng(item.file,preset,section!=="upscale");
          if(!mounted.current)break;
          const preview=URL.createObjectURL(result.blob);urls.current.add(preview);
          if(item.preview){URL.revokeObjectURL(item.preview);urls.current.delete(item.preview);}
          change(item.id,{status:"done",result,preview});
        }catch(e){change(item.id,{status:"error",error:e instanceof Error?e.message:"Image processing failed."});}
      }
    }finally{lock.current=false;if(mounted.current){setBusy(false);if(stop.current)setMessage("Stopped after the current file. Completed files retained.");}}
  }
  const done=items.filter(x=>x.status==="done");
  const approved=done.filter(x=>x.approved);
  const ready=orders && !!orderId.trim() && items.length>0 && approved.length===items.length;
  const validOrderId=orderId.trim().length>0;
  function filename(item:BatchItem){return orders?safeFilePart(orderId)+"_"+item.side+"_"+item.id.slice(0,8)+"_"+item.result!.filename:item.result!.filename;}
  function manifest(){
    if(!canRun||!ready)return;
    const output={schema:"pod-production-local-order-v1",order_id:orderId.trim(),requirements:request,reviewed:true,
      preset,created_at:new Date().toISOString(),items:items.map(x=>({position:x.side,source_name:x.file.name,output_filename:filename(x),width:x.result!.width,height:x.result!.height,dpi:300,source_transparent:x.result!.sourceTransparent,reviewed:x.approved}))};
    downloadBlob(new Blob([JSON.stringify(output,null,2)],{type:"application/json"}),safeFilePart(orderId)+"_manifest.json");
  }
  return <section className="pod-panel">
    <div className="pod-panel-head"><div><h2>{orders?"Order preparation":section==="upscale"?"Batch raster upscale":"Print-ready PNG"}</h2><p>{orders?"Prepare each print position for a single order. Export a reviewed manifest and download the artwork files.":"Process PNG, JPG and WebP on this device. No upload or API fees."}</p></div><span className="pod-chip">Local · Raster</span></div>
    {!canRun&&<p className="pod-notice" role="status">Read-only access. Ask a tenant administrator for POD Production processing permission.</p>}
    <p className="pod-notice">{orders?"Session-only draft: order data and source files are not saved to CAM. Refreshing or leaving this page clears the draft.":"Conventional resampling only; AI Super Resolution is not connected. 300 DPI is PNG metadata, not reconstructed detail."}</p>
    {orders&&<div className="pod-order-fields"><label>Order ID<input disabled={!canRun||busy} value={orderId} maxLength={100} onChange={e=>{setOrderId(e.target.value);setItems(old=>old.map(x=>({...x,approved:false})));}} placeholder="ORDER-123456"/></label><label>Artwork instructions / personalization<textarea disabled={!canRun||busy} value={request} maxLength={4000} onChange={e=>{setRequest(e.target.value);setItems(old=>old.map(x=>({...x,approved:false})));}} placeholder="Print positions, spelling, names, design requirements…"/></label></div>}
    <div className="pod-control-row"><label>Output preset<select disabled={busy||!canRun} value={preset} onChange={e=>resetResults(e.target.value as PrintPreset)}><option value="4k">4K · long edge 4096 px</option><option value="shirt">T-shirt · 4500 × 5400 px</option></select></label><div><small>Output</small><strong>PNG · 300 DPI</strong></div><div><small>Method</small><strong>Aspect ratio preserved</strong></div></div>
    <label className="pod-upload"><strong>Add artwork files</strong><span>PNG / JPG / WebP · up to 40 MB each · max {MAX_FILES} files</span><input aria-label="Select artwork files" type="file" accept=".png,.jpg,.jpeg,.webp" multiple disabled={busy||!canRun||items.length>=MAX_FILES} onChange={onFiles}/></label>
    {section!=="upscale"&&<p className="pod-notice">Only artwork with real transparency is accepted. An opaque shirt photo must be extracted first. Verify the artwork and instructions visually before approving any file.</p>}
    {message&&<p role="status" className="pod-notice">{message}</p>}
    <div className="pod-actions"><button className="pod-primary" type="button" disabled={!canRun||busy||!items.some(x=>x.status==="pending"||x.status==="error")||(orders&&!validOrderId)} onClick={run}>{busy?"Processing…":"Run all / retry errors"}</button><button type="button" disabled={!busy} onClick={()=>{stop.current=true;setMessage("Stopping after the current file…");}}>Stop</button>{orders&&<button type="button" disabled={!canRun||!ready||busy} onClick={manifest}>Export reviewed manifest</button>}<span role="status">{done.length} / {items.length} processed{orders?" · "+approved.length+" reviewed":""}</span></div>
    {items.length>0&&<div className="pod-table-wrap"><table className="pod-table"><thead><tr><th>Artwork</th>{orders&&<th>Print position</th>}<th>Output / QA</th><th>Status</th><th>Actions</th></tr></thead><tbody>
      {items.map(item=><tr key={item.id}><td><div className="pod-file">{item.preview&&<a href={item.preview} target="_blank" rel="noopener noreferrer" aria-label={"Open output preview for "+item.file.name}><img src={item.preview} alt="Processed artwork"/></a>}<span>{item.file.name}<small>{Math.round(item.file.size/1024)} KB</small></span></div></td>
        {orders&&<td><select aria-label={"Print position for "+item.file.name} disabled={busy||!canRun} value={item.side} onChange={e=>change(item.id,{side:e.target.value as Position,approved:false})}>{POSITIONS.map(s=><option key={s}>{s}</option>)}</select></td>}
        <td>{item.result?<><strong>{item.result.width} × {item.result.height}</strong><small>300 DPI · {item.result.sourceTransparent?"Source has transparent pixels":"Opaque source"}</small><small>{item.result.sourceWidth} × {item.result.sourceHeight} → {item.result.scale.toFixed(2)}× raster scale</small></>:<small>{item.error||"Not processed"}</small>}</td>
        <td><span className={"pod-status pod-status-"+item.status}>{item.status}</span>{orders&&item.result&&<label className="pod-review"><input type="checkbox" disabled={!canRun||busy} checked={item.approved} onChange={e=>change(item.id,{approved:e.target.checked})}/> Reviewed visually</label>}</td>
        <td><div className="pod-actions"><button type="button" disabled={!canRun||!item.result||(orders&&(!item.approved||!validOrderId))} onClick={()=>item.result&&downloadBlob(item.result.blob,filename(item))}>Download PNG</button><button type="button" disabled={busy||!canRun} onClick={()=>remove(item)}>Remove</button></div></td></tr>)}
    </tbody></table></div>}
    {!items.length&&<div className="pod-empty">No artwork selected.</div>}
  </section>;
}
const manual:Partial<Record<PodSection,{title:string;text:string}>>={
  extract:{title:"Artwork extraction",text:"Use the existing POD Automation source → master workflow for garment-photo extraction. This CAM page has not connected the extraction worker yet."},
  restore:{title:"AI Detail Reconstruction",text:"The existing POD Automation tool supports reviewed ROI and four-tile restoration. No generative restoration is run from this page yet."},
  personalization:{title:"Personalized orders",text:"Record personalization instructions in Orders. Edit the artwork in your existing editor, then upload the corrected transparent design. An automated personalization editor is not connected."},
  library:{title:"Approved master library",text:"Tenant-scoped persistent artwork storage and deduplication are not connected in this release. Keep reviewed print masters in your authorized storage."},
  configuration:{title:"Engine configuration",text:"Browser raster processing is available. The authenticated Windows POD worker, Real-ESRGAN GPU inference, shared order storage and automated provider fallback are not connected."},
};
export function PodProductionPage({permissions}:{permissions:readonly string[]}) {
  const section=podSectionForPath(window.location.pathname);
  const current=POD_SECTIONS.find(s=>s.id===section);
  const canRun=permissions.includes("pod_production.run");
  return <main className="pod-production-page">
    <WorkspacePageHeader route="pod-production" title={current?.label??"POD Production"} description={current?.description??"Unknown production section."}/>
    <nav className="pod-page-tabs" aria-label="POD Production tools">{POD_SECTIONS.map(s=><a key={s.id} href={podHref(s.id)} className={s.id===section?"active":undefined} aria-current={s.id===section?"page":undefined}>{s.label}</a>)}</nav>
    {section==="orders"||section==="upscale"||section==="print-ready"?<BatchTool key={section} section={section} canRun={canRun}/>:section==="overview"?<section className="pod-panel"><h2>Production tools</h2><p className="pod-notice">V1 · Local raster production. AI worker and persistent order sync are not connected.</p><div className="pod-grid">{POD_SECTIONS.filter(s=>s.id!=="overview").map(s=><a className="pod-tool-card" key={s.id} href={podHref(s.id)}><strong>{s.label}</strong><span>{s.description}</span><small>{["orders","upscale","print-ready"].includes(s.id)?"Available locally":"Workflow / integration pending"}</small></a>)}</div></section>:section&&manual[section]?<section className="pod-panel"><h2>{manual[section]!.title}</h2><p className="pod-notice">{manual[section]!.text}</p><div className="pod-actions"><a href={podHref("orders")}>Go to Orders</a><a href={podHref("upscale")}>Go to Upscale 4K</a></div></section>:<section className="pod-panel"><p>Unknown POD Production section.</p><a href={podHref("orders")}>Go to Orders</a></section>}
  </main>;
}
