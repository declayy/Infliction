import test from 'node:test';
import assert from 'node:assert/strict';
import { fuseReferences, analyzeReferences } from '../renderer/companion/reference_shape.js';

test('complementary face and body references retain independent features', () => {
  const result = fuseReferences([
    {modifiers:{'head/head-scale-horiz':.2}, ratios:{faceWidthToHeight:.8}},
    null,
    {modifiers:{'hip/hip-scale-horiz':-.2}, ratios:{hipToShoulder:.7}}
  ]);
  assert.deepEqual(result.modifiers, {'head/head-scale-horiz':.2,'hip/hip-scale-horiz':-.2});
  assert.equal(result.samples.total, 3);
  assert.equal(result.samples.usable, 2);
  assert.equal(result.samples.features['head/head-scale-horiz'], 1);
});

test('median limits the influence of a conflicting reference', () => {
  const result = fuseReferences([.1,.12,.6].map(x => ({modifiers:{a:x}})));
  assert.equal(result.modifiers.a, .12);
  assert.equal(result.samples.features.a, 3);
  assert.equal(fuseReferences([null, {modifiers:{a:NaN}}]), null);
});

test('reference analysis rejects empty and oversized batches', async () => {
  await assert.rejects(analyzeReferences([]));
  await assert.rejects(analyzeReferences(Array(9).fill('')));
});
