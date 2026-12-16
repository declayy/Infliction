import { FilesetResolver, FaceLandmarker } from './vendor/mediapipe/vision_bundle.mjs';

const wasmPath = new URL('./vendor/mediapipe/wasm', import.meta.url).href;
const modelPath = new URL('./vendor/mediapipe/face_landmarker.task', import.meta.url).href;
const bounded = value => Math.round(Math.max(-0.45, Math.min(0.45, value)) * 100) / 100 || 0;

// Project measurements onto the eye line to reduce the effect of image roll.
// These are starting values for Ara modifiers, not a reconstruction of facial geometry.
export function estimateFace(points, width, height) {
  const ids = [10, 152, 234, 454, 33, 133, 362, 263, 98, 327, 61, 291, 1];
  if (!Array.isArray(points) || !width || !height || !ids.every(i =>
    points[i] && Number.isFinite(points[i].x) && Number.isFinite(points[i].y))) return null;
  const p = i => ({ x:points[i].x * width, y:points[i].y * height });
  const a = p(33), b = p(263), dx = b.x - a.x, dy = b.y - a.y;
  const span = Math.hypot(dx, dy);
  if (span < 12) return null;
  const u = { x:dx/span, y:dy/span }, v = { x:-u.y, y:u.x };
  const distance = (i, j, axis) => Math.abs((p(i).x-p(j).x)*axis.x + (p(i).y-p(j).y)*axis.y);
  const faceWidth = distance(234, 454, u), faceHeight = distance(10, 152, v);
  if (faceWidth < 20 || faceHeight < 25) return null;
  const nose = p(1), left = p(234), right = p(454);
  const leftN = Math.hypot(nose.x-left.x, nose.y-left.y), rightN = Math.hypot(nose.x-right.x, nose.y-right.y);
  if (Math.min(leftN, rightN) / Math.max(leftN, rightN) < 0.58) return null;
  const eye = (distance(33,133,u) + distance(362,263,u)) / 2 / faceWidth;
  const noseWidth = distance(98,327,u) / faceWidth;
  const mouthWidth = distance(61,291,u) / faceWidth;
  const aspect = faceWidth / faceHeight;
  return {
    modifiers: {
      'head/head-scale-horiz':bounded((aspect - 0.72) * 1.8),
      'eyes/eye-scale':bounded((eye - 0.19) * 3),
      'nose/nose-scale-horiz':bounded((noseWidth - 0.25) * 2.5),
      'mouth/mouth-scale-horiz':bounded((mouthWidth - 0.38) * 2.5),
    },
    ratios:{ faceWidthToHeight:+aspect.toFixed(2), eyeWidthToFace:+eye.toFixed(2),
      noseWidthToFace:+noseWidth.toFixed(2), mouthWidthToFace:+mouthWidth.toFixed(2) }
  };
}

export async function createFaceLandmarker() {
  const fileset = await FilesetResolver.forVisionTasks(wasmPath);
  return FaceLandmarker.createFromOptions(fileset, {
    baseOptions:{ modelAssetPath:modelPath, delegate:'CPU' }, runningMode:'IMAGE', numFaces:1,
    minFaceDetectionConfidence:0.5, minFacePresenceConfidence:0.5
  });
}

export async function analyzeFace(image, existingTask) {
  const task = existingTask || await createFaceLandmarker();
  try { return estimateFace(task.detect(image).faceLandmarks?.[0], image.width, image.height); }
  finally { if (!existingTask) task.close(); }
}
