import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs/promises';
import os from 'node:os';
import path from 'node:path';
import exporter from '../avatar_export_file.cjs';

test('writes a valid GLB once without overwriting existing files',async()=>{
  const dir=await fs.mkdtemp(path.join(os.tmpdir(),'infliction-export-'));
  try {
    const file=path.join(dir,'avatar.glb'), bytes=Buffer.alloc(12);
    bytes.write('glTF');bytes.writeUInt32LE(2,4);bytes.writeUInt32LE(12,8);
    const data=bytes.toString('base64');
    assert.equal((await exporter.writeAvatarExport(file,data)).bytes,12);
    await assert.rejects(exporter.writeAvatarExport(file,data),{code:'EEXIST'});
    assert.deepEqual(await fs.readFile(file),bytes);
    await assert.rejects(exporter.writeAvatarExport('relative.glb',data),/absoluter/);
    await assert.rejects(exporter.writeAvatarExport(path.join(dir,'bad.glb'),'AAAA'),/Ungültige GLB/);
  } finally {await fs.rm(dir,{recursive:true,force:true});}
});