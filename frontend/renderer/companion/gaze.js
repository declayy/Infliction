const clamp = (x, lo, hi) => Math.max(lo, Math.min(hi, x));
const offsets = {
  camera:[0,0], left:[0.8,0], right:[-0.8,0], up:[0,0.7], down:[0,-0.7], away:[0.9,0.3]
};

// Coordinates are relative to the viewer's screen. Time is measured in seconds.
export class GazeController {
  constructor() {
    this.target = 'camera'; this.remaining = null;
    this.x = 0; this.y = 0; this.pointer = null;
  }
  set(target, duration) {
    if (target !== 'cursor' && !Object.hasOwn(offsets, target)) return false;
    if (duration != null && (!Number.isFinite(duration) || duration < 0.1 || duration > 300)) return false;
    this.target = target; this.remaining = duration ?? null;
    return true;
  }
  point(x, y) {
    if (Number.isFinite(x) && Number.isFinite(y)) this.pointer = [clamp(x,-1,1), clamp(y,-1,1)];
  }
  update(dt, headX = 0, headY = 0) {
    dt = clamp(Number(dt) || 0, 0, 0.1);
    if (this.remaining !== null) {
      this.remaining -= dt;
      if (this.remaining <= 0) { this.target = 'camera'; this.remaining = null; }
    }
    let desired = offsets[this.target] || [0,0];
    if (this.target === 'cursor' && this.pointer) {
      desired = [clamp((this.pointer[0]-headX)*1.5,-1,1), clamp((this.pointer[1]-headY)*1.5,-1,1)];
    }
    const blend = 1 - Math.exp(-7 * dt);
    this.x += (desired[0] - this.x) * blend;
    this.y += (desired[1] - this.y) * blend;
    return { x:this.x, y:this.y };
  }
}
