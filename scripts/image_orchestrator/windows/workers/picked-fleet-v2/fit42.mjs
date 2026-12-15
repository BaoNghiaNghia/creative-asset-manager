import assert from 'node:assert/strict';
import {PNG} from './codec42/pngjs/lib/png.js';
import decode from './codec42/jpeg-js/lib/decoder.js';
import {sha,sample} from './main42.mjs';
export const scenes={
 '4565347042':{index:8,source:'source8.jpg',base:'b175fd67aa0cc0f29238122298698e909fabbce43e24dfcc7532a40cc4953d22',
  crop:[163,101,958],center:641,top:487,width:254,light:67,drift:-3,tilt:.009},
 '1871727014':{index:9,source:'source9cam.jpg',base:'f5fb3d3d5879043664f64b23c6b312324795f8203827b7a91b5e13ff1deafe2c',
  crop:[142,118,978],center:630,top:549,width:236,light:72,drift:1,tilt:-.006}
};

export function renderFit(listing,ink,raw,layout=Object.hasOwn(scenes,listing)?scenes[listing]:undefined){
 assert(layout&&sha(raw)===layout.base,'unreviewed_blank');
 const art=PNG.sync.read(ink),base=decode(raw,{useTArray:true,maxResolutionInMP:5});
 const [x0,y0,side]=layout.crop;
 assert(x0>=6&&y0>=6&&x0+side<base.width-6&&y0+side<base.height-6&&side>200&&layout.width>0,'crop_outside_base');
const size=2000,step=side/size;
const output=new PNG({width:size,height:size});
const clip=value=>Math.max(0,Math.min(255,Math.round(value)));
const height=layout.width*art.height/art.width;
const scale=art.width/layout.width;
const level=(x,y)=>base.data[4*(y*base.width+x)+1];
function cubic(a,b,c,d,t){
 return b+.5*t*(c-a+t*(2*a-5*b+4*c-d+t*(3*(b-c)+d-a)));
}
function channel(p,c,t){
 const a=p+c,d=base.data;
 return cubic(d[a-4],d[a],d[a+4],d[a+8],t);
}
const row=base.width*4;
let stamps=0;
for(let y=0;y<size;y++){
 const Y=y0+(y+.5)*step-.5,iy=Math.floor(Y),dy=Y-iy;
 for(let x=0;x<size;x++){
  const X=x0+(x+.5)*step-.5,ix=Math.floor(X),dx=X-ix;
  const p=iy*row+ix*4,o=4*(y*size+x);
  for(let c=0;c<3;c++){
   output.data[o+c]=clip(cubic(channel(p-row,c,dx),channel(p,c,dx),channel(p+row,c,dx),channel(p+row*2,c,dx),dy));
  }
  output.data[o+3]=255;
  const progress=(Y-layout.top)/height;
  const across=X-layout.center-layout.drift*progress;
  if(progress<-.05||progress>1.05||Math.abs(across)>layout.width*.53)continue;
  // Use the local cotton light field for a shallow bend and the ink shading.
  let fabric=0;
  for(let v=-4;v<=4;v+=2)for(let u=-4;u<=4;u+=2)fabric+=level(ix+u,iy+v);
  fabric/=25;
  const shade=Math.max(-.4,Math.min(.4,(fabric-layout.light)/layout.light));
  const edge=across/(layout.width*.5);
  const u=(across*(1+.018*edge*edge)+layout.width*.5+shade*edge*4)*scale;
  const v=(Y-layout.top+2.5*edge*edge-layout.tilt*across+shade*3)*scale;
  if(u<0||v<0||u>=art.width||v>=art.height)continue;
  const ink=sample(art,u,v,step*scale,step*scale);
  if(!ink)continue;
  const texture=(output.data[o+1]-fabric)*.8;
  const intensity=Math.min(1.02,.925+shade*.59);
  for(let c=0;c<3;c++){
   const color=clip(ink.rgb[c]*intensity+texture);
   output.data[o+c]=clip(output.data[o+c]*(1-ink.coverage)+color*ink.coverage);
  }
  stamps++;
 }
}
assert(stamps>10000,'missing_ink');
const file=PNG.sync.write(output);
return {data:file,stamps};
}
