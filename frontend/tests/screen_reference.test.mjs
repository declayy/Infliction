import test from 'node:test';
import assert from 'node:assert/strict';
import {screenIntent} from '../renderer/screen_reference.js';
test('recognizes explicit screen requests and monitor targets',()=>{
  assert.deepEqual(screenIntent('Was siehst du auf meinem Bildschirm?'),{target:'active'});
  assert.deepEqual(screenIntent('Analysiere Monitor 2'),{target:'2'});
  assert.deepEqual(screenIntent('Beschreibe alle Bildschirme'),{target:'all'});
  assert.deepEqual(screenIntent('/screen primary'),{target:'primary'});
  assert.deepEqual(screenIntent('/screen'),{target:'active'});
  for(const s of ['Wie funktioniert Bildschirmaufnahme?','Analysiere den Quellcode','Ändere den Desktop','/screen invalid'])
    assert.equal(screenIntent(s),null);
});
