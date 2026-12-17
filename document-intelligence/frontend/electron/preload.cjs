/* eslint-disable @typescript-eslint/no-require-imports */
const { contextBridge, ipcRenderer } = require("electron");

const initialConfig = ipcRenderer.sendSync("desktop:get-config-sync") || {
  apiBaseUrl: "http://127.0.0.1:8000/api/v1",
  ipcToken: "",
  desktopPlatform: process.platform,
  appDataDir: "",
};

contextBridge.exposeInMainWorld("desktopBridge", {
  apiBaseUrl: initialConfig.apiBaseUrl,
  ipcToken: initialConfig.ipcToken,
  desktopPlatform: initialConfig.desktopPlatform,
  appDataDir: initialConfig.appDataDir,
  getConfig: () => ipcRenderer.invoke("desktop:get-config"),
  openExternalUrl: (url) => ipcRenderer.invoke("desktop:open-external", url),
});
