import test from 'node:test';
import assert from 'node:assert/strict';
import {VoiceActivityDetector} from '../renderer/companion/voice_activity.js';

test('speech ends after a pause and ignores short noise spikes', () => {
  const detector = new VoiceActivityDetector();
  for (let i=0; i<10; i++) detector.update(.003,.05);
  detector.update(.08,.05);
  detector.update(.003,.05);
  assert.equal(detector.started, false);
  for (let i=0; i<8; i++) detector.update(.05,.05);
  assert.equal(detector.started, true);
  for (let i=0; i<12; i++) assert.equal(detector.update(.003,.05), null);
  detector.update(.05,.05);
  let result;
  for (let i=0; i<20; i++) result = detector.update(.003,.05);
  assert.equal(result, 'speech');
});

test('silence times out and long speech is bounded', () => {
  const silent = new VoiceActivityDetector();
  let result;
  for (let i=0; i<310; i++) result = silent.update(0,.05);
  assert.equal(result, 'timeout');
  const long = new VoiceActivityDetector();
  for (let i=0; i<565; i++) result = long.update(.06,.05);
  assert.equal(result, 'speech');
});
