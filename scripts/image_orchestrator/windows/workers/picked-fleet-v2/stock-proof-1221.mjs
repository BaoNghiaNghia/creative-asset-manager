// Independent forward mapping from the measured ink rectangle to the final decoded PNG.
import {PNG} from './codec42/pngjs/lib/png.js';
import {sha,must} from '../../../CAM-Codex-CLI/binding.mjs';
import {base,layout,pins,version} from './stock-main-1221.mjs';
export function inspect(t,shade,raw,bytes){
 const bg=base(shade),a=PNG.sync.read(bytes);
 must(a.width===2000&&a.height===2000,'wrong_dimensions');
 const neck=pic=>sha(pic.data.subarray(0,400*2000*4));
 must(neck(bg)===neck(a),'collar_changed');
 const {art,rect,box}=layout(t,shade,raw);
 const [l,u,w,h]=rect,[x0,y0,W,H]=box,scale=255*w*h;
 const sums=new Float64Array(W*H*4);
 let pixels=0,total=0;
 for(let j=0;j<art.height;j++)for(let i=0;i<art.width;i++){
  const p=4*(j*art.width+i);
  const opacity=art.data[p+3];if(!opacity)continue;
  if(i<l||i>=l+w||j<u||j>=u+h){
   // Outside the measured footprint only low-opacity residue may be skipped.
   must(opacity<=85,'strong_ink_cut_off');
   continue;
  }
  const x=(i-l)*W,y=(j-u)*H;
  must(x>=0&&x+W<=W*w&&y>=0&&y+H<=H*h,'ink_cut_off');
  pixels++;total+=opacity;
  for(let dy=Math.floor(y/h);dy<=Math.floor((y+H-1)/h);dy++){
   for(let dx=Math.floor(x/w);dx<=Math.floor((x+W-1)/w);dx++){
    const k=(dy*W+dx)*4;
    const n=(W-Math.max(0,dx*w-x)-Math.max(0,x+W-(dx+1)*w))*
            (H-Math.max(0,dy*h-y)-Math.max(0,y+H-(dy+1)*h))*opacity;
    for(let c=0;c<3;c++)sums[k+c]+=art.data[p+c]*n;
    sums[k+3]+=n;
   }
  }
 }
 let sum=0,changed=0,solid=0;
 for(let v=0;v<2000;v++)for(let i=0;i<2000;i++){
  const p=4*(v*2000+i),inBox=i>=x0&&i<x0+W&&v>=y0&&v<y0+H;
  const k=4*((v-y0)*W+i-x0),alpha=inBox?sums[k+3]:0;
  sum+=alpha;
  if(alpha===scale)solid++;
  must(a.data[p+3]===255,'bad_alpha');
  let diff=false;
  for(let c=0;c<3;c++){
   const ground=bg.data[p+c],actual=a.data[p+c];
   const expected=alpha?Math.floor((2*(sums[k+c]+ground*(scale-alpha))+scale)/(scale*2)):ground;
   if(expected!==actual)throw new Error('pixel_mismatch');
   if(actual!==ground)diff=true;
  }
  if(diff)changed++;
 }
 must(sum===total*W*H&&changed>250,'empty_or_incomplete');
 return {renderer:version,listing:t.listing,pack:t.pack,design:sha(raw),placement:t.placement,slot:1,
  shade,stock:pins[shade],neckPixels:neck(a),master:[art.width,art.height],rect,box,
  pixels,changed,solid,differences:0,sha256:sha(bytes)};
}
