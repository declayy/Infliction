// Energy-based endpoint detection. Times are seconds.
export class VoiceActivityDetector {
  constructor() {
    this.elapsed = 0; this.noise = 0.004; this.attack = 0; this.silence = 0; this.started = false;
  }
  update(rms, dt) {
    dt = Math.max(0, Math.min(0.2, Number(dt) || 0));
    rms = Number.isFinite(rms) ? Math.max(0, rms) : 0;
    this.elapsed += dt;
    const threshold = Math.max(0.012, Math.min(0.05, this.noise * 3));
    const loud = rms >= threshold;
    if (!this.started) {
      if (loud) this.attack += dt;
      else {
        this.attack = 0;
        this.noise += (rms - this.noise) * Math.min(1, dt * 0.5);
      }
      if (this.attack >= 0.2) { this.started = true; this.silence = 0; }
      if (this.elapsed >= 15 && !this.started) return 'timeout';
    } else {
      this.silence = loud ? 0 : this.silence + dt;
      if (this.silence >= 0.9) return 'speech';
    }
    return this.elapsed >= 28 ? (this.started ? 'speech' : 'timeout') : null;
  }
}
