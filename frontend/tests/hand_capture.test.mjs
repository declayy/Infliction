import test from 'node:test';
import assert from 'node:assert/strict';
import {fingerBonesFromHands} from '../renderer/companion/hand_capture.js';
import {smoothPoseSamples} from '../renderer/companion/pose_math.js';

test('associates hands to body wrists and produces independent finger joints',()=>{
  const points=Array.from({length:21},(_,i)=>({x:i*.02,y:0,z:0}));
  points[7]={x:.12,y:.1,z:0};points[8]={x:.12,y:.2,z:0};
  const image=[{x:.2,y:.4}], pose=[];
  pose[15]={x:.2,y:.4,visibility:1};pose[16]={x:.8,y:.7,visibility:1};
  const bones=fingerBonesFromHands({landmarks:[image],worldLandmarks:[points]},pose);
  assert.equal(bones.length,15);
  assert.ok(bones.every(b=>b.bone.startsWith('Left') && [b.x,b.y,b.z].every(Number.isFinite)));
  assert.ok(bones.find(b=>b.bone==='LeftIndexIntermediate').z<0);
  assert.equal(fingerBonesFromHands({landmarks:[image],worldLandmarks:[points]},[]).length,0);
});

test('smoothing retains angular finger data alongside direction tracks',()=>{
  const sample=(time,z)=>({time,hipImage:{x:0,y:0},bones:[
    {bone:'Hips',direction:{x:0,y:1,z:0}},{bone:'LeftIndexProximal',x:0,y:0,z}]});
  const result=smoothPoseSamples([sample(0,0),sample(.05,-60)],.1);
  assert.ok(result[0].bones[1].z<0 && result[0].bones[1].z>-60);
  assert.equal(result[0].bones[0].direction.y,1);
});