let requestSequence = 0;

export function sendAcknowledgedCompanionCommand({
  send, pending, cmd, payload, event, timeoutMs = 15000,
  setTimer = setTimeout, clearTimer = clearTimeout,
}) {
  const requestId = `companion-${event}-${Date.now()}-${++requestSequence}`;
  return new Promise(resolve => {
    const timer = setTimer(() => {
      pending.delete(requestId);
      resolve(false);
    }, timeoutMs);
    pending.set(requestId, ok => {
      clearTimer(timer);
      resolve(ok === true);
    });
    if (!send({ cmd, ...payload, requestId })) {
      clearTimer(timer);
      pending.delete(requestId);
      resolve(false);
    }
  });
}
