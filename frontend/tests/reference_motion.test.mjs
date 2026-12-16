import test from 'node:test';
import assert from 'node:assert/strict';
import {frameFromPose, rootMotionFromHipSamples, smoothPoseSamples} from '../renderer/companion/pose_math.js';
import {referenceMotionIntent, referenceMotionTimes} from '../renderer/companion/reference_motion.js';

test('converts camera-space landmarks to avatar-space directions', () => {
  const points = Array.from({length:33}, () => ({x:0,y:0,z:0,visibility:1}));
  points[11] = {x:.2,y:-1,z:-.5}; points[12] = {x:-.2,y:-1,z:-.5};
  points[23] = {x:.2,y:0,z:0}; points[24] = {x:-.2,y:0,z:0};
  points[13] = {x:1.2,y:-2,z:-1.5};
  const pose = frameFromPose({worldLandmarks:[points],landmarks:[points]});
  const torso = pose.bones[0].direction;
  assert.ok(torso.y > 0 && torso.z > 0);
  const arm = pose.bones.find(b => b.bone === 'LeftUpperArm').direction;
  assert.ok(arm.x > 0 && arm.y > 0 && arm.z > 0);
  points[13].visibility = .1;
  assert.equal(frameFromPose({worldLandmarks:[points],landmarks:[points]}).bones.some(b => b.bone === 'LeftUpperArm'), false);
});

test('maps hip-depth motion into avatar forward and backward root travel', () => {
  const roots = rootMotionFromHipSamples([
    {height:.5,hipImage:{x:.1,y:.3,z:-.05}},
    {height:.4,hipImage:{x:.3,y:.1,z:.05}},
    {height:.45,hipImage:{x:.1,y:.4,z:-.15}},
  ]);
  assert.deepEqual(roots[0],{x:0,y:0,z:0});
  assert.ok(Math.abs(roots[1].x-.4)<1e-8);
  assert.ok(Math.abs(roots[1].y-.4)<1e-8);
  assert.ok(Math.abs(roots[1].z+.2)<1e-8);
  assert.ok(Math.abs(roots[2].z-.2)<1e-8);
});

test('smooths jitter without fabricating missing joints', () => {
  const sample = (time,x) => ({time,hipImage:{x,y:0,z:0},bones:[{bone:'Hips',direction:{x,y:1,z:0}}]});
  const samples = [sample(0,0), sample(.05,.4), sample(.1,0)];
  samples[1].bones.push({bone:'LeftUpperArm',direction:{x:1,y:0,z:0}});
  const filtered = smoothPoseSamples(samples,.08);
  assert.ok(filtered[1].hipImage.x < .4);
  assert.equal(filtered[0].bones.length, 1);
  assert.equal(filtered[1].bones.length, 2);
});

test('recognizes motion prompts and preserves video timestamps', () => {
  assert.deepEqual(referenceMotionIntent('/avatar-motion wave'), {name:'wave'});
  assert.deepEqual(referenceMotionIntent('Avatar soll diese Bewegung nachmachen'), {name:null});
  assert.equal(referenceMotionIntent('Ändere das Aussehen des Avatars'), null);
  assert.deepEqual(referenceMotionTimes([{referenceTime:2},{referenceTime:4.5}]), [0,2.5]);
  assert.equal(referenceMotionTimes([{referenceTime:2},{}]), undefined);
  assert.equal(referenceMotionTimes([{referenceTime:2},{referenceTime:1}]), undefined);
});

test('captures lateral pelvis and head orientation when ears are visible', () => {
  const points=Array.from({length:33},()=>({x:0,y:0,z:0,visibility:1}));
  Object.assign(points[23],{x:.2});Object.assign(points[24],{x:-.2});
  Object.assign(points[11],{x:.3,y:-1});Object.assign(points[12],{x:-.3,y:-1});
  Object.assign(points[7],{x:.1,y:-1.3,z:-.2});Object.assign(points[8],{x:-.1,y:-1.3,z:.2});
  const pose=frameFromPose({worldLandmarks:[points],landmarks:[points]});
  assert.ok(pose.bones.find(b=>b.bone==='Hips').axis.x>0);
  assert.ok(pose.bones.find(b=>b.bone==='Neck').axis.z>0);
  points[7].visibility=0;
  assert.equal(frameFromPose({worldLandmarks:[points],landmarks:[points]}).bones.some(b=>b.bone==='Neck'),false);
});

test('smoothing retains a normalized lateral axis',()=>{
  const sample=(time,z)=>({time,hipImage:{x:0,y:0},bones:[{bone:'Hips',
    direction:{x:0,y:1,z:0},axis:{x:1,y:0,z}}]});
  const axis=smoothPoseSamples([sample(0,0),sample(.05,1)],.1)[0].bones[0].axis;
  assert.ok(axis.z>0);
  assert.ok(Math.abs(Math.hypot(axis.x,axis.y,axis.z)-1)<1e-8);
});