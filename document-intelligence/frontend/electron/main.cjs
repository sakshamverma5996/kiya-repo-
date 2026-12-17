/* eslint-disable @typescript-eslint/no-require-imports */
const { app, BrowserWindow, dialog, ipcMain, shell } = require("electron");
const { spawn, spawnSync } = require("node:child_process");
const crypto = require("node:crypto");
const fs = require("node:fs");
const http = require("node:http");
const net = require("node:net");
const path = require("node:path");

const isDev = !app.isPackaged;
const VITE_DEV_URL = process.env.VITE_DEV_SERVER_URL || "";

let mainWindow = null;
let backendProcess = null;
let isQuitting = false;
let desktopConfig = null;
let backendLogStream = null;

function resolveAppDataDir() {
  const localAppData = process.env.LOCALAPPDATA;
  if (localAppData && localAppData.trim()) {
    return path.join(localAppData, "DocumentIntelligence");
  }
  return path.join(app.getPath("userData"), "DocumentIntelligence");
}

function ensureDir(dirPath) {
  fs.mkdirSync(dirPath, { recursive: true });
}

function findFreePort() {
  return new Promise((resolve, reject) => {
    const server = net.createServer();
    server.unref();
    server.on("error", reject);
    server.listen(0, "127.0.0.1", () => {
      const address = server.address();
      if (!address || typeof address === "string") {
        server.close(() => reject(new Error("Failed to acquire a free loopback port.")));
        return;
      }
      const { port } = address;
      server.close((err) => {
        if (err) reject(err);
        else resolve(port);
      });
    });
  });
}

function resolveBackendLaunch(port, dataDir, ipcToken) {
  const storageDir = path.join(dataDir, "storage");
  const dbPath = path.join(dataDir, "doc_intel.db").replace(/\\/g, "/");
  ensureDir(storageDir);

  const env = {
    ...process.env,
    APP_HOST: "127.0.0.1",
    APP_PORT: String(port),
    DESKTOP_MODE: "true",
    DESKTOP_DATA_DIR: dataDir,
    DESKTOP_IPC_TOKEN: ipcToken,
    EXECUTION_MODE: "local",
    LOCAL_STORAGE_PATH: storageDir,
    DATABASE_URL: `sqlite+aiosqlite:///${dbPath}`,
    DATABASE_URL_SYNC: `sqlite:///${dbPath}`,
    DOCINTEL_APP_DATA_DIR: dataDir,
    PYTHONUNBUFFERED: "1",
  };

  if (app.isPackaged) {
    const directExe = path.join(process.resourcesPath, "backend", "docintel-backend.exe");
    const nestedExe = path.join(
      process.resourcesPath,
      "backend",
      "docintel-backend",
      "docintel-backend.exe"
    );
    const exePath = fs.existsSync(directExe) ? directExe : nestedExe;
    if (!fs.existsSync(exePath)) {
      throw new Error(`Packaged backend executable not found at ${directExe}`);
    }
    return {
      command: exePath,
      args: ["--host", "127.0.0.1", "--port", String(port)],
      cwd: path.dirname(exePath),
      env,
    };
  }

  const backendDir = path.resolve(__dirname, "..", "..", "backend");
  const venvPython = path.join(backendDir, ".venv", "Scripts", "python.exe");
  const pythonCmd = fs.existsSync(venvPython) ? venvPython : "python";
  const devEntry = path.join(backendDir, "run_desktop_backend.py");
  if (fs.existsSync(devEntry)) {
    return {
      command: pythonCmd,
      args: [devEntry, "--host", "127.0.0.1", "--port", String(port)],
      cwd: backendDir,
      env,
    };
  }
  return {
    command: pythonCmd,
    args: ["-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", String(port)],
    cwd: backendDir,
    env,
  };
}

function checkHealthOnce(port) {
  return new Promise((resolve) => {
    const req = http.get(
      {
        hostname: "127.0.0.1",
        port,
        path: "/api/v1/health",
        timeout: 1500,
      },
      (res) => {
        res.resume();
        resolve(res.statusCode === 200);
      }
    );
    req.on("error", () => resolve(false));
    req.on("timeout", () => {
      req.destroy();
      resolve(false);
    });
  });
}

async function waitForBackendReady(port, child, timeoutMs = 30000) {
  const deadline = Date.now() + timeoutMs;
  let exitedEarly = false;
  let exitCode = null;

  const onExit = (code) => {
    exitedEarly = true;
    exitCode = code;
  };
  child.once("exit", onExit);

  try {
    while (Date.now() < deadline) {
      if (exitedEarly) {
        throw new Error(`Local backend process exited early with code ${exitCode}.`);
      }
      const healthy = await checkHealthOnce(port);
      if (healthy) {
        return;
      }
      await new Promise((r) => setTimeout(r, 250));
    }
    throw new Error(`Timed out after ${timeoutMs}ms waiting for local backend health check.`);
  } finally {
    child.removeListener("exit", onExit);
  }
}

function stopBackend() {
  const child = backendProcess;
  backendProcess = null;

  if (backendLogStream) {
    try {
      backendLogStream.end();
    } catch {
      // Ignore stream close errors on shutdown
    }
    backendLogStream = null;
  }

  if (!child || child.killed || child.exitCode !== null) {
    return;
  }

  try {
    child.kill("SIGTERM");
  } catch {
    // Ignore if already exiting
  }

  if (process.platform === "win32" && child.pid) {
    // Ensure uvicorn/worker child tree does not remain orphaned on Windows
    setTimeout(() => {
      if (child.exitCode === null) {
        try {
          spawnSync("taskkill", ["/pid", String(child.pid), "/T", "/F"], {
            windowsHide: true,
            stdio: "ignore",
          });
        } catch {
          // Ignore taskkill errors if process already exited
        }
      }
    }, 1200).unref();
  }
}

function createMainWindow() {
  const win = new BrowserWindow({
    width: 1400,
    height: 900,
    minWidth: 1080,
    minHeight: 700,
    title: "Document Intelligence",
    backgroundColor: "#f8fafc",
    show: false,
    webPreferences: {
      preload: path.join(__dirname, "preload.cjs"),
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
    },
  });

  win.once("ready-to-show", () => {
    win.show();
  });

  win.webContents.setWindowOpenHandler(({ url }) => {
    try {
      const parsed = new URL(url);
      if (parsed.protocol === "http:" || parsed.protocol === "https:") {
        shell.openExternal(url);
      }
    } catch {
      // Ignore malformed URLs
    }
    return { action: "deny" };
  });

  win.webContents.on("will-navigate", (event, url) => {
    const isLocalFile = url.startsWith("file://");
    const isLocalDev = VITE_DEV_URL && url.startsWith(VITE_DEV_URL);
    if (!isLocalFile && !isLocalDev) {
      event.preventDefault();
    }
  });

  if (isDev && VITE_DEV_URL) {
    win.loadURL(VITE_DEV_URL);
  } else {
    win.loadFile(path.join(__dirname, "..", "dist", "index.html"));
  }

  win.on("closed", () => {
    if (mainWindow === win) {
      mainWindow = null;
    }
  });

  mainWindow = win;
}

ipcMain.on("desktop:get-config-sync", (event) => {
  event.returnValue = desktopConfig;
});

ipcMain.handle("desktop:get-config", () => desktopConfig);

ipcMain.handle("desktop:open-external", async (_event, targetUrl) => {
  if (typeof targetUrl !== "string") return false;
  try {
    const parsed = new URL(targetUrl);
    if (parsed.protocol === "http:" || parsed.protocol === "https:") {
      await shell.openExternal(targetUrl);
      return true;
    }
  } catch {
    return false;
  }
  return false;
});

async function bootstrapDesktopApp() {
  const dataDir = resolveAppDataDir();
  const logsDir = path.join(dataDir, "logs");
  ensureDir(dataDir);
  ensureDir(logsDir);

  const port = await findFreePort();
  const ipcToken = crypto.randomBytes(32).toString("hex");
  const launch = resolveBackendLaunch(port, dataDir, ipcToken);

  const logFile = path.join(logsDir, "backend.log");
  backendLogStream = fs.createWriteStream(logFile, { flags: "a" });

  const child = spawn(launch.command, launch.args, {
    cwd: launch.cwd,
    env: launch.env,
    windowsHide: true,
    stdio: ["ignore", "pipe", "pipe"],
  });
  backendProcess = child;

  const stderrLines = [];
  if (child.stdout) {
    child.stdout.on("data", (chunk) => {
      backendLogStream?.write(chunk);
    });
  }
  if (child.stderr) {
    child.stderr.on("data", (chunk) => {
      backendLogStream?.write(chunk);
      const text = chunk.toString("utf8");
      stderrLines.push(text);
      if (stderrLines.length > 30) stderrLines.shift();
    });
  }

  child.on("exit", (code) => {
    if (!isQuitting && mainWindow && !mainWindow.isDestroyed()) {
      dialog.showErrorBox(
        "Backend Service Stopped",
        `The local Document Intelligence backend stopped unexpectedly (code ${code ?? "unknown"}).\n\nLogs: ${logFile}`
      );
    }
  });

  try {
    await waitForBackendReady(port, child, 35000);
  } catch (err) {
    const detail = stderrLines.join("").slice(-1000);
    stopBackend();
    throw new Error(
      `${err instanceof Error ? err.message : String(err)}\n\nLog file: ${logFile}${
        detail ? `\n\nRecent backend output:\n${detail}` : ""
      }`
    );
  }

  desktopConfig = {
    apiBaseUrl: `http://127.0.0.1:${port}/api/v1`,
    ipcToken,
    desktopPlatform: process.platform,
    appDataDir: dataDir,
  };

  createMainWindow();
}

const singleInstanceLock = app.requestSingleInstanceLock();
if (!singleInstanceLock) {
  app.quit();
} else {
  app.on("second-instance", () => {
    if (mainWindow) {
      if (mainWindow.isMinimized()) mainWindow.restore();
      mainWindow.focus();
    }
  });

  app.whenReady().then(async () => {
    try {
      await bootstrapDesktopApp();
    } catch (err) {
      dialog.showErrorBox(
        "Document Intelligence Startup Failed",
        err instanceof Error ? err.message : String(err)
      );
      isQuitting = true;
      stopBackend();
      app.quit();
    }
  });
}

app.on("before-quit", () => {
  isQuitting = true;
  stopBackend();
});

app.on("will-quit", () => {
  isQuitting = true;
  stopBackend();
});

app.on("window-all-closed", () => {
  isQuitting = true;
  stopBackend();
  app.quit();
});

process.on("uncaughtException", () => {
  isQuitting = true;
  stopBackend();
});

process.on("SIGTERM", () => {
  isQuitting = true;
  stopBackend();
  app.quit();
});

process.on("SIGINT", () => {
  isQuitting = true;
  stopBackend();
  app.quit();
});
