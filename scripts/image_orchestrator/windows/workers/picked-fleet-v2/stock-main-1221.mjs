// C1717 front. The supplier pixels are the garment; the separated RGBA master is the only ink.
import {fileURLToPath} from 'node:url';
import {PNG} from './codec42/pngjs/lib/png.js';
import {sha,must} from '../../../CAM-Codex-CLI/binding.mjs';
import {strictRead} from '../rc-sync-v1/core.mjs';
import {visibleInkRect} from './ink-bounds.mjs';
export const version='C1717_STOCK_INK_2';
export const pins=Object.freeze({
 "Moss": "0f77af113ae0baaa2d82841e85a61238e27183cd8e7e3a0582c03b8658ef3a00",
 "Blue Jean": "7aa01ba7abbb21bab3419048c44af1cb786e9b426fd9a098055cf2af9a26cb66",
 "Brick": "6116b7053baad97b7ad94015f607ccf5298a39f9db15617307dccd63d13d094f",
 "Bay": "16145ea841d3dc67b0aa45d3e608b31182ab25b9ba2f507b9bb118587a9163c6",
 "Pepper": "c0c6ac169acb1953a6063770fd5c05df6300ede0ceec44ff774132ecdab7619b",
 "Grey": "6d692af185f7a599072941ef4aeb2639f4e16639027ce7ae188c394d00ffe481",
 "Ivory": "12ac55515deb84b1e25fd3d1716cbf0c9c3cacb0205c1e6e6d414484dd8b3f8d",
 "Sandstone": "7991355a0b6e91816160698a4f6fb1815bafd1d22289b7892f0411b07f33a3e6"
});
export function photo(shade){
 must(Object.hasOwn(pins,shade),'unverified_stock');
 const stock=pins[shade],iv=shade==='Ivory';
 const name=iv?'picked-proof-v5/ivory-'+stock+'.png':'ten-resolution-1217/stock/1717_'+shade.replaceAll(' ','_')+'_Front.png';
 return strictRead(fileURLToPath(new URL('./'+name,import.meta.url)),stock);
}
export function base(shade){
 const iv=shade==='Ivory',f=PNG.sync.read(photo(shade));
 must(iv?f.width===1888&&f.height===1843:f.width===2000&&f.height===2500,'photo_size');
 const o=new PNG({width:2000,height:2000});o.data.fill(255);
 const ox=iv?56:0,oy=iv?78:-250;
 for(let y=Math.max(0,-oy);y<Math.min(f.height,2000-oy);y++){
  for(let x=0;x<f.width;x++){
   const s=4*(y*f.width+x),p=4*((y+oy)*2000+x+ox),a=f.data[s+3];
   for(let i=0;i<3;i++)o.data[p+i]=Math.round(255-(255-f.data[s+i])*a/255);
  }
 }
 return o;
}
function legacyInkBounds(a){
 let l=a.width,r=-1,t=a.height,b=-1,anyTransparent=false;
 for(let y=0;y<a.height;y++)for(let x=0;x<a.width;x++){
  if(a.data[4*(y*a.width+x)+3]===0){anyTransparent=true;continue}
  l=Math.min(l,x);r=Math.max(r,x);t=Math.min(t,y);b=Math.max(b,y);
 }
 must(anyTransparent&&r>l&&b>t,'no_transparent_ink');
 return [l,t,r-l+1,b-t+1];
}
function placement(bounds,shade,pos){
 const [,,w,h]=bounds;
 must(['front','left_chest','right_chest'].includes(pos),'front_only');
 const full=pos==='front';
 // One proportional reduction to 80% of the standard print area, never enlarge the source.
 const scale=Math.min(1,0.8*Math.min((full?875:320)/w,(full?1125:360)/h));
 const width=Math.round(w*scale),height=Math.round(h*scale);
 const x=Math.round((full?1000:pos==='left_chest'?1260:740)-width/2);
 const y=Math.max(shade==='Ivory'?435:416,Math.round((full?790:626)-height/2));
 must(width>12&&height>12&&x>=480&&x+width<=1520&&y+height<=1650,'print_geometry');
 return [x,y,width,height];
}
export function layout(t,shade,raw){
 must(t.slot===1&&t.design===sha(raw)&&t.design!==t.source&&raw.length<=8000000,'design_identity');
 must(raw.readUInt32BE(0)===0x89504e47&&raw.readUInt32BE(16)*raw.readUInt32BE(20)<=12000000,'ink_size');
 const art=PNG.sync.read(raw);
 // An already approved Main still controls the guide for its remaining photos.
 const legacy=t.main_pass&&t.main_anchor?.stock&&t.main_anchor.stock_renderer!==version;
 const rect=legacy?legacyInkBounds(art):visibleInkRect(art);
 return {art,rect,box:placement(rect,shade,t.placement)};
}
export function render(t,shade,raw){
 const {art,rect,box}=layout(t,shade,raw);
 const [l,u,w,h]=rect,[x0,y0,W,H]=box;
 const o=base(shade);
 // Integer area integration of each source pixel, in premultiplied alpha. No sharpening,
 // tinting, invented detail, second resize or dependence on a previous generated shirt.
 const denom=255*w*h;
 for(let y=0;y<H;y++)for(let x=0;x<W;x++){
  const x1=x*w,x2=x1+w,y1=y*h,y2=y1+h;
  let a=0,r=0,g=0,b=0;
  for(let v=Math.floor(y1/H);v*H<y2;v++){
   const dy=Math.min(y2,(v+1)*H)-Math.max(y1,v*H);
   for(let i=Math.floor(x1/W);i*W<x2;i++){
    const p=4*((v+u)*art.width+i+l);
    const alpha=(Math.min(x2,(i+1)*W)-Math.max(x1,i*W))*dy*art.data[p+3];
    a+=alpha;r+=alpha*art.data[p];g+=alpha*art.data[p+1];b+=alpha*art.data[p+2];
   }
  }
  const dest=4*((y+y0)*2000+x+x0);
  o.data[dest]=Math.round((r+(denom-a)*o.data[dest])/denom);
  o.data[dest+1]=Math.round((g+(denom-a)*o.data[dest+1])/denom);
  o.data[dest+2]=Math.round((b+(denom-a)*o.data[dest+2])/denom);
 }
 return PNG.sync.write(o);
}
