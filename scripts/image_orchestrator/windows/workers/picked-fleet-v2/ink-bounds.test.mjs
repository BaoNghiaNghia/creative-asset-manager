import {test} from 'node:test';
import assert from 'node:assert/strict';
import {visibleInkRect} from './ink-bounds.mjs';

function fixture(dx,dy) {
  const width=864+2*dx,height=1152+2*dy,data=Buffer.alloc(width*height*4);
  const rect=(x,y,w,h,v)=>{
    for(let j=0;j<h;j++)for(let i=0;i<w;i++)data[4*((j+y+dy)*width+i+x+dx)+3]=v;
  };
  rect(11,300,841,481,255);
  rect(440,263,1,45,20);
  rect(112,820,644,69,155);
  rect(135,889,596,1,4);
  rect(720,1008,48,48,65);
  rect(0,1,1,1,2);
  rect(861,1151,1,1,2);
  return {width,height,data,rect};
}

test('Ignore distant haze while keeping light type and soft edges',()=>{
  for(const [dx,dy] of [[0,0],[67,20],[105,324]]){
    const a=fixture(dx,dy);
    const before=Buffer.from(a.data);
    assert.deepEqual(visibleInkRect(a),[11+dx,263+dy,841,627]);
    assert.ok(before.equals(a.data));
  }
});

test('Retain an opaque punctuation mark or a separate low-opacity caption',()=>{
  const a=fixture(0,0);
  a.rect(5,520,1,1,255);
  a.rect(200,1020,400,1,15);
  assert.deepEqual(visibleInkRect(a),[5,263,847,793]);
});

test('Reject empty, opaque and malformed input',()=>{
  const a=fixture(0,0);
  for(const v of [0,255]){
    a.data.fill(v);
    assert.throws(()=>visibleInkRect(a),/transparent/);
  }
  assert.throws(()=>visibleInkRect({...a,width:501}),/ink_size/);
});
