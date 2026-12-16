import assert from "node:assert/strict";
import test from "node:test";
import { sendAcknowledgedCompanionCommand } from "../renderer/companion/command_ack.js";

test("avatar mutations wait for the matching viewer acknowledgement", async () => {
  const pending = new Map();
  let sent;
  let cleared = false;
  const result = sendAcknowledgedCompanionCommand({
    send: command => { sent = command; return true; },
    pending,
    cmd: "setMorphs",
    payload: { morphs: { Smile: 0.5 } },
    event: "morphsChanged",
    setTimer: callback => callback,
    clearTimer: () => { cleared = true; },
  });
  assert.equal(pending.size, 1);
  assert.equal(sent.cmd, "setMorphs");
  assert.equal(sent.morphs.Smile, 0.5);
  const acknowledge = pending.get(sent.requestId);
  pending.delete(sent.requestId);
  acknowledge(true);
  assert.equal(await result, true);
  assert.equal(pending.size, 0);
  assert.equal(cleared, true);
});

test("avatar mutations report a rejected viewer acknowledgement", async () => {
  const pending = new Map();
  let sent;
  const result = sendAcknowledgedCompanionCommand({
    send: command => { sent = command; return true; },
    pending,
    cmd: "setMaterial",
    payload: { materials: { Outfit: "#112233" } },
    event: "materialsChanged",
    setTimer: callback => callback,
    clearTimer: () => {},
  });
  const acknowledge = pending.get(sent.requestId);
  pending.delete(sent.requestId);
  acknowledge(false);
  assert.equal(await result, false);
});

test("avatar mutations fail if the viewer is unavailable or does not respond", async () => {
  const pending = new Map();
  let timeout;
  const result = sendAcknowledgedCompanionCommand({
    send: () => true,
    pending,
    cmd: "setGarmentVisibility",
    payload: { targets: ["Coat"], visible: false },
    event: "garmentVisibilityChanged",
    setTimer: callback => { timeout = callback; return 7; },
    clearTimer: () => {},
  });
  const [requestId] = pending.keys();
  timeout();
  assert.equal(await result, false);
  assert.equal(pending.has(requestId), false);

  const noViewer = await sendAcknowledgedCompanionCommand({
    send: () => false,
    pending,
    cmd: "setMorphs",
    payload: { morphs: {} },
    event: "morphsChanged",
    setTimer: () => 8,
    clearTimer: () => {},
  });
  assert.equal(noViewer, false);
  assert.equal(pending.size, 0);
});
