// C1717 photo renderer. Dispatch supplies the validated visual layout for other designs.
// Each layout is specific to one design, one original view and the manufacturer's photo.
import {createHash} from 'node:crypto';
import {PNG} from './codec42/pngjs/lib/png.js';
import assert from 'node:assert/strict';

export const sha = b => createHash('sha256').update(b).digest('hex');
const photoHash='0f77af113ae0baaa2d82841e85a61238e27183cd8e7e3a0582c03b8658ef3a00';
const neckHash='ba8b4f4abe8bcbd5326a212f0c0abd4440c62b2e97529743719443e5f8bbcbcf';
export const layouts = {
 '4565347042': {
  source:'d66ca210c8aec821da6ffd6a413f56b4d437511d8526e23853afd85870e82a2e',
  ink:'84f8da8be7bb1ab80ba0465836e18984c94fff887336555144ce6c4cad1365f1',
  left:551, top:735, width:900
 },
 '1871727014': {
  source:'88e5d2db69b8060b3fa90ce9b29ac55a70e875d4c8057682221a511161c86469',
  ink:'1683f63f2e9736a506a177a68fc3989f777be28d6e30026a6454bde45f7b30cc',
  left:613, top:890, width:775
 }
};
const square=2000;
const topTrim=250; // Discard empty canvas only. No resampling of the garment.
const clamp=value=>Math.min(255,Math.max(0,Math.round(value)));
function row(image,x,y,w){
 const start=(y*image.width+x)*4;
 return image.data.subarray(start,start+4*w);
}
function checkNeck(image,detail,trim,fromRow){
 assert.equal(detail.width,350);
 assert.equal(detail.height,250);
 for(let y=fromRow;y<detail.height;y++){
  assert(row(image,830,335+y-trim,350).equals(row(detail,0,y,350)), 'manufacturer_neck_mismatch');
 }
}
function photoBase(photo){
 const base=new PNG({width:square,height:square});
 for(let y=0;y<square;y++){
  row(photo,0,y+topTrim,square).copy(base.data,y*square*4);
  for(let x=0;x<square;x++){
   const i=(y*square+x)*4;
   if(base.data[i+3]===255)continue;
   // Keep the real product shadow stored in the manufacturer's alpha channel.
   const a=base.data[i+3]/255;
   const daylight=4-(x*3+y*4)/square;
   const neutral=[247,246,242];
   for(let c=0;c<3;c++)base.data[i+c]=clamp(base.data[i+c]*a+(neutral[c]+daylight)*(1-a));
   base.data[i+3]=255;
  }
 }
 return base;
}
// Integrate premultiplied color across each output pixel. Transparent padding,
// distress holes, detached punctuation and very thin whiskers retain coverage.
export function sample(art,u,v,sx,sy){
 let alpha=0,red=0,green=0,blue=0;
 for(let y=Math.floor(v);y<Math.min(art.height,v+sy);y++){
  const areaY=Math.min(y+1,v+sy)-Math.max(y,v);
  for(let x=Math.floor(u);x<Math.min(art.width,u+sx);x++){
   const areaX=Math.min(x+1,u+sx)-Math.max(x,u);
   const i=4*(y*art.width+x);
   const weight=areaX*areaY*art.data[i+3]/255;
   alpha+=weight;
   red+=weight*art.data[i];
   green+=weight*art.data[i+1];
   blue+=weight*art.data[i+2];
  }
 }
 if(!alpha)return null;
 return {coverage:Math.min(1,alpha/(sx*sy)),rgb:[red/alpha,green/alpha,blue/alpha]};
}

function luminance(p,i){
 return .2126*p[i]+.7152*p[i+1]+.0722*p[i+2];
}
function applyInk(base,photo,art,layout){
 const {left,top,width}=layout;
 const height=Math.round(width*art.height/art.width);
 assert(left>=490 && left+width<=1510 && top>=615 && top+height<=2140,'outside_body_panel');
 const sx=art.width/width,sy=art.height/height;
 let changed=0;
 const ranges=[square,square,-1,-1];
 for(let y=0;y<height;y++){
  for(let x=0;x<width;x++){
   const sampleColor=sample(art,x*sx,y*sy,sx,sy);
   if(!sampleColor)continue;
   const X=left+x,Y=top+y;
   const p=(Y*square+X)*4;
   assert(photo.data[p+3]===255,'ink_outside_fabric');
   const dest=p-topTrim*square*4;
   // Use only the original knit's fine luminance variation. Preserve source colors.
   const stride=4*square;
   const light=luminance(photo.data,p);
   const local=[p-12,p+12,p-3*stride,p+3*stride].reduce((sum,i)=>sum+luminance(photo.data,i),0)/4;
   const weave=Math.max(-9,Math.min(9,(light-local)*.57));
   const a=sampleColor.coverage;
   for(let c=0;c<3;c++){
    const shade=clamp(sampleColor.rgb[c]+weave);
    base.data[dest+c]=clamp(shade*a+base.data[dest+c]*(1-a));
   }
   if(a>.12){
    changed++;
    ranges[0]=Math.min(ranges[0],X);
    ranges[1]=Math.min(ranges[1],Y-topTrim);
    ranges[2]=Math.max(ranges[2],X);
    ranges[3]=Math.max(ranges[3],Y-topTrim);
   }
  }
 }
 assert(changed>0,'empty_print');
 return {changed,ranges};
}

export function renderMain(listing,refs,layout=Object.hasOwn(layouts,listing)?layouts[listing]:undefined){
 assert(layout,'unreviewed_source');
 assert([layout.top,layout.width,layout.left].every(Number.isSafeInteger)&&layout.width>0,'invalid_geometry');
 const expected=[layout.ink,layout.source,photoHash,neckHash];
 assert.deepEqual(refs.map(sha),expected,'wrong_input_or_order');
 const art=PNG.sync.read(refs[0]);
 const photo=PNG.sync.read(refs[2]);
 const neck=PNG.sync.read(refs[3]);
 assert.deepEqual([photo.width,photo.height],[2000,2500]);
 checkNeck(photo,neck,0,0);
 const base=photoBase(photo);
 const ink=applyInk(base,photo,art,layout);
 const data=PNG.sync.write(base);
 const output=PNG.sync.read(data);
 // The first nine rows in the neck reference contain transparent canvas over the collar.
 checkNeck(output,neck,topTrim,9);
 for(let y=0;y<square;y++){
  for(let x=0;x<square;x++){
   const i=4*(y*square+x),p=i+4*topTrim*square;
   if(photo.data[p+3]!==255)continue;
   if(x>=layout.left&&x<layout.left+layout.width&&y>=layout.top-topTrim&&
      y<layout.top-topTrim+Math.round(layout.width*art.height/art.width))continue;
   for(let c=0;c<4;c++)if(output.data[i+c]!==photo.data[p+c])throw Error('garment_changed');
  }
 }
 const evidence={listing,role:1,garment:'C1717',color:'Moss',placement:'front_center',
  refs:expected,sha256:sha(data),size:[output.width,output.height],ink,
  verifiedNeck:[830,94,350,241],neckMismatch:0,visualReview:'pending',sends:0};
 return {data,evidence};
}
