function stopBackendBeforeQuit({
  app,
  event,
  child,
  spawnProcess,
  gracefulShutdown,
  platform = process.platform,
  timeoutMs = 5000,
  retryMs = 1000,
}) {
  if (child?.__inflictionShutdownFinished) return false;
  if (!child || child.exitCode !== null || !Number.isInteger(child.pid)) return false;

  event?.preventDefault();
  if (child.__inflictionShutdownStarted) return true;
  child.__inflictionShutdownStarted = true;

  let timer;
  let finished = false;
  let forceKill = false;
  const finish = () => {
    if (finished) return;
    finished = true;
    child.__inflictionShutdownFinished = true;
    clearTimeout(timer);
    app.quit();
  };

  child.once("exit", finish);

  const scheduleTermination = (delay) => {
    clearTimeout(timer);
    timer = setTimeout(terminate, delay);
  };

  const terminate = () => {
    timer = null;
    if (finished) return;
    if (child.exitCode !== null) return finish();

    if (platform !== "win32") {
      try {
        child.kill(forceKill ? "SIGKILL" : "SIGTERM");
      } catch (_) {}
      forceKill = true;
      scheduleTermination(timeoutMs);
      return;
    }

    let killer;
    try {
      killer = spawnProcess("taskkill", ["/pid", String(child.pid), "/f", "/t"], {
        windowsHide: true,
        stdio: "ignore",
      });
    } catch (error) {
      console.error("[shutdown] taskkill could not start:", error);
      scheduleTermination(retryMs);
      return;
    }

    let settled = false;
    const retry = (delay) => {
      if (settled || finished) return;
      settled = true;
      scheduleTermination(delay);
    };
    killer.once("error", (error) => {
      console.error("[shutdown] taskkill failed:", error);
      retry(retryMs);
    });
    killer.once("exit", (code) => {
      if (code !== 0) {
        console.error(`[shutdown] taskkill exited with code ${code}`);
        retry(retryMs);
        return;
      }
      retry(retryMs);
    });
    scheduleTermination(timeoutMs);
  };

  if (typeof gracefulShutdown === "function") {
    scheduleTermination(timeoutMs);
    try {
      Promise.resolve(gracefulShutdown()).catch((error) => {
        console.error("[shutdown] graceful backend shutdown failed:", error);
        if (!finished) terminate();
      });
    } catch (error) {
      console.error("[shutdown] graceful backend shutdown failed:", error);
      terminate();
    }
  } else {
    terminate();
  }

  return true;
}

module.exports = { stopBackendBeforeQuit };
