// No external upload, model inference, or invented detail. Canvas raster output.
export type PrintPreset = "4k" | "shirt";
export const PRINT_DPI = 300;
export const MAX_INPUT_BYTES = 40 * 1024 * 1024;
export const MAX_INPUT_PIXELS = 32_000_000;
export const MAX_FILES = 20;
const signature = [137,80,78,71,13,10,26,10];
const encoder = new TextEncoder();
const decoder = new TextDecoder();

export function printGeometry(width: number, height: number, preset: PrintPreset) {
  if (!Number.isInteger(width) || !Number.isInteger(height) || width <= 0 || height <= 0) throw new Error("Invalid source dimensions.");
  const scale = preset === "4k" ? 4096 / Math.max(width,height) : Math.min(4500 / width, 5400 / height);
  const artWidth = Math.max(1, Math.round(width * scale));
  const artHeight = Math.max(1, Math.round(height * scale));
  const outWidth = preset === "4k" ? artWidth : 4500;
  const outHeight = preset === "4k" ? artHeight : 5400;
  return { width: outWidth, height: outHeight, artWidth, artHeight,
    x: Math.floor((outWidth-artWidth)/2), y: Math.floor((outHeight-artHeight)/2), scale };
}
export function crc32(bytes: Uint8Array): number {
  let crc = 0xffffffff;
  for (const byte of bytes) {
    crc ^= byte;
    for (let bit = 0; bit < 8; bit++) crc = (crc >>> 1) ^ ((crc & 1) ? 0xedb88320 : 0);
  }
  return (crc ^ 0xffffffff) >>> 0;
}
function makeChunk(type: string, data: Uint8Array): Uint8Array {
  const result = new Uint8Array(data.length+12);
  const view = new DataView(result.buffer);
  view.setUint32(0,data.length);
  result.set(encoder.encode(type),4); result.set(data,8);
  view.setUint32(data.length+8,crc32(result.subarray(4,data.length+8)));
  return result;
}
export function pngWithDpi(bytes: Uint8Array, dpi=PRINT_DPI): Uint8Array {
  if (!Number.isFinite(dpi) || dpi <= 0 || dpi > 10000) throw new Error("Invalid DPI.");
  if (!signature.every((v,i)=>bytes[i]===v)) throw new Error("Expected PNG output.");
  const view = new DataView(bytes.buffer,bytes.byteOffset,bytes.byteLength);
  const chunks: Uint8Array[] = [bytes.subarray(0,8)];
  const data = new Uint8Array(9);
  const phys = new DataView(data.buffer);
  const ppm = Math.round(dpi / 0.0254);
  phys.setUint32(0,ppm); phys.setUint32(4,ppm); data[8]=1;
  let offset=8, header=false, ended=false;
  while (offset+12 <= bytes.length) {
    const length=view.getUint32(offset);
    const end=offset+12+length;
    if (end>bytes.length) throw new Error("Truncated PNG chunk.");
    const type=decoder.decode(bytes.subarray(offset+4,offset+8));
    if (!header && (type !== "IHDR" || length !== 13)) throw new Error("Invalid PNG header.");
    if (type !== "pHYs") chunks.push(bytes.subarray(offset,end));
    if (type === "IHDR") {
      if (header) throw new Error("Duplicate PNG header.");
      header=true; chunks.push(makeChunk("pHYs",data));
    }
    offset=end;
    if (type === "IEND") { ended=true; break; }
  }
  if (!ended || offset !== bytes.length) throw new Error("Invalid PNG ending.");
  const out=new Uint8Array(chunks.reduce((sum,c)=>sum+c.length,0));
  let index=0; for(const c of chunks){out.set(c,index);index+=c.length;}
  return out;
}

export type PrintResult = {
  blob: Blob; filename: string; width: number; height: number;
  sourceWidth: number; sourceHeight: number; sourceTransparent: boolean; scale: number;
};
export function validateInput(file: Pick<File,"name"|"size"|"type">): void {
  if (!file.size || file.size > MAX_INPUT_BYTES) throw new Error("Use a nonempty image up to 40 MB.");
  if (!/\.(png|jpe?g|webp)$/i.test(file.name) || (file.type && !/^image\/(png|jpeg|webp)$/.test(file.type))) {
    throw new Error("Supported inputs: PNG, JPG, WebP.");
  }
}
function canvas(w: number,h: number) {
  const c=document.createElement("canvas"); c.width=w; c.height=h;
  const ctx=c.getContext("2d",{alpha:true,willReadFrequently:true});
  if (!ctx) throw new Error("Canvas is unavailable.");
  return {c,ctx};
}
function scanAlpha(ctx: CanvasRenderingContext2D,w: number,h: number) {
  let transparent=false, visible=false;
  for (let y=0;y<h;y+=128) {
    const pixels=ctx.getImageData(0,y,w,Math.min(128,h-y)).data;
    for(let i=3;i<pixels.length;i+=4){
      if(pixels[i]===0) transparent=true;
      if(pixels[i]>0) visible=true;
      if(transparent && visible) return {transparent,visible};
    }
  }
  return {transparent,visible};
}
export function safeFilePart(s:string):string {
  return s.trim().replace(/[^a-zA-Z0-9._-]+/g,"_").replace(/^\.+/,"").slice(0,80) || "artwork";
}
export async function makePrintPng(file: File,preset: PrintPreset, requireAlpha: boolean): Promise<PrintResult> {
  validateInput(file);
  const bitmap=await createImageBitmap(file);
  let source:HTMLCanvasElement|undefined, output:HTMLCanvasElement|undefined;
  try {
    const sw=bitmap.width,sh=bitmap.height;
    if(sw*sh>MAX_INPUT_PIXELS || Math.max(sw,sh)>12000) throw new Error("Source exceeds 32 megapixels or 12000 px on one edge.");
    const src=canvas(sw,sh); source=src.c;
    src.ctx.drawImage(bitmap,0,0);
    const alpha=scanAlpha(src.ctx,sw,sh);
    if(!alpha.visible) throw new Error("Source is entirely transparent.");
    if(requireAlpha && !alpha.transparent) throw new Error("No transparent source pixels. Extract the artwork first; do not print the garment photo.");
    const g=printGeometry(sw,sh,preset);
    const dst=canvas(g.width,g.height); output=dst.c;
    dst.ctx.imageSmoothingEnabled=true;dst.ctx.imageSmoothingQuality="high";
    dst.ctx.drawImage(source,g.x,g.y,g.artWidth,g.artHeight);
    const raw=await new Promise<Blob>((resolve,reject)=>dst.c.toBlob(b=>b?resolve(b):reject(new Error("PNG export failed.")),"image/png"));
    const bytes=pngWithDpi(new Uint8Array(await raw.arrayBuffer()));
    const filename=safeFilePart(file.name.replace(/\.[^.]+$/,""))+"_"+g.width+"x"+g.height+"_300dpi.png";
    return {blob:new Blob([bytes],{type:"image/png"}),filename,width:g.width,height:g.height,sourceWidth:sw,sourceHeight:sh,sourceTransparent:alpha.transparent,scale:g.scale};
  } finally { bitmap.close(); if(source){source.width=source.height=0;} if(output){output.width=output.height=0;} }
}
export function downloadBlob(blob:Blob,name:string):void {
  const url=URL.createObjectURL(blob);
  const a=document.createElement("a");a.href=url;a.download=name;document.body.appendChild(a);a.click();a.remove();
  window.setTimeout(()=>URL.revokeObjectURL(url),30_000);
}
