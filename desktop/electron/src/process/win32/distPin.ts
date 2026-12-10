/**
 * Keeps the running desktop dist directory locked while the shell lives.
 *
 * The retired workbench_job.node addon provided this protection as a side
 * effect: the loaded .node file inside dist stayed open, so the Python
 * launcher's _publish_staged_electron_dist could not rename dist out from
 * under a running shell. The TypeScript implementation loads no file from
 * dist that stays locked, so it now pins dist/main.js explicitly: a process
 * holding any open handle on main.js makes the parent-directory rename fail,
 * and the launcher's existing busy fallback keeps working.
 */
import { statSync } from "node:fs";
import { normalize } from "node:path";
import { fileURLToPath } from "node:url";
import { openSharedReadHandle } from "./kernel32.js";

/**
 * Best-effort only: a pin that cannot be established must never break job
 * loading, so every failure resolves to "no handle" and is silent.
 */
let pinnedDistMainHandle: bigint | undefined;

/**
 * Pure path decision: returns the dist/main.js path when modulePath is a
 * real compiled module inside a real dist directory (<dist>/process/win32/*.js
 * next to <dist>/main.js), or null when pinning does not apply — running
 * from src/, from an app.asar package, or with main.js missing.
 */
export function resolveDistPinTarget(modulePath: string): string | null {
  const normalized = modulePath.replaceAll("\\", "/");
  const lowercased = normalized.toLowerCase();
  if (lowercased.includes("app.asar")) return null;
  // Windows paths are case-insensitive; match the marker the same way while
  // slicing from the original so the returned path keeps its casing.
  const markerIndex = lowercased.lastIndexOf("/dist/process/win32/");
  if (markerIndex < 0) return null;
  const mainPath = `${normalized.slice(0, markerIndex)}/dist/main.js`;
  try {
    if (!statSync(mainPath).isFile()) return null;
  } catch {
    return null;
  }
  return normalize(mainPath);
}

/** The pinned handle, or 0n when no pin was established. Test introspection. */
export function pinnedDistMain(): bigint {
  return pinnedDistMainHandle ?? 0n;
}

/**
 * Pins <dist>/main.js for the process lifetime when this implementation is
 * the compiled module of a real dist directory. Never throws and never
 * closes the handle afterwards.
 */
export function pinRunningDist(moduleUrl: string): void {
  if (pinnedDistMainHandle !== undefined) return;
  pinnedDistMainHandle = 0n;
  if (process.platform !== "win32") return;
  let modulePath: string;
  try {
    modulePath = fileURLToPath(moduleUrl);
  } catch {
    return;
  }
  const mainPath = resolveDistPinTarget(modulePath);
  if (mainPath === null) return;
  try {
    const handle = openSharedReadHandle(mainPath);
    if (!isInvalid(handle)) pinnedDistMainHandle = handle;
  } catch {
    // Silent: the launcher's busy fallback must not depend on the pin.
  }
}

function isInvalid(handle: bigint): boolean {
  return handle === 0n || handle === -1n || handle === (1n << 64n) - 1n;
}
