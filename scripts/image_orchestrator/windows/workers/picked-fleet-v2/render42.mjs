import {readFileSync,existsSync} from 'node:fs';
import assert from 'node:assert/strict';
import {PNG} from './codec42/pngjs/lib/png.js';
import {renderMain,sha,layouts} from './main42.mjs';
import {renderFit,scenes} from './fit42.mjs';
import {checks,edition,packageSha,supplier} from './cam-plan.source-v4-2.mjs';
const here=name=>new URL('./'+name,import.meta.url);
const cases=[
  {
    "listing": "4565347042",
    "pack": "sp-71f0296914fbc435c3428b762869c1c25b11ba60",
    "worker": "01",
    "source": "d66ca210c8aec821da6ffd6a413f56b4d437511d8526e23853afd85870e82a2e",
    "design": "84f8da8be7bb1ab80ba0465836e18984c94fff887336555144ce6c4cad1365f1",
    "box": [
      0.358,
      0.261,
      0.677,
      0.596
    ],
    "main": "44cafef1b4b2a59d125b7e81cbb1bec49d299fb94419cc3fb3382a6e9793cf8c",
    "fit": "36ac61afaff35a787f95e8fc20c40a068211191445f9161d6acbac12b7d36201"
  },
  {
    "listing": "1871727014",
    "pack": "sp-d1c65519a12a24375f2b394ebe851db3f8afa336",
    "worker": "03",
    "source": "88e5d2db69b8060b3fa90ce9b29ac55a70e875d4c8057682221a511161c86469",
    "design": "1683f63f2e9736a506a177a68fc3989f777be28d6e30026a6454bde45f7b30cc",
    "box": [
      0.288,
      0.308,
      0.668,
      0.812
    ],
    "main": "1e8a4c43d8feb1817615e899887ce2f2981b8b3704528196ed31525fd31cbf46",
    "fit": "b948c71721c190d449178993f7abba9a74e3fb6fd219cc2b6492550666e2703a"
  }
];
export const byWorker=n=>cases.find(x=>x.worker===n);
export function candidate(t,p){
 const v=cases.find(x=>x.listing===t.listing);
 if(!v||![1,4].includes(t.slot))return null;
 assert(v.design===t.design&&v.source===t.source&&v.pack===t.pack&&t.placement==='front'&&p.view?.region==='front_center'
  &&JSON.stringify(p.view.box)===JSON.stringify(v.box)&&p.base_color==='Moss'&&p.main_presentation==='open_flatlay','recheck_composite_inputs');
 return v;
}
export function rgba(bytes){
 const x=PNG.sync.read(bytes);
 assert.equal(x.width,2000);assert.equal(x.height,2000);return sha(x.data);
}
export function compose(t,p,refs){
 const v=candidate(t,p);
 assert(v,'missing_layout');
 const scope=t.slot===1?[v.design,v.source,supplier.blank,supplier.neck]:[v.design,t.main_pass,v.source];
 assert.deepEqual(refs.map(sha),scope,'wrong_references');
 let data;
 if(t.slot===1)({data}=renderMain(t.listing,refs));
 else{
  assert(t.main_pass&&t.main_pass===t.references[1]&&rgba(refs[1])===v.main,'main_not_reviewed');
  const scene=scenes[t.listing],file=here('wear'+scene.index+'.jpg');
  assert(existsSync(file),'wearer_template_unavailable');
  ({data}=renderFit(t.listing,refs[0],readFileSync(file)));
 }
 const pixels=rgba(data);
 // Reviewed pixels are the identity. Different zlib releases may encode identical pixels differently.
 assert.equal(pixels,t.slot===1?v.main:v.fit,'changed_visual_output');
 return {data,evidence:{renderer:'C1717_COMPOSITE_V1',listing:t.listing,pack:t.pack,slot:t.slot,source:t.source,design:t.design,
  edition,packageSha,checks,inputs:scope,pixels,sha256:sha(data),width:2000,height:2000,visual:'reviewed_pixel_match'}};
}
