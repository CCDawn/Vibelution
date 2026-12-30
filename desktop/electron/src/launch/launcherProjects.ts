import { execFile } from "node:child_process";
import { createHash } from "node:crypto";
import { readFile, realpath, stat } from "node:fs/promises";
import { homedir } from "node:os";
import { basename, dirname, isAbsolute, join, resolve } from "node:path";
import { promisify } from "node:util";
import { writeLauncherStateFile } from "../process/workbenchBackend.js";

type Source = "recent" | "registered" | "instance" | "server";
type Binding = { root: string; identity: string };
type Choice = { id: string; name: string; root: string; source: Source; available: boolean; recent: boolean };
type Sources = {
  registered: () => string[];
  instances: () => Promise<string[]>;
  server: () => Promise<string[]>;
};

const digest = (s: string) => createHash("sha256").update(s).digest("hex");
const key = (path: string) => process.platform === "win32" ? path.toLowerCase() : path;

async function boundedText(path: string) {
  const file = await stat(path);
  if (!file.isFile() || file.size > 16384) throw new Error("Invalid project metadata");
  return (await readFile(path, "utf8")).trim();
}

// Project identity survives a build/branch update but not a replaced directory
// or redirected junction. Never read configuration, sessions or task files.
async function inspect(root: string): Promise<Binding> {
  if (!isAbsolute(root)) throw new Error("Invalid project location");
  const path = await realpath(root);
  const [info, launcher, web] = await Promise.all([
    stat(path, { bigint: true }), stat(join(path, "core", "launcher")), stat(join(path, "web", "package.json")),
  ]);
  if (!info.isDirectory() || !launcher.isDirectory() || !web.isFile()) throw new Error("Invalid project");
  let project = "";
  try {
    const data = JSON.parse(await boundedText(join(path, ".vibelution", "project.json")));
    if (typeof data.projectId !== "string" || !data.projectId) throw new Error("Invalid project identity");
    project = data.projectId;
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code !== "ENOENT") throw error;
  }
  return { root: path, identity: digest([key(path), info.dev, info.ino, info.birthtimeNs, project].join("\0")) };
}

async function deadline<T>(promise: Promise<T>, ms = 1800): Promise<T> {
  let timer: NodeJS.Timeout | undefined;
  try {
    return await Promise.race([promise, new Promise<never>((_, reject) => {
      timer = setTimeout(() => reject(new Error("Project location unavailable")), ms);
    })]);
  } finally { clearTimeout(timer); }
}

// A running release is a linked checkout. The integration root, not the
// versioned release, is the stable entry for managing branches.
export async function serverIntegrationRoot(release: string, home: string): Promise<string> {
  if (dirname(release) !== join(home, ".local", "share", "vibelution-server", "releases")
      || !/^vibe-[0-9a-f]{9,40}$/.test(basename(release))) throw new Error("Unknown release");
  const marker = await boundedText(join(release, ".git"));
  if (!marker.startsWith("gitdir: ")) throw new Error("Unknown checkout");
  const gitdir = resolve(release, marker.slice(8));
  if (basename(dirname(gitdir)) !== "worktrees" || basename(dirname(dirname(gitdir))) !== ".git"
      || resolve(gitdir, await boundedText(join(gitdir, "gitdir"))) !== join(release, ".git")) {
    throw new Error("Unconfirmed checkout");
  }
  return dirname(dirname(dirname(gitdir)));
}

export async function serverProjects(): Promise<string[]> {
  // Only a mounted workspace is discoverable on a remote desktop. No SSH,
  // arbitrary network probes or reading a private server configuration.
  const mounted = process.env.VIBELUTION_MOUNTED_PROJECT_ROOT?.trim();
  if (mounted && isAbsolute(mounted)) return [mounted];
  if (process.platform === "win32") {
    const root = "W:\\Projects\\Vibelution-dev";
    return (await stat(root).catch(() => null))?.isDirectory() ? [root] : [];
  }
  if (process.platform !== "linux") return [];
  const pid = await servicePid();
  return [await serverIntegrationRoot(await realpath(join("/proc", pid, "cwd")), homedir())];
}

export class LauncherProjects {
  private readonly file: string;
  constructor(userData: string, private readonly sources: Sources) {
    this.file = join(userData, "last-selected-project.json");
  }

  private async saved(): Promise<Binding | undefined> {
    try {
      const v = JSON.parse(await boundedText(this.file));
      if (v?.schemaVersion === 1 && typeof v.root === "string" && isAbsolute(v.root)
          && typeof v.identity === "string" && /^[a-f0-9]{64}$/.test(v.identity)) return v;
    } catch { /* A missing or damaged preference cannot block the assistant. */ }
    return undefined;
  }

  async validateFolder(root: string): Promise<string> {
    return (await deadline(inspect(root))).root;
  }

  async remember(root: string) {
    const binding = await deadline(inspect(root));
    await writeLauncherStateFile(this.file, { schemaVersion: 1, ...binding });
  }

  async restore(): Promise<string | undefined> {
    const saved = await this.saved();
    if (!saved) return;
    const current = await deadline(inspect(saved.root)).catch(() => null);
    if (current?.identity === saved.identity) return current.root;
  }

  async list() {
    const recent = await this.saved();
    const entries = new Map<string, Source>();
    let partial = false;

    const kinds = ["instance", "registered", "server"] as const;
    const results = await Promise.allSettled(kinds.map(kind =>
      deadline(Promise.resolve().then(this.sources[kind === "instance" ? "instances" : kind]))));
    results.forEach((result, i) => {
      if (result.status === "rejected") { partial = true; return; }
      for (const root of result.value) if (typeof root === "string" && isAbsolute(root)) entries.set(root, kinds[i]);
    });
    const projects = new Map<string, Choice>();
    // Keep the renderer out of path selection. Only ids from a fresh lookup
    // can be selected, including when a mounted workspace disappears.
    const candidates = [...entries].reverse();
    if (recent && !entries.has(recent.root)) candidates.push([recent.root, "recent"]);
    candidates.sort(([a,x],[b,y]) => Number(b === recent?.root) - Number(a === recent?.root)
      || Number(y === "server") - Number(x === "server"));
    if (candidates.length > 128) partial = true;
    const checked = await deadline(Promise.all(candidates.slice(0, 128).map(async ([root, source]) => {
      const binding = await deadline(inspect(root), 1400).catch(() => null);
      if (!binding && source === "instance" && root !== recent?.root) return;
      const path = binding?.root ?? root;
      const id = binding?.identity ?? digest(key(path));
      const isRecent = !!recent && key(recent.root) === key(path);
      return { id, root: path, name: basename(path), source, available: !!binding, recent: isRecent };
    })));
    for (const item of checked) if (item && !projects.has(item.id)) projects.set(item.id, item);
    return { projects: [...projects.values()].sort((a,b) => Number(b.recent) - Number(a.recent)
      || Number(b.source === "server") - Number(a.source === "server") || a.name.localeCompare(b.name)), partial };
  }

  async resolveChoice(id: string): Promise<string> {
    const choice = (await this.list()).projects.find(row => row.id === id && row.available);
    if (!choice) throw new Error("ASSISTANT_PROJECT_UNAVAILABLE");
    return choice.root;
  }
}

// Release checkouts are served by systemd. Only a fresh native observation
// can authorize opening a window. Never start a second backend in that tree.
export function serverRelease(path: string): boolean {
  return process.platform === "linux" &&
    dirname(path) === join(homedir(), ".local", "share", "vibelution-server", "releases") &&
    /^vibe-[0-9a-f]{9,40}$/.test(basename(path));
}

export function serverWindowUrl(value: unknown, id: string, root: string, pid: number): string {
  const rows = (value as {items?: Record<string,unknown>[]})?.items;
  const row = Array.isArray(rows) && rows.find(r => r.id === id && r.path === root);
  if (!row || !serverRelease(root) || row.alive !== true || row.checkedOut !== true ||
      !Number.isSafeInteger(pid) || pid <= 0 || (row.pids as {backend?:number})?.backend !== pid ||
      typeof row.port !== "number" || !Number.isInteger(row.port) || row.port <= 0 || row.port > 65535) {
    throw new Error("SERVER_WORKBENCH_UNAVAILABLE");
  }
  return "http://127.0.0.1:" + row.port + "/";
}

export function serverProjectView(value: unknown, view: "assistant" | "branches"): unknown {
  const inventory = value as {items?: Record<string,unknown>[]};
  if (process.platform !== "linux" || !Array.isArray(inventory?.items)) return value;
  const live = inventory.items.find(row => row?.alive === true && row.checkedOut === true &&
    typeof row.path === "string" && serverRelease(row.path));
  if (!live) return value;
  // The integration checkout still appears in branch management for startup.
  // Do not enroll an offline development backend as a second server project.
  if (view === "assistant") return {...inventory, items: inventory.items.filter(row =>
    row?.id !== "main" || row.alive !== false || row.checkedOut !== true)};
  return {...inventory, items: inventory.items.map(row => row === live ?
    {...row, branch: "正式工作台 · " + basename(String(row.path))} : row)};
}

async function servicePid(): Promise<string> {
  const { stdout } = await promisify(execFile)("/usr/bin/systemctl",
    ["--user", "show", "vibelution-workbench.service", "--property=MainPID", "--value"],
    { timeout: 1200, windowsHide: true, maxBuffer: 1024 });
  const pid = stdout.trim();
  if (!/^[1-9]\d*$/.test(pid)) throw new Error("SERVER_WORKBENCH_UNAVAILABLE");
  return pid;
}

export async function currentServerWindow(value: unknown, id: string, root: string): Promise<string> {
  const pid = await servicePid();
  if (await realpath(join("/proc", pid, "cwd")) !== root) throw new Error("SERVER_WORKBENCH_UNAVAILABLE");
  return serverWindowUrl(value, id, root, Number(pid));
}
