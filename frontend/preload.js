const { contextBridge, ipcRenderer } = require("electron");

contextBridge.exposeInMainWorld("infliction", {
  openFolder: () => ipcRenderer.invoke("dialog:openFolder"),
  openFile: () => ipcRenderer.invoke("dialog:openFile"),
  openAvatarModel: () => ipcRenderer.invoke("dialog:openAvatarModel"),
  getSavedAvatarModel: () => ipcRenderer.invoke("avatar:getSavedModel"),
  loadAvatarPath: (filePath) => ipcRenderer.invoke("avatar:loadPath", String(filePath || "")),
  setCompanionDesktopMode: (enabled) => ipcRenderer.invoke("companion:desktopMode", !!enabled),
  onCompanionResumeCommands: (callback) => ipcRenderer.on("companion:resumeCommands", () => callback()),
  openExternal: (url) => ipcRenderer.invoke("shell:openExternal", url),
  platform: process.platform,
});
