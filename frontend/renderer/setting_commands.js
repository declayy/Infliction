const aliases = {
  temperatur:'model.temperature', temperature:'model.temperature', 'top-p':'model.top_p', 'top-k':'model.top_k',
  'globale rundung':'appearance.radius', 'rahmenstärke':'appearance.borderWidth',
  'bildsichtbarkeit':'appearance.backgroundOpacity', weichzeichnung:'appearance.backgroundBlur',
  'overlay-tönung':'appearance.overlayOpacity', effektintensität:'appearance.intensity',
  'explorer-fläche':'appearance.surface.sidebar', 'editor-fläche':'appearance.surface.editor',
  'chat-fläche':'appearance.surface.chat', 'studio-fläche':'appearance.surface.studio'
};

export function parseNumericSetting(text) {
  const command = String(text || '').trim().replace(/[.!]$/, '');
  const match = /^(?:\/setting\s+|setze\s+|set\s+)(.+?)(?:\s+auf\s+|\s+to\s+|\s*=\s*|\s+)(-?\d+(?:[.,]\d+)?)\s*(?:%|px|pixel|prozent)?$/i.exec(command);
  if (!match) return null;
  const label = match[1].trim().toLowerCase();
  const keys = ['model.temperature','model.top_p','model.top_k','appearance.radius','appearance.borderWidth',
    'appearance.backgroundOpacity','appearance.backgroundBlur','appearance.overlayOpacity','appearance.intensity',
    ...['sidebar','editor','chat','studio'].map(x => 'appearance.surface.'+x),
    ...['explorer','editor','studio','topbar'].flatMap(x => ['width','radius'].map(p => 'appearance.edge.'+x+'.'+p))];
  const requested = Object.hasOwn(aliases, label) ? aliases[label] : label;
  const key = keys.find(k => k.toLowerCase() === requested.toLowerCase());
  if (!key) return null;
  return {key, value:Number(match[2].replace(',', '.'))};
}
