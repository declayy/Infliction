const fs = require('node:fs/promises');
const path = require('node:path');
const crypto = require('node:crypto');
const MAX_BYTES = 16 * 1024 * 1024;
function imageType(bytes) {
  if (bytes.length >= 8 && bytes.subarray(0,8).equals(Buffer.from([137,80,78,71,13,10,26,10]))) return 'image/png';
  if (bytes.length >= 3 && bytes[0] === 255 && bytes[1] === 216 && bytes[2] === 255) return 'image/jpeg';
  if (bytes.length >= 12 && bytes.toString('ascii',0,4) === 'RIFF' && bytes.toString('ascii',8,12) === 'WEBP') return 'image/webp';
  return null;
}
function createSceneImageStore(userDataPath) {
  const root = () => path.join(userDataPath(), 'companion-scenes');
  async function add(filePath) {
    if (typeof filePath !== 'string' || !path.isAbsolute(filePath)) throw new Error('Absoluten Bildpfad angeben.');
    const stat = await fs.stat(filePath);
    if (!stat.isFile() || stat.size > MAX_BYTES) throw new Error('Bild fehlt oder überschreitet 16 MiB.');
    const bytes = await fs.readFile(filePath);
    if (bytes.length > MAX_BYTES || !imageType(bytes)) throw new Error('PNG, JPEG oder WebP erforderlich.');
    const id = crypto.createHash('sha256').update(bytes).digest('hex');
    await fs.mkdir(root(), {recursive:true});
    await fs.writeFile(path.join(root(), id), bytes);
    return id;
  }
  async function get(id) {
    if (typeof id !== 'string' || !/^[a-f0-9]{64}$/.test(id)) throw new Error('Ungültige Bild-ID.');
    const file = path.join(root(), id), stat = await fs.stat(file);
    if (!stat.isFile() || stat.size > MAX_BYTES) throw new Error('Ungültiges Szenenbild.');
    const bytes = await fs.readFile(file), mime = imageType(bytes);
    if (!mime) throw new Error('Ungültiges Szenenbild.');
    return {mime, base64:bytes.toString('base64')};
  }
  return {add, get};
}
module.exports = {createSceneImageStore, imageType};
