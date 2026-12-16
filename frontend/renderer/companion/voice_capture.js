import { VoiceActivityDetector } from './voice_activity.js';

// Short microphone recordings encoded as 16 kHz mono PCM for local whisper.cpp.
async function toWav(blob) {
  const context = new AudioContext();
  try {
    const decoded = await context.decodeAudioData(await blob.arrayBuffer());
    const length = Math.min(16000 * 30, Math.round(decoded.duration * 16000));
    if (!length) throw new Error('Die Aufnahme ist leer.');
    const offline = new OfflineAudioContext(1, length, 16000);
    const source = offline.createBufferSource();
    source.buffer = decoded;
    source.connect(offline.destination);
    source.start();
    const samples = (await offline.startRendering()).getChannelData(0);
    const buffer = new ArrayBuffer(44 + samples.length * 2);
    const view = new DataView(buffer);
    const tag = (offset, value) => [...value].forEach((char, i) => view.setUint8(offset + i, char.charCodeAt(0)));
    tag(0, 'RIFF'); view.setUint32(4, 36 + samples.length * 2, true);
    tag(8, 'WAVE'); tag(12, 'fmt '); view.setUint32(16, 16, true);
    view.setUint16(20, 1, true); view.setUint16(22, 1, true);
    view.setUint32(24, 16000, true); view.setUint32(28, 32000, true);
    view.setUint16(32, 2, true); view.setUint16(34, 16, true);
    tag(36, 'data'); view.setUint32(40, samples.length * 2, true);
    samples.forEach((value, i) => {
      const sample = Math.max(-1, Math.min(1, value));
      view.setInt16(44 + i * 2, sample < 0 ? sample * 32768 : sample * 32767, true);
    });
    return new Blob([buffer], { type:'audio/wav' });
  } finally { await context.close(); }
}

export async function recordCommand({ auto = false, signal, onSpeech } = {}) {
  const stream = await navigator.mediaDevices.getUserMedia({ audio:true, video:false });
  if (signal?.aborted) { stream.getTracks().forEach(track => track.stop()); return { finished:Promise.resolve(null), stop() {} }; }
  let recorder;
  try { recorder = new MediaRecorder(stream); }
  catch (error) { stream.getTracks().forEach(track => track.stop()); throw error; }
  const chunks = [];
  let timer, monitor, audioContext, cancelled = false, noSpeech = false;
  const stop = () => { if (recorder.state === 'recording') recorder.stop(); };
  const cancel = () => { cancelled = true; stop(); };
  const cleanup = () => {
    clearTimeout(timer); clearInterval(monitor);
    signal?.removeEventListener('abort', cancel);
    stream.getTracks().forEach(track => track.stop());
    if (audioContext) void audioContext.close().catch(() => {});
  };
  const finished = new Promise((resolve, reject) => {
    recorder.ondataavailable = event => { if (event.data.size) chunks.push(event.data); };
    recorder.onerror = event => {
      cleanup();
      reject(event.error || new Error('Aufnahme fehlgeschlagen.'));
    };
    recorder.onstop = async () => {
      cleanup();
      if (cancelled || noSpeech) { resolve(null); return; }
      try { resolve(await toWav(new Blob(chunks, { type:recorder.mimeType }))); }
      catch (error) { reject(error); }
    };
  });
  try {
    if (auto) {
      audioContext = new AudioContext();
      await audioContext.resume();
      const source = audioContext.createMediaStreamSource(stream), analyser = audioContext.createAnalyser();
      analyser.fftSize = 1024;
      source.connect(analyser);
      const samples = new Float32Array(analyser.fftSize), detector = new VoiceActivityDetector();
      let last = performance.now(), notified = false;
      monitor = setInterval(() => {
        const now = performance.now(), dt = (now-last)/1000; last = now;
        analyser.getFloatTimeDomainData(samples);
        const rms = Math.sqrt(samples.reduce((sum,v) => sum + v*v, 0) / samples.length);
        const result = detector.update(rms, dt);
        if (detector.started && !notified) { notified = true; onSpeech?.(); }
        if (result) { noSpeech = result === 'timeout'; stop(); }
      }, 50);
    }
    recorder.start();
    signal?.addEventListener('abort', cancel, { once:true });
    if (signal?.aborted) cancel();
    timer = setTimeout(stop, 29000);
  } catch (error) {
    cleanup();
    throw error;
  }
  return { finished, stop };
}
