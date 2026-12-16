import test from 'node:test';
import assert from 'node:assert/strict';
import {sampleVisemes} from '../renderer/companion/visemes.js';

test('samples vowel shapes on the audio timeline and releases during silence', () => {
  const events = [{id:2,start:.1,duration:.2},{id:7,start:.3,duration:.2},{id:0,start:.5,duration:.1}];
  assert.equal(sampleVisemes(events, .05).aa, 0);
  assert.equal(sampleVisemes(events, .2).aa, 1);
  assert.equal(sampleVisemes(events, .4).ou, 1);
  assert.equal(sampleVisemes(events, .59).ou, 0);
  assert.equal(sampleVisemes(events, .8).aa, 0);
});
test('crossfades adjacent shapes and handles missing events', () => {
  const events = [{id:2,start:0,duration:.2},{id:6,start:.2,duration:.2}];
  const transition = sampleVisemes(events, .22);
  assert.ok(transition.aa > 0 && transition.ih > 0);
  assert.deepEqual(sampleVisemes(null, 0), {aa:0,ih:0,ou:0,ee:0,oh:0});
});
