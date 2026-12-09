const test = require("node:test");
const assert = require("node:assert/strict");
const { EventEmitter } = require("node:events");
const { stopBackendBeforeQuit } = require("../backend_shutdown.cjs");

test("Electron waits for the backend process tree to exit before quitting", async () => {
  const child = new EventEmitter();
  child.pid = 1234;
  child.exitCode = null;
  child.killed = false;
  child.kill = () => { child.killed = true; };
  let command;
  let quitCount = 0;
  let prevented = false;
  const app = { quit: () => { quitCount += 1; } };
  const event = { preventDefault: () => { prevented = true; } };
  const spawn = (cmd, args, options) => {
    command = { cmd, args, options };
    const killer = new EventEmitter();
    setImmediate(() => {
      child.exitCode = 0;
      child.emit("exit", 0);
      killer.emit("exit", 0);
    });
    return killer;
  };

  stopBackendBeforeQuit({ app, event, child, spawnProcess: spawn, platform: "win32" });
  await new Promise((resolve) => setImmediate(resolve));

  assert.equal(prevented, true);
  assert.equal(quitCount, 1);
  assert.equal(child.killed, false);
  assert.equal(command.cmd, "taskkill");
  assert.deepEqual(command.args, ["/pid", "1234", "/f", "/t"]);
  prevented = false;
  assert.equal(
    stopBackendBeforeQuit({ app, event, child, spawnProcess: spawn, platform: "win32" }),
    false,
  );
  assert.equal(prevented, false);
});

test("graceful shutdown is attempted first and avoids force-killing its child tree", async () => {
  const child = new EventEmitter();
  child.pid = 1200;
  child.exitCode = null;
  let quitCount = 0;
  let taskkillCount = 0;
  let finish;
  const quit = new Promise((resolve) => { finish = resolve; });
  const spawn = () => {
    taskkillCount += 1;
    return new EventEmitter();
  };
  const gracefulShutdown = async () => {
    child.exitCode = 0;
    child.emit("exit", 0);
  };

  stopBackendBeforeQuit({
    app: { quit: () => { quitCount += 1; finish(); } },
    event: { preventDefault() {} }, child, spawnProcess: spawn,
    platform: "win32", gracefulShutdown,
  });
  await quit;

  assert.equal(quitCount, 1);
  assert.equal(taskkillCount, 0);
});

test("repeated quit events do not start duplicate backend terminators", async () => {
  const child = new EventEmitter();
  child.pid = 42;
  child.exitCode = null;
  let spawnCount = 0;
  let quitCount = 0;
  const app = { quit: () => { quitCount += 1; } };
  const spawn = () => {
    spawnCount += 1;
    return new EventEmitter();
  };
  const first = { preventDefault() {} };
  const second = { preventDefault() {} };

  stopBackendBeforeQuit({ app, event: first, child, spawnProcess: spawn, platform: "win32" });
  stopBackendBeforeQuit({ app, event: second, child, spawnProcess: spawn, platform: "win32" });
  child.exitCode = 0;
  child.emit("exit", 0);
  await new Promise((resolve) => setImmediate(resolve));

  assert.equal(spawnCount, 1);
  assert.equal(quitCount, 1);
});

test("retries whole process-tree termination after taskkill errors", async () => {
  const child = new EventEmitter();
  child.pid = 99;
  child.exitCode = null;
  child.kill = () => {};
  let attempts = 0;
  let quitCount = 0;
  let finish;
  const quit = new Promise((resolve) => { finish = resolve; });
  const spawn = () => {
    attempts += 1;
    const killer = new EventEmitter();
    setImmediate(() => {
      if (attempts === 1) {
        killer.emit("error", new Error("taskkill unavailable"));
        return;
      }
      child.exitCode = 0;
      child.emit("exit", 0);
      killer.emit("exit", 0);
    });
    return killer;
  };

  stopBackendBeforeQuit({
    app: { quit: () => { quitCount += 1; finish(); } },
    event: { preventDefault() {} }, child, spawnProcess: spawn,
    platform: "win32", timeoutMs: 20, retryMs: 1,
  });
  await quit;

  assert.equal(attempts, 2);
  assert.equal(quitCount, 1);
});

test("does not quit on a timed out tree kill before the backend exits", async () => {
  const child = new EventEmitter();
  child.pid = 100;
  child.exitCode = null;
  child.kill = () => {};
  let attempts = 0;
  let quitCount = 0;
  let finish;
  const quit = new Promise((resolve) => { finish = resolve; });
  const spawn = () => {
    attempts += 1;
    const killer = new EventEmitter();
    if (attempts === 2) {
      setImmediate(() => {
        child.exitCode = 0;
        child.emit("exit", 0);
        killer.emit("exit", 0);
      });
    }
    return killer;
  };

  stopBackendBeforeQuit({
    app: { quit: () => { quitCount += 1; finish(); } },
    event: { preventDefault() {} }, child, spawnProcess: spawn,
    platform: "win32", timeoutMs: 10, retryMs: 1,
  });
  await quit;

  assert.equal(attempts, 2);
  assert.equal(quitCount, 1);
});
