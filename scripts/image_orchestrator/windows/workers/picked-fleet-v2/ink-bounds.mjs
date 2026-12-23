// Half-open native pixel bounds. Keep in sync with app/common/utils/ink_bounds.py.
// All thresholds apply to geometry only. Rendering reads unmodified RGBA pixels.
export function visibleInkRect({width:w,height:h,data}) {
  if (!Number.isInteger(w) || !Number.isInteger(h) || w<1 || h<1 ||
      w*h>12000000 || data.length!==4*w*h) throw Error('ink_size');
  let peak=0,min=255;
  for(let i=3;i<data.length;i+=4){
    peak=Math.max(peak,data[i]);min=Math.min(min,data[i]);
  }
  if(min!==0||!peak)throw Error('no_transparent_ink');
  const floor=Math.ceil(peak/32);
  const core=[w,h,0,0],bounds=[w,h,0,0];
  const projection=[new Uint8Array(w),new Uint8Array(h)];
  const include=(b,x,y)=>{
    b[0]=Math.min(b[0],x);b[1]=Math.min(b[1],y);
    b[2]=Math.max(b[2],x+1);b[3]=Math.max(b[3],y+1);
  };
  const opacity=(x,y)=>data[4*(y*w+x)+3];
  let total=0;
  for(let y=0;y<h;y++)for(let x=0;x<w;x++){
    const v=opacity(x,y);
    if(v<floor)continue;
    include(bounds,x,y);
    if(v>peak/3)include(core,x,y);
    total+=v;
    projection[0][x]=projection[1][y]=1;
  }
  const span=Math.max(core[2]-core[0],core[3]-core[1]);
  const gap=Math.max(8,Math.floor(span/12));
  for(const side of [0,2,1,3]){
    const step=side<2?-1:1,project=projection[side%2];
    let edge=core[side];
    for(let i=edge;i!==bounds[side];i+=step){
      if(!project[step>0?i:i-1])continue;
      if(Math.abs(i-edge)>=gap)break;
      edge=i+step;
    }
    if(edge===bounds[side])continue;
    const strip=[0,0,w,h],tail=[w,h,0,0];
    strip[(side+2)%4]=edge;
    let mass=0;
    for(let y=strip[1];y<strip[3];y++)for(let x=strip[0];x<strip[2];x++){
      const v=opacity(x,y);
      if(v>=floor){include(tail,x,y);mass+=v}
    }
    if(mass && Math.max(tail[2]-tail[0],tail[3]-tail[1])*12<=span && mass*500<=total)
      bounds[side]=edge;
  }
  const [l,t,r,b]=bounds,box=[w,h,0,0];
  for(let y=Math.max(0,t-2);y<Math.min(h,b+2);y++)
    for(let x=Math.max(0,l-2);x<Math.min(w,r+2);x++)
      if(opacity(x,y)>=Math.min(floor,3))include(box,x,y);
  const width=box[2]-box[0],height=box[3]-box[1];
  if(width<2||height<2)throw Error('no_transparent_ink');
  return [box[0],box[1],width,height];
}
