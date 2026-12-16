const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const os = require('node:os');
const path = require('node:path');
const {createAvatarPreferenceStore} = require('../avatar_preferences.cjs');

test('avatar preferences survive restart and remain separate per model', async t => {
  const root = await fs.mkdtemp(path.join(os.tmpdir(), 'infliction-prefs-'));
  t.after(() => fs.rm(root, {recursive:true, force:true}));
  const a = 'a'.repeat(64), b = 'b'.repeat(64);
  const store = createAvatarPreferenceStore(() => root);
  assert.equal(await store.get(a), null);
  await Promise.all([store.save(a, {selectedOutfit:'casual'}), store.save(a, {selectedOutfit:'formal'}),
    store.save(b, {characterConfig:{Morphs:{Smile:0.5}}})]);
  const restarted = createAvatarPreferenceStore(() => root);
  assert.deepEqual(await restarted.get(a), {selectedOutfit:'formal'});
  assert.deepEqual(await restarted.get(b), {characterConfig:{Morphs:{Smile:0.5}}});
  await assert.rejects(restarted.get('../escape'));
  await assert.rejects(restarted.save(a, []));
});
