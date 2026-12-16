export const SCENE_PRESETS = {
  studio:{key:1.4, fill:.5, rim:.6, keyColor:'#ffeedd', fillColor:'#a78bfa', rimColor:'#06b6d4'},
  warm:{key:1.8, fill:.7, rim:.5, keyColor:'#ffd09a', fillColor:'#f5b5a0', rimColor:'#ffe3bb'},
  cool:{key:1.5, fill:.65, rim:1, keyColor:'#c7e4ff', fillColor:'#7188e6', rimColor:'#75e5ff'},
  dramatic:{key:2.4, fill:.16, rim:1.5, keyColor:'#fff0df', fillColor:'#7760aa', rimColor:'#e35a76'}
};
export const DEFAULT_SCENE = {
  ...SCENE_PRESETS.studio, framing:'full', yaw:0, pitch:0, distance:1, background:'transparent', backgroundImage:null
};
const ranges = {key:[0,8], fill:[0,8], rim:[0,8], yaw:[-180,180], pitch:[-75,75], distance:[.6,3]};
const colors = new Set(['keyColor','fillColor','rimColor','background']);
const frames = new Set(['full','upper','face']);
export function updateSceneSettings(current, patch) {
  if (!patch || typeof patch !== 'object' || Array.isArray(patch)) return null;
  const allowed = new Set(['reset','preset','framing','backgroundImage',...Object.keys(ranges),...colors]);
  if (!Object.keys(patch).length || Object.keys(patch).some(k => !allowed.has(k))) return null;
  let next = {...(patch.reset === true ? DEFAULT_SCENE : current || DEFAULT_SCENE)};
  if ('reset' in patch && typeof patch.reset !== 'boolean') return null;
  if ('preset' in patch) {
    if (!Object.hasOwn(SCENE_PRESETS, patch.preset)) return null;
    Object.assign(next, SCENE_PRESETS[patch.preset]);
  }
  if ('background' in patch && !('backgroundImage' in patch)) next.backgroundImage = null;
  for (const [key,value] of Object.entries(patch)) {
    if (key in ranges) {
      const [min,max] = ranges[key];
      if (!Number.isFinite(value) || value < min || value > max) return null;
      next[key] = value;
    } else if (colors.has(key)) {
      if (!(key === 'background' && value === 'transparent') && !(typeof value === 'string' && /^#[a-f0-9]{6}$/i.test(value))) return null;
      next[key] = value;
    } else if (key === 'framing') {
      if (!frames.has(value)) return null;
      next.framing = value;
    } else if (key === 'backgroundImage') {
      if (value !== null && !(typeof value === 'string' && /^[a-f0-9]{64}$/.test(value))) return null;
      next.backgroundImage = value;
    }
  }
  return next;
}
