import { sampleVisemes } from './visemes.js';
let active = null;
let generation = 0;

export function stopSpeech() {
  generation++;
  const previous = active;
  active = null;
  if (!previous) return;
  previous.abort.abort();
  cancelAnimationFrame(previous.frame);
  if (previous.source) {
    previous.source.onended = null;
    try { previous.source.stop(); } catch (_) {}
  }
  previous.level(null);
  previous.viseme?.(null);
  previous.finish?.();
  if (previous.context) void previous.context.close().catch(() => {});
}

export async function speakCompanion(text, language, onLevel, onViseme) {
  stopSpeech();
  const id = generation;
  const current = { abort:new AbortController(), level:onLevel, viseme:onViseme, frame:0 };
  active = current;
  try {
    const options = {
      method:'POST', headers:{ 'Content-Type':'application/json' },
      body:JSON.stringify({ text, language }), signal:current.abort.signal
    };
    let response = await fetch('/api/companion/speech/synthesize-timed', options);
    let visemes = [], bytes;
    if (response.ok) {
      const data = await response.json();
      visemes = Array.isArray(data.visemes) ? data.visemes : [];
      bytes = Uint8Array.from(atob(data.audio), char => char.charCodeAt(0)).buffer;
    } else {
      response = await fetch('/api/companion/speech/synthesize', options);
    }
    if (!response.ok) {
      let detail = 'Windows-Sprachausgabe fehlgeschlagen.';
      try { detail = (await response.json()).detail || detail; } catch (_) {}
      throw new Error(detail);
    }
    bytes ||= await response.arrayBuffer();
    if (id !== generation) return;
    const context = current.context = new AudioContext();
    const audio = await context.decodeAudioData(bytes);
    if (id !== generation) return;
    await context.resume();
    if (id !== generation) return;
    const source = current.source = context.createBufferSource();
    const analyser = context.createAnalyser();
    analyser.fftSize = 512;
    const samples = new Float32Array(analyser.fftSize);
    source.buffer = audio;
    source.connect(analyser);
    analyser.connect(context.destination);
    let last = 0, lastViseme = -Infinity, level = 0, started = 0;
    function tick(now) {
      if (id !== generation) return;
      if (visemes.length && now - lastViseme >= 30) {
        onViseme?.(sampleVisemes(visemes, context.currentTime - started));
        lastViseme = now;
      }
      if (now - last >= 50) {
        analyser.getFloatTimeDomainData(samples);
        const rms = Math.sqrt(samples.reduce((sum, value) => sum + value * value, 0) / samples.length);
        level += (Math.min(1, rms * 9) - level) * 0.65;
        onLevel(level);
        last = now;
      }
      current.frame = requestAnimationFrame(tick);
    }
    source.onended = () => { if (id === generation) stopSpeech(); };
    started = context.currentTime;
    source.start();
    current.frame = requestAnimationFrame(tick);
    await new Promise(resolve => { current.finish = resolve; });
  } catch (error) {
    if (id !== generation) return;
    stopSpeech();
    throw error;
  }
}
