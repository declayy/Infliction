import { createLandmarker } from './pose_capture.js';
import { analyzeFace, createFaceLandmarker } from './reference_face.js';

const clamp = value => Math.max(-0.6, Math.min(0.6, value));
const rounded = value => Math.round(clamp(value) * 100) / 100 || 0;

// Estimates only frontal, visible proportions. The result is a starting point
// for Ara's signed modifiers, not a reconstruction of hidden geometry.
export function estimateShape(points, world, width, height) {
  if (!points || !world || !width || !height) return null;
  const visible = index => points[index] && (points[index].visibility ?? 1) >= 0.65;
  if (![11, 12, 23, 24].every(visible)) return null;
  const shoulderDepth = Math.abs(world[11].z - world[12].z);
  const shoulderSpan = Math.hypot(world[11].x - world[12].x, world[11].y - world[12].y);
  if (!Number.isFinite(shoulderDepth) || shoulderSpan < 0.05 || shoulderDepth > shoulderSpan * 0.6) return null;
  const p = i => ({ x:points[i].x * width / height, y:points[i].y });
  const midpoint = (a, b) => ({ x:(a.x + b.x) / 2, y:(a.y + b.y) / 2 });
  const distance = (a, b) => Math.hypot(a.x - b.x, a.y - b.y);
  const shoulders = midpoint(p(11), p(12)), hips = midpoint(p(23), p(24));
  const torso = distance(shoulders, hips);
  const shoulderWidth = distance(p(11), p(12));
  const hipWidth = distance(p(23), p(24));
  if (torso < 0.04 || shoulderWidth < 0.03 || hipWidth < 0.03) return null;
  const modifiers = {
    'hip/hip-scale-horiz':rounded((hipWidth / shoulderWidth - 0.8) * 1.5),
  };
  const segment = pairs => {
    const lengths = pairs.filter(([a,b]) => visible(a) && visible(b)).map(([a,b]) => distance(p(a), p(b)) / torso);
    return lengths.length ? lengths.reduce((a,b) => a+b, 0) / lengths.length : null;
  };
  const upperArm = segment([[11,13],[12,14]]);
  const forearm = segment([[13,15],[14,16]]);
  const upperLeg = segment([[23,25],[24,26]]);
  if (upperArm !== null) modifiers['armslegs/upperarm-scale-horiz'] = rounded((upperArm - 0.8) * 1.2);
  if (forearm !== null) modifiers['armslegs/lowerarm-scale-horiz'] = rounded((forearm - 0.65) * 1.2);
  if (upperLeg !== null) modifiers['armslegs/upperleg-scale-vert'] = rounded((upperLeg - 1.0) * 0.8);
  return { modifiers, ratios:{ hipToShoulder:Math.round(hipWidth / shoulderWidth * 100) / 100 } };
}

async function decodeReference(dataUrl) {
  const match = /^data:(image\/(?:png|jpeg|webp));base64,([A-Za-z0-9+/=]+)$/.exec(dataUrl);
  if (!match) throw new Error('Ungültiges Referenzbild.');
  const bytes = Uint8Array.from(atob(match[2]), char => char.charCodeAt(0));
  return createImageBitmap(new Blob([bytes], { type:match[1] }));
}

function median(values) {
  const sorted = [...values].sort((a,b) => a-b), n = sorted.length;
  return n % 2 ? sorted[(n-1)/2] : (sorted[n/2-1] + sorted[n/2])/2;
}

// Each visible feature is fused separately, so a face close-up can complement
// a full-body image. Median estimates resist a single bad measurement.
export function fuseReferences(samples) {
  const valid = samples.filter(Boolean);
  if (!valid.length) return null;
  const result = { modifiers:{}, ratios:{}, samples:{ total:samples.length, usable:valid.length, features:{} } };
  for (const group of ['modifiers','ratios']) {
    const values = new Map();
    for (const sample of valid) for (const [key,value] of Object.entries(sample[group] || {})) {
      if (!Number.isFinite(value)) continue;
      if (!values.has(key)) values.set(key, []);
      values.get(key).push(value);
    }
    for (const [key, entries] of values) {
      result[group][key] = Math.round(median(entries) * 100) / 100 || 0;
      if (group === 'modifiers') result.samples.features[key] = entries.length;
    }
  }
  return Object.keys(result.modifiers).length ? result : null;
}

export async function analyzeReferences(dataUrls) {
  if (!Array.isArray(dataUrls) || !dataUrls.length || dataUrls.length > 8) throw new Error('1–8 Referenzbilder erforderlich.');
  let bodyTask, faceTask, bodyError, faceError;
  try {
    try { bodyTask = await createLandmarker('IMAGE'); } catch (error) { bodyError = error; }
    try { faceTask = await createFaceLandmarker(); } catch (error) { faceError = error; }
    if (!bodyTask && !faceTask) throw bodyError || faceError;
    const samples = [];
    for (const url of dataUrls) {
      const image = await decodeReference(url);
      try {
        let body = null, face = null;
        if (bodyTask) {
          const result = bodyTask.detect(image);
          body = estimateShape(result.landmarks?.[0], result.worldLandmarks?.[0], image.width, image.height);
        }
        if (faceTask) face = await analyzeFace(image, faceTask);
        samples.push(body || face ? { modifiers:{ ...body?.modifiers, ...face?.modifiers },
          ratios:{ ...body?.ratios, ...face?.ratios } } : null);
      } finally { image.close(); }
    }
    return fuseReferences(samples);
  } finally { bodyTask?.close(); faceTask?.close(); }
}

export async function analyzeReference(dataUrl) {
  return analyzeReferences([dataUrl]);
}
