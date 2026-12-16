// Windows Speech viseme IDs mapped to the five standard VRM vowel expressions.
const shapes = [
  {}, {aa:.7}, {aa:1}, {oh:.9}, {ee:.85}, {er:0,oh:.35,ih:.3},
  {ih:1}, {ou:1}, {oh:1}, {aa:.65,oh:.35}, {oh:.65,ih:.35},
  {aa:.65,ih:.35}, {aa:.25}, {oh:.25}, {ee:.3}, {ih:.2},
  {ou:.25}, {ih:.2}, {}, {aa:.15}, {aa:.2}, {}
];
const vowels = ['aa','ih','ou','ee','oh'];
const empty = () => ({aa:0,ih:0,ou:0,ee:0,oh:0});
function shape(id) {
  const result = empty(), source = shapes[id] || {};
  for (const key of vowels) result[key] = source[key] || 0;
  return result;
}
export function sampleVisemes(events, time) {
  if (!Array.isArray(events) || !events.length || !Number.isFinite(time) || time < 0) return empty();
  let low = 0, high = events.length;
  while (low < high) {
    const mid = (low + high) >>> 1;
    if (events[mid].start <= time) low = mid + 1; else high = mid;
  }
  if (!low) return empty();
  const event = events[low-1], elapsed = time - event.start;
  const duration = Math.max(.025, event.duration || 0);
  if (elapsed >= duration) return empty();
  const current = shape(event.id);
  const previous = low > 1 && events[low-2].start + events[low-2].duration >= event.start - .025
    ? shape(events[low-2].id) : empty();
  const blend = Math.min(1, elapsed / Math.min(.055, duration * .5));
  const release = Math.min(1, (duration - elapsed) / .025);
  for (const key of vowels) current[key] = (previous[key] + (current[key] - previous[key]) * blend) * release;
  return current;
}
