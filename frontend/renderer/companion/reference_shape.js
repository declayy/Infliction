import { createLandmarker } from './pose_capture.js';
import { analyzeFace } from './reference_face.js';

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

export async function analyzeReference(dataUrl) {
  const match = /^data:(image\/(?:png|jpeg|webp));base64,([A-Za-z0-9+/=]+)$/.exec(dataUrl);
  if (!match) throw new Error('Ungültiges Referenzbild.');
  const bytes = Uint8Array.from(atob(match[2]), char => char.charCodeAt(0));
  const blob = new Blob([bytes], { type:match[1] });
  const image = await createImageBitmap(blob);
  let landmarker, body = null, face = null, bodyError, faceError;
  try {
    try {
      landmarker = await createLandmarker('IMAGE');
      const result = landmarker.detect(image);
      body = estimateShape(result.landmarks?.[0], result.worldLandmarks?.[0], image.width, image.height);
    } catch (error) {
      bodyError = error;
    } finally { landmarker?.close(); landmarker = null; }
    try { face = await analyzeFace(image); } catch (error) { faceError = error; }
    if (!body && !face && (bodyError || faceError)) throw bodyError || faceError;
    if (!body && !face) return null;
    return { modifiers:{ ...body?.modifiers, ...face?.modifiers }, ratios:{ ...body?.ratios, ...face?.ratios } };
  } finally { landmarker?.close(); image.close(); }
}
