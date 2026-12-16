import test from 'node:test';
import assert from 'node:assert/strict';
import {validateTailoring,garmentCovers} from '../renderer/companion/tailored_garment.js';
const anchors={hip:1,knee:.55,neck:1.55};
test('validates cut, color and fit',()=>{
  assert.deepEqual(validateTailoring({style:'shirt',color:'#AABBCC',looseness:0}),
    {style:'shirt',color:'#aabbcc',looseness:0});
  assert.equal(validateTailoring({style:'unknown'}),null);
  assert.equal(validateTailoring({style:'shirt',looseness:2}),null);
  assert.equal(validateTailoring({style:'shirt',color:'red'}),null);
});
test('covers different regions for each cut',()=>{
  assert.equal(garmentCovers('shirt','torso',1.3,anchors),true);
  assert.equal(garmentCovers('shirt','forearm',1.3,anchors),false);
  assert.equal(garmentCovers('long_sleeve','forearm',1.3,anchors),true);
  assert.equal(garmentCovers('shorts','thigh',.8,anchors),true);
  assert.equal(garmentCovers('shorts','calf',.4,anchors),false);
  assert.equal(garmentCovers('trousers','calf',.4,anchors),true);
  assert.equal(garmentCovers('bodysuit','head',1.7,anchors),false);
  assert.equal(garmentCovers('bodysuit','hand',1.2,anchors),false);
});
