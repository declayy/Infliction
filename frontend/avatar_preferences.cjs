const fs = require('node:fs/promises');
const path = require('node:path');

function createAvatarPreferenceStore(userDataPath) {
  const writes = new Map();
  function fileFor(id) {
    if (typeof id !== 'string' || !/^[a-f0-9]{64}$/.test(id)) throw new Error('Ungültige Avatar-ID.');
    return path.join(userDataPath(), 'companion-preferences', id + '.json');
  }
  async function get(id) {
    const file = fileFor(id);
    await writes.get(id)?.catch(() => {});
    try { return JSON.parse(await fs.readFile(file, 'utf8')); }
    catch (error) { if (error.code === 'ENOENT') return null; throw error; }
  }
  async function save(id, preferences) {
    const file = fileFor(id);
    if (!preferences || typeof preferences !== 'object' || Array.isArray(preferences)) throw new Error('Ungültige Avatar-Einstellungen.');
    const json = JSON.stringify(preferences);
    if (json.length > 262144) throw new Error('Avatar-Einstellungen sind zu groß.');
    const write = (writes.get(id) || Promise.resolve()).catch(() => {}).then(async () => {
      await fs.mkdir(path.dirname(file), { recursive:true });
      const temporary = file + '.tmp';
      try {
        await fs.writeFile(temporary, json, 'utf8');
        await fs.rename(temporary, file);
      } finally { await fs.unlink(temporary).catch(() => {}); }
    });
    writes.set(id, write);
    try { await write; return true; }
    finally { if (writes.get(id) === write) writes.delete(id); }
  }
  return { get, save };
}
module.exports = { createAvatarPreferenceStore };
