import { contextBridge, ipcRenderer, webUtils } from "electron";
import { createAssistantThemePreload } from "./assistant/assistantThemePreload.js";
import { IPC_CHANNELS } from "./ipc.js";
import { installRendererWindowClose } from "./windows/rendererWindowClose.js";

const isLauncherControlWindow = process.argv.includes("--vibelution-window-role=launcher-control");
const isLauncherAssistantWindow = process.argv.includes("--vibelution-window-role=launcher-assistant");
const isWorkbenchMainWindow = process.argv.includes("--vibelution-window-role=workbench-main");

if (isLauncherControlWindow) {
  let pendingShow = false;
  const showListeners = new Set<() => void>();
  ipcRenderer.on(IPC_CHANNELS.browserShow, () => {
    if (!showListeners.size) pendingShow = true;
    for (const listener of showListeners) listener();
  });
  contextBridge.exposeInMainWorld("vibelutionLauncherBrowser", {
    invoke: (payload: unknown) => ipcRenderer.invoke(IPC_CHANNELS.browserInvoke, payload),
    onChanged: (listener: (state: unknown) => void) => {
      const wrapped = (_event: unknown, state: unknown) => listener(state);
      ipcRenderer.on(IPC_CHANNELS.browserChanged, wrapped);
      return () => ipcRenderer.removeListener(IPC_CHANNELS.browserChanged, wrapped);
    },
    onShow: (listener: () => void) => {
      showListeners.add(listener);
      if (pendingShow) { pendingShow = false; queueMicrotask(listener); }
      return () => showListeners.delete(listener);
    },
  });
}

// All assistant surfaces — the resident pet float, the workbench main window,
// and the launcher control window — carry the identical assistant invoke and
// theme bridges. The launcher control and workbench windows keep their full
// vibelutionLauncher bridge below, so this branch must never expose that name
// a second time.
if (isLauncherAssistantWindow || isWorkbenchMainWindow || isLauncherControlWindow) {
  contextBridge.exposeInMainWorld("vibelutionLauncherTheme", createAssistantThemePreload(ipcRenderer));
  contextBridge.exposeInMainWorld("vibelutionLauncherAssistant", {
    hostSupported: process.platform === "win32",
    invoke: (payload: unknown) => ipcRenderer.invoke(IPC_CHANNELS.assistantInvoke, payload),
    onSessionEvent: (listener: (envelope: unknown) => void) => {
      const wrapped = (_event: unknown, envelope: unknown) => listener(envelope);
      ipcRenderer.on(IPC_CHANNELS.assistantSessionEvent, wrapped);
      return () => ipcRenderer.removeListener(IPC_CHANNELS.assistantSessionEvent, wrapped);
    },
  });
}

if (isLauncherAssistantWindow) {
  // The resident assistant surface reuses the desktop pet drag IPC. Expose
  // only that pet subset here; the full vibelutionLauncher bridge stays
  // limited to workbench and launcher control windows.
  contextBridge.exposeInMainWorld("vibelutionLauncher", {
    openConversationFromPet: (sessionId: string) =>
      ipcRenderer.invoke(IPC_CHANNELS.openConversationFromPet, sessionId),
    beginDesktopPetWindowDrag: (point: unknown) =>
      ipcRenderer.send(IPC_CHANNELS.beginDesktopPetWindowDrag, point),
    moveDesktopPetWindowDrag: (point: unknown) =>
      ipcRenderer.send(IPC_CHANNELS.moveDesktopPetWindowDrag, point),
    endDesktopPetWindowDrag: () =>
      ipcRenderer.send(IPC_CHANNELS.endDesktopPetWindowDrag)
  });
}

if (!isLauncherAssistantWindow) {
contextBridge.exposeInMainWorld("vibelutionLauncher", {
  getVersion: () => ipcRenderer.invoke(IPC_CHANNELS.getVersion),
  getDesktopShellSummary: () => ipcRenderer.invoke(IPC_CHANNELS.getDesktopShellSummary),
  ...(!isLauncherControlWindow ? {
    requestWindowClose: () => ipcRenderer.invoke(IPC_CHANNELS.requestWindowClose),
    readThemeAuthority: () => ipcRenderer.invoke(IPC_CHANNELS.readThemeAuthority),
    setThemeAuthority: (input: unknown) => ipcRenderer.invoke(IPC_CHANNELS.setThemeAuthority, input),
    reportThemeProjection: (input: unknown) => ipcRenderer.invoke(IPC_CHANNELS.themeProjectionResult, input),
    onAssistantThemeChanged: (listener: (theme: unknown) => void) => {
      const wrapped = (_event: unknown, theme: unknown) => listener(theme);
      ipcRenderer.on(IPC_CHANNELS.assistantThemeChanged, wrapped);
      return () => ipcRenderer.removeListener(IPC_CHANNELS.assistantThemeChanged, wrapped);
    },
    requestWorkbenchRestart: (trigger?: string) => ipcRenderer.invoke(IPC_CHANNELS.requestWorkbenchRestart, trigger),
    requestWorkbenchShellUpdate: () => ipcRenderer.invoke(IPC_CHANNELS.requestWorkbenchShellUpdate),
    getLauncherFreshness: () => ipcRenderer.invoke(IPC_CHANNELS.getLauncherFreshness),
    showLauncherWindow: () => ipcRenderer.invoke(IPC_CHANNELS.showLauncherWindow)
  } : {}),
  focusWorkbenchWindow: () => ipcRenderer.invoke(IPC_CHANNELS.focusWorkbenchWindow),
  /** PA toast click chain: surface and focus the resident float; false when absent. */
  focusAssistantWindow: () => ipcRenderer.invoke(IPC_CHANNELS.focusAssistantWindow),
  requestDesktopShellExit: () => ipcRenderer.invoke(IPC_CHANNELS.requestDesktopShellExit),
  notifyConversationCompleted: (payload: unknown) =>
    ipcRenderer.invoke(IPC_CHANNELS.notifyConversationCompleted, payload),
  onConversationNotificationOpened: (listener: (payload: unknown) => void) => {
    const wrapped = (_event: unknown, payload: unknown) => listener(payload);
    ipcRenderer.on(IPC_CHANNELS.conversationNotificationOpened, wrapped);
    return () => {
      ipcRenderer.removeListener(IPC_CHANNELS.conversationNotificationOpened, wrapped);
    };
  },
  notifyHumanAttention: (payload: unknown) =>
    ipcRenderer.invoke(IPC_CHANNELS.notifyHumanAttention, payload),
  getHumanAttentionCapabilities: () => ipcRenderer.invoke(IPC_CHANNELS.humanAttentionCapabilities),
  onHumanAttentionOpened: (listener: (payload: unknown) => void) => {
    const wrapped = (_event: unknown, payload: unknown) => listener(payload);
    ipcRenderer.on(IPC_CHANNELS.humanAttentionOpened, wrapped);
    return () => {
      ipcRenderer.removeListener(IPC_CHANNELS.humanAttentionOpened, wrapped);
    };
  },
  getLauncherState: () => ipcRenderer.invoke(IPC_CHANNELS.getLauncherState),
  /** 从拖拽/文件输入得到的 Web File 解析真实本地路径（Electron 32+ 需经 preload webUtils） */
  getPathForFile: (file: unknown): string | null => {
    try {
      const path = webUtils.getPathForFile(file as File).trim();
      return path.length > 0 ? path : null;
    } catch {
      // 非 File 入参或解析失败时返回 null，让 Web 端继续走二进制上传兜底。
      return null;
    }
  },
  /** 用系统默认浏览器/处理程序打开 http/https/mailto 链接；scheme 白名单在 main 侧复核。 */
  openExternalUrl: (url: string) => ipcRenderer.invoke(IPC_CHANNELS.openExternalUrl, url),
  /** 用系统默认程序打开绝对路径指向的文件/目录；main 侧复核绝对路径。 */
  openPath: (path: string) => ipcRenderer.invoke(IPC_CHANNELS.openPath, path),
  /** 在系统文件管理器中显示该绝对路径对应的条目。 */
  showItemInFolder: (path: string) => ipcRenderer.invoke(IPC_CHANNELS.showItemInFolder, path),
  onLauncherStateChanged: (listener: (payload: unknown) => void) => {
    const wrapped = (_event: unknown, payload: unknown) => listener(payload);
    ipcRenderer.on(IPC_CHANNELS.launcherStateChanged, wrapped);
    return () => {
      ipcRenderer.removeListener(IPC_CHANNELS.launcherStateChanged, wrapped);
    };
  },
  ...(isLauncherControlWindow
    ? {
        onLauncherNavigate: (listener: (target: "assistant" | "projects") => void) => {
          const receive = (_event: unknown, target: unknown) => {
            if (target === "assistant" || target === "projects") listener(target);
          };
          ipcRenderer.on(IPC_CHANNELS.launcherNavigate, receive);
          return () => { ipcRenderer.removeListener(IPC_CHANNELS.launcherNavigate, receive); };
        },
        launcherInvoke: (payload: unknown) => ipcRenderer.invoke(IPC_CHANNELS.launcherInvoke, payload),
        returnToDesktop: () => ipcRenderer.invoke(IPC_CHANNELS.returnToDesktop),
        listProjects: () => ipcRenderer.invoke(IPC_CHANNELS.listProjects),
        selectProject: (id?: string) => id === undefined ? ipcRenderer.invoke(IPC_CHANNELS.selectProject)
          : ipcRenderer.invoke(IPC_CHANNELS.selectProject, id),
        refreshLauncherState: () => ipcRenderer.invoke(IPC_CHANNELS.refreshLauncherState),
        openWorkbenchConfig: () => ipcRenderer.invoke(IPC_CHANNELS.openWorkbenchConfig)
      }
    : {}),
});
}

if (!isLauncherControlWindow && !isLauncherAssistantWindow) {
  contextBridge.executeInMainWorld({ func: installRendererWindowClose });
}
