import test from 'node:test';
import assert from 'node:assert/strict';
import {compileMotionKeyframes} from '../renderer/companion/motion_keyframes.js';
const base={name:'greeting',description:'Wave and smile'};
test('expands sparse fingers, joints and expressions across frames',()=>{
  const motion=compileMotionKeyframes({...base,frames:[
    {duration:.5,bones:[{bone:'Head',x:10}]},
    {duration:.5,fingers:{left:{index:1}},expressions:{happy:.8}},
    {duration:.5,bones:[{bone:'Head',x:20}]}
  ]});
  const [a,b,c]=motion.frames;
  assert.equal(a.bones.find(x=>x.bone==='LeftIndexProximal').z,0);
  assert.equal(b.bones.find(x=>x.bone==='LeftIndexProximal').z,-65);
  assert.equal(c.bones.find(x=>x.bone==='LeftIndexProximal').z,-65);
  assert.equal(b.bones.find(x=>x.bone==='Head').x,10);
  assert.equal(c.expressions.happy,.8);
  assert.deepEqual(a.expressions,{});
});
test('repeats and accumulates root movement',()=>{
  const motion=compileMotionKeyframes({...base,repeat:3,frames:[
    {duration:1,root:{x:0,y:0,z:0}},{duration:1,root:{x:0,y:0,z:.2}}
  ]});
  assert.equal(motion.frames.length,6);
  assert.ok(Math.abs(motion.frames.at(-1).root.z-.6)<1e-8);
});
test('rejects invalid joints, expressions, names and excessive repetition',()=>{
  const frames=[{duration:1,bones:[{bone:'Head',x:0}]},{duration:1}];
  for(const patch of [{name:'__proto__'},{repeat:9},{frames:[{duration:1,expressions:{happy:2}},frames[1]]},
    {frames:[{duration:1,bones:[{bone:'Invalid',x:1}]},frames[1]]}])
    assert.throws(()=>compileMotionKeyframes({...base,frames,...patch}));
});
