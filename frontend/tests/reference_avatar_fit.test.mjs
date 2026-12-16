import test from "node:test";
import assert from "node:assert/strict";
import { fitAvatarToReferences } from "../renderer/companion/reference_avatar_fit.js";

const images = [{ dataUrl:"data:image/jpeg;base64,AA==" }];

test("a new avatar receives geometry and skin-tone refinement after generation", async () => {
  const calls = [];
  const result = await fitAvatarToReferences({
    images,
    loaded:false,
    estimateShape: async refs => { calls.push(["estimate", refs]); return { modifiers:{ hips:0.2 } }; },
    generate: async shape => calls.push(["generate", shape]),
    fitGeometry: async refs => { calls.push(["geometry", refs]); return true; },
    fitSkinTone: async refs => { calls.push(["skin", refs]); return true; },
  });

  assert.deepEqual(calls.map(([name]) => name), ["estimate", "generate", "geometry", "skin"]);
  assert.equal(result.generated, true);
  assert.equal(result.geometryApplied, true);
  assert.equal(result.skinToneApplied, true);
  assert.deepEqual(result.warnings, []);
});

test("a new generated avatar is retained when optional reference refinements fail", async () => {
  const result = await fitAvatarToReferences({
    images,
    loaded:false,
    estimateShape: async () => ({ modifiers:{ hips:0.1 } }),
    generate: async () => {},
    fitGeometry: async () => { throw new Error("silhouette is occluded"); },
    fitSkinTone: async () => false,
  });

  assert.equal(result.generated, true);
  assert.equal(result.geometryApplied, false);
  assert.equal(result.skinToneApplied, false);
  assert.equal(result.warnings.length, 2);
  assert.match(result.warnings[0], /silhouette is occluded/);
});

test("an existing avatar is not reported as changed when no reference edit applies", async () => {
  let generated = false;
  await assert.rejects(fitAvatarToReferences({
    images,
    loaded:true,
    estimateShape: async () => null,
    generate: async () => { generated = true; },
    fitGeometry: async () => false,
    fitSkinTone: async () => false,
  }), /Avatar blieb unverändert/);
  assert.equal(generated, false);
});

test("reference fitting rejects empty input before invoking any image pipeline", async () => {
  let called = false;
  await assert.rejects(fitAvatarToReferences({
    images:[], loaded:false,
    estimateShape: async () => { called = true; return null; },
  }), /1–8 Bilder/);
  assert.equal(called, false);
});
