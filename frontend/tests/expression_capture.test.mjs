import test from 'node:test';
import assert from 'node:assert/strict';
import {expressionFromFace,faceMorphsFromResult,interpolateExpressions,interpolateFaceMorphs} from '../renderer/companion/expression_capture.js';
import {smoothPoseSamples} from '../renderer/companion/pose_math.js';

test('maps observed facial actions to VRM expressions and preserves raw channels',()=>{
  const result={faceBlendshapes:[{categories:[
    {categoryName:'mouthSmileLeft',score:.8},{categoryName:'mouthSmileRight',score:.6},
    {categoryName:'eyeBlinkLeft',score:.7},{categoryName:'jawOpen',score:.5},
    {categoryName:'unknown',score:1}]}],faceLandmarks:[[{},{x:.3,y:.4}]]};
  const image=[];image[0]={x:.3,y:.4,visibility:1};
  const values=expressionFromFace(result,image);
  assert.ok(values.happy>.8);assert.equal(values.blinkLeft,.7);assert.equal(values.aa,.5);
  assert.equal(faceMorphsFromResult(result).mouthSmileLeft,.8);
  assert.equal(faceMorphsFromResult(result).unknown,undefined);
  image[0].x=.9;assert.equal(expressionFromFace(result,image),null);
});

test('interpolates and smooths expressions and raw channels',()=>{
  assert.equal(interpolateExpressions({happy:1},{happy:0},.25).happy,.75);
  assert.equal(interpolateFaceMorphs({jawOpen:1},{jawOpen:0},.5).jawOpen,.5);
  const sample=(time,value)=>({time,hipImage:{x:0,y:0},bones:[],
    expressions:{happy:value},faceMorphs:{jawOpen:value}});
  const out=smoothPoseSamples([sample(0,0),sample(.05,1)],.1);
  assert.ok(out[0].expressions.happy>0 && out[0].faceMorphs.jawOpen>0);
});