import test from 'node:test';
import assert from 'node:assert/strict';
import {DEFAULT_SCENE, SCENE_PRESETS, updateSceneSettings} from '../renderer/companion/scene_settings.js';

test('scene presets, partial updates and reset', () => {
  const scene = updateSceneSettings(DEFAULT_SCENE, {preset:'dramatic', framing:'face', yaw:25, background:'#123456'});
  assert.equal(scene.key, SCENE_PRESETS.dramatic.key);
  assert.equal(scene.framing, 'face');
  assert.equal(updateSceneSettings(scene, {pitch:15}).yaw, 25);
  assert.deepEqual(updateSceneSettings(scene, {reset:true}), DEFAULT_SCENE);
});
test('scene validation and image precedence', () => {
  const id = 'a'.repeat(64);
  const scene = updateSceneSettings(DEFAULT_SCENE, {backgroundImage:id});
  assert.equal(updateSceneSettings(scene, {yaw:20}).backgroundImage, id);
  assert.equal(updateSceneSettings(scene, {background:'transparent'}).backgroundImage, null);
  for (const patch of [{key:9},{pitch:-76},{yaw:NaN},{distance:0},{preset:'missing'},{framing:'x'},{background:'red'},{backgroundImage:'../file'},{unknown:true},{}])
    assert.equal(updateSceneSettings(scene, patch), null);
});
