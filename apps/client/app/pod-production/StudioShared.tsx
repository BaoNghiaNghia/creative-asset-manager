import { useEffect, useRef, useState, type ClipboardEvent, type DragEvent, type ReactNode } from "react";
import { POD_SECTIONS, type PodSection } from "./navigation";
import { MAX_FILES, validateInput } from "./printPng";

export function StudioIcon({section, size=20}:{section:PodSection;size?:number}) {
  const icon=POD_SECTIONS.find(s=>s.id===section)?.icon;
  return <svg aria-hidden="true" width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.65" strokeLinecap="round" strokeLinejoin="round"><path d={icon}/></svg>;
}
export function FilePreview({file, resultUrl, label}:{file:File;resultUrl?:string;label?:string}) {
  const [url,setUrl]=useState("");
  useEffect(()=>{
    const next=URL.createObjectURL(file);
    setUrl(next);
    return ()=>URL.revokeObjectURL(next);
  },[file]);
  return <div className="pod-preview" aria-label={label||file.name}>{(resultUrl||url)?<img src={resultUrl||url} alt={label||file.name} loading="lazy"/>:<span>Image preview</span>}</div>;
}
export function ArtworkDrop({disabled,count,onFiles}:{disabled:boolean;count:number;onFiles:(files:File[])=>void}) {
  const ref=useRef<HTMLInputElement>(null);
  const [over,setOver]=useState(false);
  function drop(e:DragEvent<HTMLDivElement>){
    e.preventDefault();setOver(false);
    if(!disabled)onFiles(Array.from(e.dataTransfer.files));
  }
  function paste(e:ClipboardEvent<HTMLDivElement>){
    if(disabled)return;
    const files=Array.from(e.clipboardData.files).map((f,i)=>{
      if(/\.(png|jpe?g|webp)$/i.test(f.name))return f;
      const ext=({"image/png":"png","image/jpeg":"jpg","image/webp":"webp"} as Record<string,string>)[f.type];
      return ext?new File([f],"clipboard-"+(i+1)+"."+ext,{type:f.type}):f;
    });
    if(files.length){e.preventDefault();onFiles(files);}
  }
  return <div className={"pod-drop"+(over?" is-dragging":"")} tabIndex={disabled?-1:0}
    aria-label="Artwork drop zone" onDragOver={e=>{e.preventDefault();if(!disabled)setOver(true);}} onDragLeave={()=>setOver(false)} onDrop={drop} onPaste={paste}>
    <span className="pod-drop-icon"><StudioIcon section="extract" size={25}/></span>
    <strong>Drop images here</strong><span>Drag &amp; drop or paste an image here</span>
    <button className="pod-button" type="button" disabled={disabled} onClick={()=>ref.current?.click()}>Browse files</button>
    <input ref={ref} className="pod-visually-hidden" type="file" aria-label="Select artwork files" accept=".png,.jpg,.jpeg,.webp" multiple disabled={disabled} onChange={e=>{onFiles(Array.from(e.currentTarget.files??[]));e.currentTarget.value="";}}/>
    <small>PNG, JPG, WebP · 40 MB each · {count}/{MAX_FILES} files</small>
  </div>;
}
export function validateBatch(files:File[], existing:number) {
  const accepted:File[]=[], rejected:string[]=[];
  for(const file of files){
    try{validateInput(file);accepted.push(file);}
    catch(e){rejected.push(file.name+": "+(e instanceof Error?e.message:"Invalid file"));}
  }
  const slots=Math.max(0,MAX_FILES-existing);
  if(accepted.length>slots)rejected.push("Maximum "+MAX_FILES+" files in one batch.");
  return {files:accepted.slice(0,slots),message:rejected.join(" | ")};
}
export function StudioLayout({input, results}:{input:ReactNode;results:ReactNode}) {
  return <div className="pod-studio-layout"><aside className="pod-studio-input">{input}</aside><section className="pod-studio-results">{results}</section></div>;
}
export function StudioEmpty({section,title,text,children}:{section:PodSection;title:string;text:string;children?:ReactNode}) {
  return <div className="pod-studio-empty"><span className="pod-empty-icon"><StudioIcon section={section} size={31}/></span><h3>{title}</h3><p>{text}</p>{children}</div>;
}
export function StudioHeading({title,description,children}:{title:string;description:string;children?:ReactNode}) {
  return <div className="pod-studio-heading"><div><h2>{title}</h2><p>{description}</p></div>{children}</div>;
}
