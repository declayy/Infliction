const fs = require('node:fs/promises');
const path = require('node:path');

async function writeAvatarExport(filePath, base64) {
  if (typeof filePath !== 'string' || !path.isAbsolute(filePath) || path.extname(filePath).toLowerCase() !== '.glb')
    throw new Error('Ein absoluter Pfad mit .glb-Endung ist erforderlich.');
  if (typeof base64 !== 'string' || base64.length > 360 * 1024 * 1024)
    throw new Error('GLB fehlt oder ist zu groß.');
  const bytes = Buffer.from(base64, 'base64');
  if (bytes.length < 12 || bytes.length > 250 * 1024 * 1024 ||
      bytes.toString('ascii', 0, 4) !== 'glTF' || bytes.readUInt32LE(4) !== 2 ||
      bytes.readUInt32LE(8) !== bytes.length) throw new Error('Ungültige GLB-Datei.');
  await fs.writeFile(filePath, bytes, {flag:'wx'});
  return {path:filePath, bytes:bytes.length};
}
module.exports = {writeAvatarExport};
