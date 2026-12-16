export function referenceMotionIntent(text) {
  const command = /^\/avatar-motion(?:\s+([A-Za-z0-9_-]{1,56}))?\s*$/i.exec(text.trim());
  if (command) return {name:command[1] || null};
  if (/beweg|motion|pose|gestik|gesture/i.test(text) &&
      (/nachmach|kopier|imitier|nachahm|mimic|copy|imitate|reproduce|lerne|learn/i.test(text) ||
       /mach.*(?:beweg|pose|gestik).*nach/i.test(text))) return {name:null};
  return null;
}

export function referenceMotionTimes(images) {
  const times = images.map(image => image.referenceTime);
  if (!times.every((t,i) => Number.isFinite(t) && (i === 0 || t > times[i-1]))) return undefined;
  return times.map(t => t-times[0]);
}

export function referenceMotionFiles(images) {
  return images.map((image,index) => {
    const bytes = Uint8Array.from(atob(image.data), char => char.charCodeAt(0));
    const ext = {'image/png':'png','image/jpeg':'jpg','image/webp':'webp'}[image.mimeType];
    if (!ext) throw new Error('Unbekanntes Bildformat.');
    return new File([bytes], 'frame-' + String(index+1).padStart(3,'0') + '.' + ext, {type:image.mimeType});
  });
}
