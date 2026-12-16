import test from 'node:test';
import assert from 'node:assert/strict';
import {validateHeldPose, poseBlend} from '../renderer/companion/held_pose.js';

test('held poses validate local angles, defaults and reset', () => {
  const pose = validateHeldPose({bones:[{bone:'LeftUpperArm',z:63}]});
  assert.deepEqual(pose.bones, [{bone:'LeftUpperArm',x:0,y:0,z:63}]);
  assert.equal(pose.duration, .35);
  assert.equal(validateHeldPose({reset:true,duration:0}).reset, true);
  for (const bad of [
    {bones:[]}, {bones:[{bone:'Unknown'}]}, {bones:[{bone:'Head',x:181}]},
    {bones:[{bone:'Head',x:NaN}]}, {bones:[{bone:'Head'},{bone:'Head'}]},
    {reset:true,duration:-1}
  ]) assert.equal(validateHeldPose(bad), null);
});

test('pose transitions clamp and ease at both endpoints', () => {
  assert.equal(poseBlend(-1, 1), 0);
  assert.equal(poseBlend(.5, 1), .5);
  assert.equal(poseBlend(2, 1), 1);
  assert.equal(poseBlend(0, 0), 1);
});

test('validates and expands per-hand finger curls and explicit joints', async()=>{
  const {expandFingerPose}=await import('../renderer/companion/held_pose.js');
  const pose=validateHeldPose({fingers:{left:{index:1,middle:.5},right:0},bones:[{bone:'Head',x:10}]});
  assert.equal(pose.bones[0].x,10);
  const expanded=expandFingerPose(pose.fingers);
  assert.equal(expanded.length,21);
  assert.equal(expanded.find(b=>b.bone==='LeftIndexProximal').z,-65);
  assert.equal(expanded.find(b=>b.bone==='LeftMiddleIntermediate').z,-45);
  assert.equal(validateHeldPose({fingers:{left:{index:2}}}),null);
  assert.equal(validateHeldPose({fingers:{left:{unknown:1}}}),null);
  assert.equal(validateHeldPose({bones:[{bone:'LeftThumbIntermediate'},{bone:'LeftThumbProximal'}]}),null);
  assert.equal(validateHeldPose({bones:[{bone:'LeftThumbIntermediate'}]}).bones[0].bone,'LeftThumbProximal');
});