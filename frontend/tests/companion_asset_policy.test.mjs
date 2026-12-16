import test from "node:test";
import assert from "node:assert/strict";
import { readdir, readFile, stat } from "node:fs/promises";
import path from "node:path";
import { fileURLToPath } from "node:url";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../renderer/companion");

test("the companion viewer uses bundled Ara3D assets without a CDN exception", async () => {
  const html = await readFile(path.join(root, "companion_viewer.html"), "utf8");
  const policy = html.match(/<meta\s+http-equiv="Content-Security-Policy"\s+content="([^"]+)"/i)?.[1];
  assert.ok(policy, "companion viewer must declare a content security policy");

  const connect = policy.split(";").map((part) => part.trim()).find((part) => part.startsWith("connect-src "));
  assert.equal(connect, "connect-src 'self' blob:");
  assert.doesNotMatch(policy, /https?:\/\//i);

  const data = path.join(root, "vendor/ara3d/data");
  for (const asset of ["base.pack", "targets.pack", "catalog.json"]) {
    assert.ok((await stat(path.join(data, asset))).isFile(), `bundled generator data is missing ${asset}`);
  }
  const workers = await readdir(path.join(root, "vendor/ara3d/assets"));
  assert.ok(workers.some((name) => /^model-worker-.*\.js$/.test(name)), "bundled Ara3D worker is missing");
});
