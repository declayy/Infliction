import test from 'node:test';
import assert from 'node:assert/strict';
import {parseNumericSetting} from '../renderer/setting_commands.js';

test('spoken and explicit settings resolve to canonical keys', () => {
  assert.deepEqual(parseNumericSetting('Setze Temperatur auf 0,7.'), {key:'model.temperature',value:.7});
  assert.deepEqual(parseNumericSetting('Setze Editor-Fläche auf 60 Prozent'), {key:'appearance.surface.editor',value:60});
  assert.deepEqual(parseNumericSetting('/setting appearance.backgroundOpacity 80'), {key:'appearance.backgroundOpacity',value:80});
  assert.deepEqual(parseNumericSetting('set appearance.edge.topbar.width to 1.5'), {key:'appearance.edge.topbar.width',value:1.5});
});

test('unrelated prompts and unknown settings are not intercepted', () => {
  assert.equal(parseNumericSetting('Setze den Avatar auf 3 Stühle'), null);
  assert.equal(parseNumericSetting('/setting __proto__ 1'), null);
  assert.equal(parseNumericSetting('set model.temperature NaN'), null);
});
