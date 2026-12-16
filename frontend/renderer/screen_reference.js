/* Explicit screen requests only. Monitor numbers follow left-to-right layout. */
export function screenIntent(text) {
  const s=String(text||'').trim().toLowerCase();
  if(!/^(?:\/screen(?:\s|$)|(?:schau|sieh|guck|analysiere|beschreibe|was siehst du|look at|describe|analyze|analyse|what do you see)\b)/i.test(s)) return null;
  if(!/^(?:\/screen(?:\s|$))/i.test(s) && !/bildschirm|monitor|screen|display|desktop/i.test(s)) return null;
  if(/^\/screen(?:\s|$)/i.test(s)) {
    const m=/^\/screen(?:\s+(active|primary|all|[1-9]\d?))?\s*$/i.exec(s);
    return m?{target:m[1]||'active'}:null;
  }
  if(/alle[nrms]?\s+(?:bildschirm|monitor|display)|all\s+(?:screens|monitors|displays)/i.test(s)) return {target:'all'};
  if(/hauptbildschirm|hauptmonitor|primary\s+(?:screen|monitor|display)/i.test(s)) return {target:'primary'};
  const n=/(?:monitor|bildschirm|display|screen)\s*(\d{1,2})\b/i.exec(s);
  return {target:n?String(Number(n[1])):'active'};
}
