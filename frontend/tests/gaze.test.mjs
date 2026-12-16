import test from 'node:test';
import assert from 'node:assert/strict';
import {GazeController} from '../renderer/companion/gaze.js';

test('gaze follows cursor relative to the projected head and smooths changes', () => {
  const gaze = new GazeController();
  assert.equal(gaze.set('cursor'), true);
  gaze.point(.8, -.2);
  const first = gaze.update(.05, .2, 0);
  assert.ok(first.x > 0 && first.x < .9);
  assert.ok(first.y < 0);
  for (let i=0; i<100; i++) gaze.update(.05, .2, 0);
  assert.ok(Math.abs(gaze.x-.9) < .001);
});

test('timed gaze returns to camera and invalid commands do not change state', () => {
  const gaze = new GazeController();
  assert.equal(gaze.set('left', .2), true);
  assert.equal(gaze.set('invalid'), false);
  assert.equal(gaze.set('right', -1), false);
  for (let i=0; i<10; i++) gaze.update(.05);
  assert.equal(gaze.target, 'camera');
  assert.ok(gaze.x > 0);
  for (let i=0; i<50; i++) gaze.update(.05);
  assert.ok(Math.abs(gaze.x) < .001);
});
