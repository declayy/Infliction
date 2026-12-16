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

export async function recordCommand() {
  const stream = await navigator.mediaDevices.getUserMedia({ audio:true, video:false });
  let recorder;
  try { recorder = new MediaRecorder(stream); }
  catch (error) { stream.getTracks().forEach(track => track.stop()); throw error; }
  const chunks = [];
  let timer;
  const finished = new Promise((resolve, reject) => {
    recorder.ondataavailable = event => { if (event.data.size) chunks.push(event.data); };
    recorder.onerror = event => {
      clearTimeout(timer);
      stream.getTracks().forEach(track => track.stop());
      reject(event.error || new Error('Aufnahme fehlgeschlagen.'));
    };
    recorder.onstop = async () => {
      clearTimeout(timer);
      stream.getTracks().forEach(track => track.stop());
      try { resolve(await toWav(new Blob(chunks, { type:recorder.mimeType }))); }
      catch (error) { reject(error); }
    };
  });
  try {
    recorder.start();
    timer = setTimeout(() => { if (recorder.state === 'recording') recorder.stop(); }, 29000);
  } catch (error) {
    stream.getTracks().forEach(track => track.stop());
    throw error;
  }
  return { finished, stop:() => { if (recorder.state === 'recording') recorder.stop(); } };
}
