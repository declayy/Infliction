import test from 'node:test';
import assert from 'node:assert/strict';
import { estimateFace } from '../renderer/companion/reference_face.js';

function face() {
  const points = Array.from({length:478}, () => ({x:0.5,y:0.5}));
  const coordinates = {
    10:[.5,.2],152:[.5,.8],234:[.28,.5],454:[.72,.5],
    33:[.34,.4],133:[.46,.4],362:[.54,.4],263:[.66,.4],
    98:[.43,.57],327:[.57,.57],61:[.39,.67],291:[.61,.67],1:[.5,.53]
  };
  for (const [i,[x,y]] of Object.entries(coordinates)) points[i] = {x,y};
  return points;
}

test('face estimates use image aspect and return bounded Ara modifiers', () => {
  const result = estimateFace(face(), 800, 1000);
  assert.ok(result);
  assert.equal(Object.keys(result.modifiers).length, 4);
  assert.ok(Object.values(result.modifiers).every(n => Number.isFinite(n) && Math.abs(n) <= .45));
});

test('missing, small and strongly turned faces are rejected', () => {
  assert.equal(estimateFace(null, 800, 1000), null);
  assert.equal(estimateFace(face(), 10, 10), null);
  const turned = face(); turned[1] = {x:.7,y:.53};
  assert.equal(estimateFace(turned, 800, 1000), null);
});

test('wider nose changes the corresponding modifier', () => {
  const narrow = face(), wide = face();
  wide[98].x = .38; wide[327].x = .62;
  assert.ok(estimateFace(wide, 800, 1000).modifiers['nose/nose-scale-horiz'] >
    estimateFace(narrow, 800, 1000).modifiers['nose/nose-scale-horiz']);
});
