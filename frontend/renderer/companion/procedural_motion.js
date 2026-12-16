const TYPES = new Set(['walk', 'run', 'wave', 'nod', 'sit', 'dance', 'idle']);
const DIRECTIONS = new Set(['in_place', 'forward', 'backward', 'left', 'right']);
const clamp = (n, lo, hi) => Math.max(lo, Math.min(hi, n));
const smooth = x => { x = clamp(x, 0, 1); return x * x * (3 - 2 * x); };
const unit = (x, y, z) => {
  const length = Math.hypot(x, y, z) || 1;
  return { x:x/length, y:y/length, z:z/length };
};
const down = (side, angle, spread = 0.12) => unit(side * spread, -Math.cos(angle), Math.sin(angle));

// Directions are in avatar world space, with +Y up and +Z forward.
export function createProceduralMotion(args) {
  const name = String(args?.name || '');
  if (!/^[A-Za-z0-9_-]{1,64}$/.test(name) || !Array.isArray(args?.segments) ||
      args.segments.length < 1 || args.segments.length > 12) throw new Error('Name und 1–12 Bewegungsabschnitte erforderlich.');
  const segments = args.segments.map(segment => {
    const type = String(segment.type || ''), direction = String(segment.direction || 'in_place');
    const duration = Number(segment.duration), tempo = Number(segment.tempo ?? 1);
    const intensity = Number(segment.intensity ?? 0.8);
    if (!TYPES.has(type) || !DIRECTIONS.has(direction) || !Number.isFinite(duration) || duration < 0.5 || duration > 12 ||
        !Number.isFinite(tempo) || tempo < 0.4 || tempo > 3 || !Number.isFinite(intensity) || intensity < 0 || intensity > 1)
      throw new Error('Ungültiger Bewegungsabschnitt.');
    return { type, direction, duration, tempo, intensity };
  });
  if (segments.reduce((n, s) => n + s.duration, 0) > 45) throw new Error('Die Bewegung darf höchstens 45 Sekunden dauern.');
  const frames = [];
  const root = { x:0, y:0, z:0 };
  const dt = 0.05;
  for (const segment of segments) {
    const { type, direction, duration, tempo, intensity } = segment;
    const count = Math.max(2, Math.round(duration / dt));
    const velocity = { x:0, z:0 };
    if (type === 'walk' || type === 'run') {
      const speed = (type === 'run' ? 0.62 : 0.34) * tempo * intensity;
      if (direction === 'forward') velocity.z = speed;
      if (direction === 'backward') velocity.z = -speed;
      if (direction === 'left') velocity.x = speed;
      if (direction === 'right') velocity.x = -speed;
    }
    for (let i = 0; i < count; i++) {
      const time = i * dt, phase = time * tempo * Math.PI * 2;
      const envelope = Math.min(smooth(time / 0.2), smooth((count * dt - time) / 0.2));
      const strength = intensity * envelope;
      const bones = [];
      const add = (bone, direction) => bones.push({ bone, direction });
      let bob = 0, sway = 0;
      const limbs = [];
      for (const side of [1, -1]) {
        const label = side === 1 ? 'Left' : 'Right';
        let leg = 0, knee = 0, arm = 0, spread = 0.14, lift = 0, fore = 0.22, foreSpread = 0.15;
        if (type === 'walk' || type === 'run') {
          leg = side * Math.sin(phase) * (type === 'run' ? 0.95 : 0.55) * strength;
          knee = Math.max(0, side * Math.cos(phase)) * (type === 'run' ? 1.65 : 0.85) * strength;
          arm = -leg * 0.9;
          fore = type === 'run' ? 1.15 * strength : 0.24;
          bob = (type === 'run' ? 0.025 : 0.008) * Math.cos(phase * 2) * strength;
          sway = 0.025 * Math.sin(phase) * strength;
        } else if (type === 'wave' && side === 1) {
          lift = 2.45 * strength;
          spread = 0.72;
          fore = 0.15;
          foreSpread = 0.55 + 0.48 * Math.sin(phase * 1.5) * strength;
        } else if (type === 'sit') {
          const seated = Math.min(smooth(time / 0.5), smooth((count * dt - time) / 0.5)) * intensity;
          leg = 1.45 * seated;
          knee = 1.55 * seated;
          bob = -0.29 * seated;
          arm = 0.4 * seated;
        } else if (type === 'dance') {
          leg = side * Math.sin(phase) * 0.38 * strength;
          knee = (0.18 + 0.16 * Math.cos(phase * 2)) * strength;
          arm = side * Math.cos(phase) * 0.9 * strength;
          spread = 0.3 + 0.55 * strength;
          lift = (0.6 + side * 0.45 * Math.sin(phase)) * strength;
          sway = Math.sin(phase) * 0.07 * strength;
          bob = -0.025 * Math.abs(Math.sin(phase * 2)) * strength;
        }
        limbs.push({ label, side, leg, knee, arm, spread, lift, fore, foreSpread });
      }
      add('Hips', unit(sway, 1, type === 'run' ? 0.12 * strength : 0));
      if (type === 'nod') add('Neck', unit(0, 1, Math.sin(phase) * 0.45 * strength));
      for (const l of limbs) {
        const { label, side, leg, knee, arm, spread, lift, fore, foreSpread } = l;
        const upper = lift ? unit(side * spread, -Math.cos(lift), Math.sin(lift)) : down(side, arm, spread);
        const neutral = down(side, arm + fore, 0.1);
        const wave = unit(side * foreSpread, 0.85, 0.12);
        const lower = type === 'wave' && side === 1
          ? unit(neutral.x * (1-strength) + wave.x * strength,
                 neutral.y * (1-strength) + wave.y * strength,
                 neutral.z * (1-strength) + wave.z * strength) : neutral;
        add(label + 'UpperArm', upper);
        add(label + 'LowerArm', lower);
      }
      for (const l of limbs) {
        add(l.label + 'UpperLeg', down(l.side, l.leg, 0.025));
        add(l.label + 'LowerLeg', down(l.side, l.leg - l.knee, 0.015));
        add(l.label + 'Foot', unit(l.side * 0.02, -0.15, 1));
      }
      frames.push({ duration:dt, root:{ x:root.x + velocity.x * time + sway, y:bob, z:root.z + velocity.z * time }, bones });
    }
    root.x += velocity.x * count * dt;
    root.z += velocity.z * count * dt;
    if (Math.hypot(root.x, root.z) > 3) throw new Error('Die Bewegung überschreitet drei Avatarhöhen Wegstrecke.');
  }
  frames.push({ duration:dt, root:{ ...root, y:0 }, bones:frames.at(-1).bones });
  return { name, description:String(args.description || segments.map(s => s.type).join(', ')).slice(0, 400),
    sourceHeight:1, frames, fade:0.18, keepRoot:true };
}
