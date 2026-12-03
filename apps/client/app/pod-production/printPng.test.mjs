import { describe, expect, it } from "vitest";
import { PNG } from "pngjs";
import { crc32, pngWithDpi, printGeometry, safeFilePart, validateInput } from "./printPng";
function chunks(bytes) {
  const view=new DataView(bytes.buffer,bytes.byteOffset,bytes.byteLength),out=[];
  for(let i=8;i<bytes.length;){const length=view.getUint32(i);out.push({type:new TextDecoder().decode(bytes.subarray(i+4,i+8)),data:bytes.subarray(i+8,i+8+length),crc:view.getUint32(i+8+length)});i+=length+12;}
  return out;
}
describe("POD print export",()=>{
  it("preserves geometry and centers artwork without stretching",()=>{
    expect(printGeometry(1000,2000,"4k")).toMatchObject({width:2048,height:4096,artWidth:2048,artHeight:4096,x:0,y:0});
    expect(printGeometry(1000,2000,"shirt")).toMatchObject({width:4500,height:5400,artWidth:2700,artHeight:5400,x:900,y:0});
    expect(printGeometry(2000,1000,"shirt")).toMatchObject({width:4500,height:5400,artWidth:4500,artHeight:2250,x:0,y:1575});
    expect(()=>printGeometry(0,100,"4k")).toThrow();
  });
  it("writes exactly one physical-density chunk at 300 DPI with valid CRC and unchanged RGBA pixels",()=>{
    const input=new PNG({width:2,height:2});
    input.data.set([200,10,20,255,1,2,3,0,20,30,40,128,255,255,255,255]);
    const original=PNG.sync.write(input);
    const out=pngWithDpi(pngWithDpi(new Uint8Array(original),72),300);
    const cs=chunks(out),density=cs.filter(c=>c.type==="pHYs");
    expect(density).toHaveLength(1);expect(cs[1].type).toBe("pHYs");
    const v=new DataView(density[0].data.buffer,density[0].data.byteOffset,9);
    expect(v.getUint32(0)).toBe(11811);expect(v.getUint32(4)).toBe(11811);expect(v.getUint8(8)).toBe(1);
    const crcInput=new Uint8Array(13);crcInput.set(new TextEncoder().encode("pHYs"));crcInput.set(density[0].data,4);
    expect(crc32(crcInput)).toBe(density[0].crc);
    const decoded=PNG.sync.read(Buffer.from(out));expect(decoded.width).toBe(2);expect(decoded.height).toBe(2);expect(decoded.data.equals(input.data)).toBe(true);
    expect(()=>pngWithDpi(out.subarray(0,out.length-1))).toThrow();
  });
  it("rejects unsupported and oversized files",()=>{
    expect(()=>validateInput({name:"x.svg",size:500,type:"image/svg+xml"})).toThrow();
    expect(()=>validateInput({name:"x.png",size:50*1024*1024,type:"image/png"})).toThrow();
    expect(()=>validateInput({name:"x.png",size:100,type:"image/png"})).not.toThrow();
    expect(safeFilePart("../order 001")).not.toContain("/");
  });
});
