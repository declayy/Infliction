import test from 'node:test';
import assert from 'node:assert/strict';
import {estimateFaceProfile,profileCharacterEstimate} from '../renderer/companion/reference_face.js';
import {sculptFromMeasurements} from '../renderer/companion/reference_sculpt.js';
import {readFileSync} from 'node:fs';

function profile(sign=1) {
  const points=Array.from({length:478},()=>({x:.5,y:.5}));
  for(const [i,x,y] of [[10,.5,.1],[152,.5,.9],[33,.48,.4],[263,.53,.4],
    [1,.5+sign*.16,.5],[13,.5+sign*.1,.66],[14,.5+sign*.09,.68]])
    points[i]={x,y};
  return points;
}

test('measures mirrored profiles in the same coordinate system',()=>{
  const right=estimateFaceProfile(profile(),1000,1000);
  const left=estimateFaceProfile(profile(-1),1000,1000);
  for(const key of Object.keys(right)) assert.ok(Math.abs(right[key]-left[key])<1e-8);
  assert.ok(right.noseProjection>right.lipsProjection);
  assert.ok(right.chinProjection<0);
});

test('rejects frontal or incomplete faces',()=>{
  const frontal=profile();frontal[33].x=.2;frontal[263].x=.8;
  assert.equal(estimateFaceProfile(frontal,1000,1000),null);
  assert.equal(estimateFaceProfile([],1000,1000),null);
});

test('fits signed projections together with width and retains previous settings',()=>{
  const patch=sculptFromMeasurements({noseWidth:.3,noseProjection:.12,chinProjection:-.06},
    {noseWidth:.25,noseProjection:.1,chinProjection:-.08},
    {nose:{front:.1}},['nose','jaw']);
  assert.ok(patch.regions.nose.width>0);
  assert.ok(patch.regions.nose.front>.1);
  assert.ok(patch.regions.jaw.front>0);
});

test('new characters receive valid Ara modifier IDs for profiles',()=>{
  const schema=JSON.parse(readFileSync(new URL('../renderer/companion/vendor/ara3d/character-schema.json',import.meta.url)));
  const modifiers=schema.properties.params.properties.modifiers.properties;
  const estimate=profileCharacterEstimate(estimateFaceProfile(profile(),1000,1000));
  for(const [id,value] of Object.entries(estimate.modifiers)) {
    assert.ok(modifiers[id],id);
    assert.ok(value>=-1 && value<=1);
  }
});
