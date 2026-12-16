import test from 'node:test';
import assert from 'node:assert/strict';
import { estimateShape } from '../renderer/companion/reference_shape.js';

function fixture() {
  const points = Array.from({ length:33 }, () => ({ x:0.5, y:0.5, z:0, visibility:1 }));
  Object.assign(points, {
    11:{ x:0.35, y:0.3 }, 12:{ x:0.65, y:0.3 },
    13:{ x:0.25, y:0.5 }, 14:{ x:0.75, y:0.5 },
    15:{ x:0.2, y:0.7 }, 16:{ x:0.8, y:0.7 },
    23:{ x:0.38, y:0.6 }, 24:{ x:0.62, y:0.6 },
    25:{ x:0.38, y:0.9 }, 26:{ x:0.62, y:0.9 },
  });
  const world = points.map(p => ({ ...p, z:0 }));
  return { points, world };
}

test('estimates visible frontal proportions with bounded modifiers', () => {
  const { points, world } = fixture();
  const shape = estimateShape(points, world, 1000, 1000);
  assert.equal(shape.ratios.hipToShoulder, 0.8);
  assert.equal(shape.modifiers['hip/hip-scale-horiz'], 0);
  assert.ok(Object.values(shape.modifiers).every(value => Math.abs(value) <= 0.6));
});

test('rejects occluded and sideways torso references', () => {
  const { points, world } = fixture();
  points[11].visibility = 0.1;
  assert.equal(estimateShape(points, world, 1000, 1000), null);
  points[11].visibility = 1;
  world[11].z = 1;
  assert.equal(estimateShape(points, world, 1000, 1000), null);
});
