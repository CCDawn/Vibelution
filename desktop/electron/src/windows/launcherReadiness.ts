import type { ElectronWindowLike } from "./electronWindowProvider.js";

// Only return a state, never page text, input values or a URL. A successful
// navigation can still leave an empty document if the entry script failed.
const MOUNT_STATE = `(() => {
  const shell = document.querySelector('[data-shell="launcher"]');
  if (!shell) return document.querySelector("input,textarea,[contenteditable=true],[data-reload-blocked=true]")
    ? "protected" : document.querySelector("#root")?.childElementCount ? "loading" : "empty";
  if (location.pathname.replace(/\\/+$/, "") !== "/launcher/assistant") return "ready";
  return shell.querySelector('[data-assistant-chat="embedded"],[data-launcher-assistant-waiting],[data-launcher-assistant-bridge-layout]')
    ? "ready" : "loading";
})()`;

// Two attempts fit inside the pet's 12-second IPC deadline. A stalled
// renderer may never settle executeJavaScript, even after navigation.
const ATTEMPT_MS = 4500;
const POLL_MS = 100;
const unavailable = () => new Error("ASSISTANT_LAUNCHER_UNAVAILABLE");

async function bounded<T>(operation: Promise<T>, ms: number): Promise<T> {
  let timer: ReturnType<typeof setTimeout> | undefined;
  try {
    return await Promise.race([operation, new Promise<never>((_, reject) => {
      timer = setTimeout(() => reject(unavailable()), ms);
    })]);
  } finally { clearTimeout(timer); }
}

export async function navigateLauncher(window: ElectronWindowLike, url: string): Promise<void> {
  try {
    await bounded(window.loadURL(url), ATTEMPT_MS);
  } catch (error) {
    if (!window.isDestroyed()) window.webContents.stop?.();
    throw error;
  }
}

export async function waitForLauncherPage(
  window: ElectronWindowLike, targetUrl: string, fresh: boolean, current: () => boolean, started: number
): Promise<void> {
  const contents = window.webContents;
  if (!contents.executeJavaScriptInIsolatedWorld) return;
  const expires = started + 10500;
  for (let attempt = 0; attempt < 2; attempt++) {
    const deadline = Math.min(expires, Date.now() + ATTEMPT_MS);
    let state: unknown = "loading";
    while (current() && Date.now() < deadline) {
      if (contents.isCrashed?.()) { state = "crashed"; break; }
      if (contents.isLoadingMainFrame?.() || !contents.getURL()) {
        state = "navigating";
      } else {
        try {
          state = await bounded(contents.executeJavaScriptInIsolatedWorld(1002, [{ code: MOUNT_STATE }]),
            deadline - Date.now());
        } catch { state = "unresponsive"; }
        if (!current()) throw unavailable();
        if (state === "ready" && !contents.isLoadingMainFrame?.()) {
          if (attempt || Date.now() - started > 1000) console.info("launcher.mount.ready", { attempt, elapsedMs: Date.now() - started });
          return;
        }
      }
      await new Promise(resolve => setTimeout(resolve, POLL_MS));
    }
    if (!current()) throw unavailable();
    // A resident page may own a draft or an unsaved model form. A slow
    // probe is not permission to reload it. Only repair a proven blank
    // document, a lost renderer or the first hidden navigation.
    const stalledStart = fresh && (state === "navigating" || state === "unresponsive");
    const retry = !attempt && Date.now() < expires && (state === "empty" || state === "crashed" || stalledStart);
    console.warn("launcher.mount.wait", { attempt, state, retry, elapsedMs: Date.now() - started });
    if (!retry) throw unavailable();
    contents.stop?.();
    void window.loadURL(targetUrl).catch(() => console.warn("launcher.mount.retry_failed"));
  }
  throw unavailable();
}
