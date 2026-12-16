import { FilesetResolver, PoseLandmarker } from './vendor/mediapipe/vision_bundle.mjs';

const wasmPath = new URL('./vendor/mediapipe/wasm', import.meta.url).href;
const modelPath = new URL('./vendor/mediapipe/pose_landmarker_full.task', import.meta.url).href;
import {frameFromPose, rootMotionFromHipSamples, smoothPoseSamples} from './pose_math.js';
import {createHandLandmarker, fingerBonesFromHands} from './hand_capture.js';
import {createExpressionLandmarker, expressionFromFace, faceMorphsFromResult} from './expression_capture.js';

function captureFrame(bodyResult,handResult,faceResult,aspect) {
  const pose=frameFromPose(bodyResult);
  if(pose) {
    pose.bones.push(...fingerBonesFromHands(handResult,bodyResult.landmarks?.[0],aspect));
    const expressions=expressionFromFace(faceResult,bodyResult.landmarks?.[0],aspect);
    if(expressions) {
      pose.expressions=expressions;
      pose.faceMorphs=faceMorphsFromResult(faceResult);
    }
  }
  return pose;
}

function waitForVideo(video, event) {
  return new Promise((resolve, reject) => {
    const cleanup = () => { video.removeEventListener(event, done); video.removeEventListener('error', fail); };
    const done = () => { cleanup(); resolve(); };
    const fail = () => { cleanup(); reject(new Error('Video konnte nicht dekodiert werden.')); };
    video.addEventListener(event, done, { once:true });
    video.addEventListener('error', fail, { once:true });
  });
}

export async function createLandmarker(runningMode, options = {}) {
  const fileset = await FilesetResolver.forVisionTasks(wasmPath);
  return PoseLandmarker.createFromOptions(fileset, {
    baseOptions:{ modelAssetPath:modelPath, delegate:'CPU' }, runningMode, numPoses:1,
    minPoseDetectionConfidence:0.5, minPosePresenceConfidence:0.5, minTrackingConfidence:0.5,
    outputSegmentationMasks:options.outputSegmentationMasks === true,
  });
}
function buildMotion(samples, fileName, sampled, interval = 0) {
  if (samples.length < 2) throw new Error('Zu wenige sichtbare Körperposen erkannt. Der ganze Körper sollte im Bild sein.');
  if (interval > 0) samples = smoothPoseSamples(samples, Math.min(.35, interval * 1.65));
  const roots = rootMotionFromHipSamples(samples);
  const frames = samples.map((sample, index) => ({
    duration:Math.max(0.01, index + 1 < samples.length ? samples[index + 1].time - sample.time : 0.1),
    root:roots[index],
    bones:sample.bones,
    ...(sample.expressions ? {expressions:sample.expressions} : {}),
    ...(sample.faceMorphs ? {faceMorphs:sample.faceMorphs} : {}),
  }));
  const stem = String(fileName || 'video').replace(/\.[^.]+$/, '').replace(/[^A-Za-z0-9_-]+/g, '_').slice(0, 56) || 'video';
  return { name:`pose_${stem}`, description:`Pose Capture aus ${fileName}`, sourceHeight:1, frames, detected:samples.length, sampled };
}

export async function capturePoseMotion(file, onProgress = () => {}) {
  if (!file || file.size > 64 * 1024 * 1024) throw new Error('Das Video darf höchstens 64 MiB groß sein.');
  const url = URL.createObjectURL(file), video = document.createElement('video');
  video.muted = true;
  video.preload = 'auto';
  let landmarker, hands, face;
  try {
    const loaded = waitForVideo(video, 'loadeddata');
    video.src = url;
    await loaded;
    if (!Number.isFinite(video.duration) || video.duration < 0.2 || video.duration > 120) throw new Error('Für Motion Capture muss das Video 0,2 bis 120 Sekunden lang sein.');
    onProgress('Lade lokale Pose-Erkennung …');
    landmarker = await createLandmarker('VIDEO');
    hands = await createHandLandmarker('VIDEO');
    face = await createExpressionLandmarker('VIDEO');
    const count = Math.min(600, Math.max(2, Math.ceil(video.duration * 15)));
    const samples = [];
    const end = Math.max(0, video.duration - 0.002);
    for (let index = 0; index < count; index++) {
      const time = end * index / (count - 1);
      if (Math.abs(video.currentTime - time) > 0.0001) {
        const seeked = waitForVideo(video, 'seeked');
        video.currentTime = time;
        await seeked;
      }
      const timestamp=Math.max(index, Math.round(time * 1000));
      const pose = captureFrame(landmarker.detectForVideo(video,timestamp),
        hands.detectForVideo(video,timestamp),face.detectForVideo(video,timestamp),video.videoWidth/video.videoHeight);
      if (pose) {
        pose.hipImage.x *= video.videoWidth / video.videoHeight;
        pose.hipImage.z *= video.videoWidth / video.videoHeight;
        samples.push({ time, ...pose });
      }
      if (index % 10 === 0) {
        onProgress(`Erkenne Gelenke … ${Math.round(index / count * 100)} %`);
        await new Promise(resolve => setTimeout(resolve, 0));
      }
    }
    return buildMotion(samples, file.name, count, end / (count - 1));
  } finally {
    landmarker?.close();
    hands?.close();
    face?.close();
    video.removeAttribute('src');
    video.load();
    URL.revokeObjectURL(url);
  }
}

export async function capturePoseImages(files, onProgress = () => {}, options = {}) {
  const images = Array.from(files || []).sort((a, b) => a.name.localeCompare(b.name, undefined, { numeric:true }));
  if (images.length < 2 || images.length > 60 || images.some(file => !['image/png','image/jpeg','image/webp'].includes(file.type) || file.size > 8 * 1024 * 1024)) {
    throw new Error('Wähle 2 bis 60 PNG-, JPEG- oder WebP-Bilder mit höchstens 8 MiB je Bild.');
  }
  let landmarker, hands, face;
  try {
    onProgress('Lade lokale Pose-Erkennung …');
    landmarker = await createLandmarker('IMAGE');
    hands = await createHandLandmarker('IMAGE');
    face = await createExpressionLandmarker('IMAGE');
    const samples = [];
    for (let index = 0; index < images.length; index++) {
      const bitmap = await createImageBitmap(images[index]);
      try {
        const pose = captureFrame(landmarker.detect(bitmap),hands.detect(bitmap),face.detect(bitmap),bitmap.width/bitmap.height);
        if (pose) {
          pose.hipImage.x *= bitmap.width / bitmap.height;
          pose.hipImage.z *= bitmap.width / bitmap.height;
          samples.push({ time:options.times?.[index] ?? index * 0.25, ...pose });
        }
      } finally { bitmap.close(); }
      onProgress(`Erkenne Gelenke … ${index + 1}/${images.length}`);
      await new Promise(resolve => setTimeout(resolve, 0));
    }
    return buildMotion(samples, options.name || images[0].name.replace(/\d+\.[^.]+$/, '') || 'Bilder', images.length);
  } finally { landmarker?.close(); hands?.close(); face?.close(); }
}
