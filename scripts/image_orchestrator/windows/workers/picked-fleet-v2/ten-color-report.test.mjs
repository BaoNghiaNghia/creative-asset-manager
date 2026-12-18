import {test} from 'node:test';
import assert from 'node:assert/strict';
import {colorSchema,startColors} from './ten-color-report.mjs';
const t={color_schema:colorSchema,slot:1,listing:'1234567890',pack:'sp-'+'a'.repeat(40),
 design:'b'.repeat(64),source:'c'.repeat(64),placement:'front'};
const names=['Ivory','Moss','Bay','Pepper','Grey','Blue Jean','Brick'];
const p={id:t.pack,listing_id:t.listing,design_sha256:t.design,source_sha256:t.source,
 placement:t.placement,ten_plan:{revision:'SKILL_PLAN_C1717_ART_V2',shades:names.map(name=>({name}))}};
const child='sg-'+'e'.repeat(40);
test('send seven original shades on all ten roles',()=>{
 for(let slot=1;slot<=10;slot++){
  const [r]=startColors({...t,slot},child,p).colors;
  assert.equal(r.slot,slot);
  assert.equal(r.child,child);
  assert.deepEqual(r.shades,names);
  assert.match(r.plan_sha,/^[a-f0-9]{64}$/);
 }
});
test('reject cross pack and old shape, finish outstanding grants',()=>{
 for(const bad of [{slot:13},{pack:'other'},{color_schema:'bad'},{source:'other'}])
  assert.throws(()=>startColors({...t,...bad},child,p));
 assert.throws(()=>startColors(t,child,{...p,ten_plan:{...p.ten_plan,shades:Array(7).fill({name:'Moss'})}}));
 assert.deepEqual(startColors({...t,color_schema:undefined},child,p),{});
});
