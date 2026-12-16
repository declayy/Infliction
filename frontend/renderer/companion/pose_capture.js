import { FilesetResolver, PoseLandmarker } from './vendor/mediapipe/vision_bundle.mjs';

const wasmPath = new URL('./vendor/mediapipe/wasm', import.meta.url).href;
const modelPath = new URL('./vendor/mediapipe/pose_landmarker_full.task', import.meta.url).href;
const limbPairs = [
  ['LeftUpperArm', 11, 13], ['LeftLowerArm', 13, 15],
  ['RightUpperArm', 12, 14], ['RightLowerArm', 14, 16],
  ['LeftUpperLeg', 23, 25], ['LeftLowerLeg', 25, 27], ['LeftFoot', 27, 31],
  ['RightUpperLeg', 24, 26], ['RightLowerLeg', 26, 28], ['RightFoot', 28, 32],
];

function midpoint(a, b) {
  return { x:(a.x + b.x) / 2, y:(a.y + b.y) / 2, z:(a.z + b.z) / 2 };
}
function direction(a, b) {
  const x = b.x - a.x, y = a.y - b.y, z = a.z - b.z;
  const length = Math.hypot(x, y, z);
  return length > 1e-5 ? { x:x / length, y:y / length, z:z / length } : null;
}
function visible(point) { return point && (point.visibility ?? 1) >= 0.45; }
export function frameFromPose(result) {
  const points = result.worldLandmarks?.[0], image = result.landmarks?.[0];
  if (!points || !image || ![11, 12, 23, 24].every(i => visible(points[i]))) return null;
  const hips = midpoint(points[23], points[24]), shoulders = midpoint(points[11], points[12]);
  const torso = direction(hips, shoulders);
  if (!torso) return null;
  const bones = [{ bone:'Hips', direction:torso }];
  for (const [bone, from, to] of limbPairs) {
    if (!visible(points[from]) || !visible(points[to])) continue;
    const vector = direction(points[from], points[to]);
    if (vector) bones.push({ bone, direction:vector });
  }
  const hipImage = midpoint(image[23], image[24]);
  const visibleY = [0, 27, 28, 31, 32].filter(i => visible(image[i])).map(i => image[i].y);
  const height = visibleY.length > 1 ? Math.max(...visibleY) - Math.min(...visibleY) : 0;
  return { bones, hipImage, height };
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

export async function createLandmarker(runningMode) {
  const fileset = await FilesetResolver.forVisionTasks(wasmPath);
  return PoseLandmarker.createFromOptions(fileset, {
    baseOptions:{ modelAssetPath:modelPath, delegate:'CPU' }, runningMode, numPoses:1,
    minPoseDetectionConfidence:0.5, minPosePresenceConfidence:0.5, minTrackingConfidence:0.5,
  });
}
function buildMotion(samples, fileName, sampled) {
  if (samples.length < 2) throw new Error('Zu wenige sichtbare Körperposen erkannt. Der ganze Körper sollte im Bild sein.');
  const origin = samples[0].hipImage;
  const height = Math.max(0.1, samples[0].height || 0.6);
  const frames = samples.map((sample, index) => ({
    duration:Math.max(0.01, index + 1 < samples.length ? samples[index + 1].time - sample.time : 0.1),
    root:{ x:(sample.hipImage.x - origin.x) / height, y:-(sample.hipImage.y - origin.y) / height, z:0 },
    bones:sample.bones,
  }));
  const stem = String(fileName || 'video').replace(/\.[^.]+$/, '').replace(/[^A-Za-z0-9_-]+/g, '_').slice(0, 56) || 'video';
  return { name:`pose_${stem}`, description:`Pose Capture aus ${fileName}`, sourceHeight:1, frames, detected:samples.length, sampled };
}

export async function capturePoseMotion(file, onProgress = () => {}) {
  if (!file || file.size > 64 * 1024 * 1024) throw new Error('Das Video darf höchstens 64 MiB groß sein.');
  const url = URL.createObjectURL(file), video = document.createElement('video');
  video.muted = true;
  video.preload = 'auto';
  let landmarker;
  try {
    const loaded = waitForVideo(video, 'loadeddata');
    video.src = url;
    await loaded;
    if (!Number.isFinite(video.duration) || video.duration < 0.2 || video.duration > 60) throw new Error('Für Motion Capture muss das Video 0,2 bis 60 Sekunden lang sein.');
    onProgress('Lade lokale Pose-Erkennung …');
    landmarker = await createLandmarker('VIDEO');
    const count = Math.min(600, Math.max(2, Math.ceil(video.duration * 10)));
    const samples = [];
    const end = Math.max(0, video.duration - 0.002);
    for (let index = 0; index < count; index++) {
      const time = end * index / (count - 1);
      if (Math.abs(video.currentTime - time) > 0.0001) {
        const seeked = waitForVideo(video, 'seeked');
        video.currentTime = time;
        await seeked;
      }
      const pose = frameFromPose(landmarker.detectForVideo(video, Math.max(index, Math.round(time * 1000))));
      if (pose) {
        pose.hipImage.x *= video.videoWidth / video.videoHeight;
        samples.push({ time, ...pose });
      }
      if (index % 10 === 0) {
        onProgress(`Erkenne Gelenke … ${Math.round(index / count * 100)} %`);
        await new Promise(resolve => setTimeout(resolve, 0));
      }
    }
    return buildMotion(samples, file.name, count);
  } finally {
    landmarker?.close();
    video.removeAttribute('src');
    video.load();
    URL.revokeObjectURL(url);
  }
}

export async function capturePoseImages(files, onProgress = () => {}) {
  const images = Array.from(files || []).sort((a, b) => a.name.localeCompare(b.name, undefined, { numeric:true }));
  if (images.length < 2 || images.length > 60 || images.some(file => !['image/png','image/jpeg','image/webp'].includes(file.type) || file.size > 8 * 1024 * 1024)) {
    throw new Error('Wähle 2 bis 60 PNG-, JPEG- oder WebP-Bilder mit höchstens 8 MiB je Bild.');
  }
  let landmarker;
  try {
    onProgress('Lade lokale Pose-Erkennung …');
    landmarker = await createLandmarker('IMAGE');
    const samples = [];
    for (let index = 0; index < images.length; index++) {
      const bitmap = await createImageBitmap(images[index]);
      try {
        const pose = frameFromPose(landmarker.detect(bitmap));
        if (pose) {
          pose.hipImage.x *= bitmap.width / bitmap.height;
          samples.push({ time:index * 0.25, ...pose });
        }
      } finally { bitmap.close(); }
      onProgress(`Erkenne Gelenke … ${index + 1}/${images.length}`);
      await new Promise(resolve => setTimeout(resolve, 0));
    }
    return buildMotion(samples, images[0].name.replace(/\d+\.[^.]+$/, '') || 'Bilder', images.length);
  } finally { landmarker?.close(); }
}
