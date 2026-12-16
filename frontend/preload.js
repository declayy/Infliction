const { contextBridge, ipcRenderer } = require("electron");

contextBridge.exposeInMainWorld("infliction", {
  openFolder: () => ipcRenderer.invoke("dialog:openFolder"),
  openFile: () => ipcRenderer.invoke("dialog:openFile"),
  openAvatarModel: () => ipcRenderer.invoke("dialog:openAvatarModel"),
  getSavedAvatarModel: () => ipcRenderer.invoke("avatar:getSavedModel"),
  getAvatarPreferences: id => ipcRenderer.invoke("avatar:getPreferences", id),
  saveAvatarPreferences: (id, preferences) => ipcRenderer.invoke("avatar:savePreferences", id, preferences),
  importSceneImage: file => ipcRenderer.invoke("avatar:importSceneImage", file),
  getSceneImage: id => ipcRenderer.invoke("avatar:getSceneImage", id),
  loadAvatarPath: (filePath) => ipcRenderer.invoke("avatar:loadPath", String(filePath || "")),
  saveGeneratedAvatar: (payload) => ipcRenderer.invoke("avatar:saveGenerated", payload),
  exportAvatar: (payload) => ipcRenderer.invoke("avatar:export", payload),
  importGarment: (filePath) => ipcRenderer.invoke("avatar:importGarment", String(filePath || "")),
  getGarment: (id) => ipcRenderer.invoke("avatar:getGarment", String(id || "")),
  setCompanionDesktopMode: (enabled) => ipcRenderer.invoke("companion:desktopMode", !!enabled),
  setCompanionMouseInteractive: (interactive) => ipcRenderer.invoke("companion:mouseInteractive", !!interactive),
  launchGustavosCompanion: () => ipcRenderer.invoke("companion:launchGC"),
  captureCompanionScreen: (target = "active") => ipcRenderer.invoke("companion:captureScreen", String(target)),
  onCompanionResumeCommands: (callback) => ipcRenderer.on("companion:resumeCommands", () => callback()),
  openExternal: (url) => ipcRenderer.invoke("shell:openExternal", url),
  platform: process.platform,
});
