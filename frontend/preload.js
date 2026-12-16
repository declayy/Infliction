const { contextBridge, ipcRenderer } = require("electron");

contextBridge.exposeInMainWorld("infliction", {
  openFolder: () => ipcRenderer.invoke("dialog:openFolder"),
  openFile: () => ipcRenderer.invoke("dialog:openFile"),
  openAvatarModel: () => ipcRenderer.invoke("dialog:openAvatarModel"),
  getSavedAvatarModel: () => ipcRenderer.invoke("avatar:getSavedModel"),
  loadAvatarPath: (filePath) => ipcRenderer.invoke("avatar:loadPath", String(filePath || "")),
  saveGeneratedAvatar: (payload) => ipcRenderer.invoke("avatar:saveGenerated", payload),
  setCompanionDesktopMode: (enabled) => ipcRenderer.invoke("companion:desktopMode", !!enabled),
  setCompanionMouseInteractive: (interactive) => ipcRenderer.invoke("companion:mouseInteractive", !!interactive),
  launchGustavosCompanion: () => ipcRenderer.invoke("companion:launchGC"),
  captureCompanionScreen: () => ipcRenderer.invoke("companion:captureScreen"),
  onCompanionResumeCommands: (callback) => ipcRenderer.on("companion:resumeCommands", () => callback()),
  openExternal: (url) => ipcRenderer.invoke("shell:openExternal", url),
  platform: process.platform,
});
