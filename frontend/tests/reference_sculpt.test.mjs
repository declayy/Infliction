import test from 'node:test';
import assert from 'node:assert/strict';
import {measureBodyWidths, measureBodyDepths, sculptFromMeasurements} from '../renderer/companion/reference_sculpt.js';
import {measureSculptGeometry} from '../renderer/companion/body_sculpt.js';

test('measures visible torso widths from a segmentation mask', () => {
  const points=Array.from({length:33},()=>({x:0,y:0,z:0,visibility:0}));
  for (const [i,x,y] of [[11,.35,.3],[12,.65,.3],[23,.4,.65],[24,.6,.65]])
    points[i]={x,y,z:0,visibility:1};
  const mask=new Float32Array(100*100);
  for(let y=29;y<=70;y++) for(let x=32;x<=67;x++) mask[y*100+x]=1;
  const widths=measureBodyWidths(points,mask,100,100,100,100);
  assert.ok(Math.abs(widths.waistWidth-.36/.35)<.08);
  assert.ok(widths.chestWidth>0 && widths.hipsWidth>0);
  assert.deepEqual(measureBodyWidths(points,null,100,100,100,100),{});
});

test('uses profile silhouettes for depth only when world shoulders indicate a side view', () => {
  const points=Array.from({length:33},()=>({x:0,y:0,z:0,visibility:0}));
  const world=Array.from({length:33},()=>({x:0,y:0,z:0}));
  for (const [i,x,y] of [[11,.49,.3],[12,.51,.3],[23,.49,.65],[24,.51,.65]])
    points[i]={x,y,z:0,visibility:1};
  world[11]={x:0,y:0,z:-.2}; world[12]={x:0,y:0,z:.2};
  const mask=new Float32Array(10000);
  for(let y=29;y<=70;y++) for(let x=39;x<=60;x++) mask[y*100+x]=1;
  const depths=measureBodyDepths(points,world,mask,100,100,100,100);
  assert.ok(depths.waistDepth>0 && depths.chestDepth>0);
  assert.equal(depths.waistWidth,undefined);
  world[11]={x:-.2,y:0,z:0}; world[12]={x:.2,y:0,z:0};
  assert.deepEqual(measureBodyDepths(points,world,mask,100,100,100,100),{});
});

test('combines front and profile measurements for the same region', () => {
  const patch=sculptFromMeasurements({hipsWidth:1.2,hipsDepth:.8},
    {hipsWidth:1,hipsDepth:1},{hips:{width:.1,depth:.2}},['hips']);
  assert.ok(patch.regions.hips.width>.1);
  assert.ok(patch.regions.hips.depth<.2);
});

test('fits supported regions incrementally with bounded changes', () => {
  const patch=sculptFromMeasurements({noseWidth:.3,hipsWidth:2,lipsWidth:.4},
    {noseWidth:.25,hipsWidth:1,lipsWidth:.4},{nose:{width:.2}},['nose','hips']);
  assert.equal(patch.regions.hips.width,.65);
  assert.ok(Math.abs(patch.regions.nose.width-.7)<1e-8);
  assert.equal(patch.regions.lips,undefined);
  assert.equal(sculptFromMeasurements({}, {}, {}, ['nose']),null);
});

test('measures stylized mesh without a photographic detector', () => {
  const bones={hips:[0,1,0],head:[0,2,0],leftUpperArm:[.25,1.7,0],rightUpperArm:[-.25,1.7,0]};
  const body=[];
  for (let i=0;i<100;i++) for (const side of [-1,1]) body.push([side*.2,1.15+i*.005,0]);
  const face=[[-.15,1.7,-.1],[.15,2,.12],[-.15,2,.12],[.15,1.7,-.1]];
  const measured=measureSculptGeometry(bones,body,face);
  assert.ok(measured.waistWidth>0);
  assert.ok(Math.abs(measured.cheeksWidth-1)<1e-8);
});
