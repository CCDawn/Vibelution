import { execFile } from "node:child_process";
import { resolve } from "node:path";
import { resolveNoConsoleGitExecutable } from "./gitProcess.js";

export type LauncherReleaseNotes = {
  runningVersion?: string;
  availableVersion?: string;
  changes: string[];
  changeCount: number;
  fullChanges: string[];
};

type GitFileRead =
  | { status: "ok"; text: string }
  | { status: "missing" }
  | { status: "error" };

type TimedValue<T> = { value: T; ttlMs: number };
type CacheEntry<T> = { promise: Promise<T>; expiresAt: number | null };
type AncestryCheck = { newer: boolean; incomplete: boolean; transient: boolean };

const FULL_OBJECT_HASH = /^(?:[0-9a-f]{40}|[0-9a-f]{64})$/i;
const VERSION_FILE = "VERSION";
const CHANGELOG_FILE = "CHANGELOG.md";
const GIT_TIMEOUT_MS = 2_000;
const GIT_MAX_BUFFER = 4 * 1024 * 1024;
const FILE_CACHE_LIMIT = 8;
const RESULT_CACHE_LIMIT = 64;
const TRANSIENT_FAILURE_TTL_MS = 15_000;
const STABLE_FAILURE_TTL_MS = 5 * 60_000;
const MAX_CHANGE_ITEMS = 5;
const MAX_FULL_CHANGE_ITEMS = 100;
const MAX_CHANGE_LENGTH = 160;

const GIT_REPOSITORY_ENV_KEYS = new Set([
  "GIT_ALTERNATE_OBJECT_DIRECTORIES",
  "GIT_CEILING_DIRECTORIES",
  "GIT_COMMON_DIR",
  "GIT_DIR",
  "GIT_DISCOVERY_ACROSS_FILESYSTEM",
  "GIT_INDEX_FILE",
  "GIT_NAMESPACE",
  "GIT_OBJECT_DIRECTORY",
  "GIT_PREFIX",
  "GIT_WORK_TREE",
]);

class BoundedPromiseCache<T> {
  private readonly entries = new Map<string, CacheEntry<T>>();

  constructor(private readonly limit: number) {}

  get(key: string, load: () => Promise<TimedValue<T>>): Promise<T> {
    const now = Date.now();
    const existing = this.entries.get(key);
    if (existing && (existing.expiresAt === null || existing.expiresAt > now)) {
      this.entries.delete(key);
      this.entries.set(key, existing);
      return existing.promise;
    }
    if (existing) this.entries.delete(key);

    let entry: CacheEntry<T> | undefined;
    const promise = Promise.resolve()
      .then(load)
      .then(({ value, ttlMs }) => {
        if (entry && this.entries.get(key) === entry) {
          entry.expiresAt = ttlMs === Infinity ? Infinity : Date.now() + ttlMs;
        }
        return value;
      })
      .catch((error: unknown) => {
        if (entry && this.entries.get(key) === entry) {
          entry.expiresAt = Date.now() + TRANSIENT_FAILURE_TTL_MS;
        }
        throw error;
      });
    entry = { promise, expiresAt: null };
    this.entries.set(key, entry);
    while (this.entries.size > this.limit) {
      const oldest = this.entries.keys().next().value as string | undefined;
      if (oldest === undefined) break;
      this.entries.delete(oldest);
    }
    return promise;
  }
}

const fileCache = new BoundedPromiseCache<GitFileRead>(FILE_CACHE_LIMIT);
const resultCache = new BoundedPromiseCache<LauncherReleaseNotes | undefined>(RESULT_CACHE_LIMIT);

function gitEnvironment(): NodeJS.ProcessEnv {
  const env: NodeJS.ProcessEnv = {};
  for (const [key, value] of Object.entries(process.env)) {
    if (!GIT_REPOSITORY_ENV_KEYS.has(key.toUpperCase())) env[key] = value;
  }
  env.GIT_OPTIONAL_LOCKS = "0";
  env.GIT_TERMINAL_PROMPT = "0";
  env.GIT_NO_LAZY_FETCH = "1";
  return env;
}

function runGit(root: string, args: string[]): Promise<string> {
  return new Promise((resolveOutput, reject) => {
    try {
      const git = resolveNoConsoleGitExecutable();
      if (!git) return reject(new Error("No silent Git executable available"));
      execFile(git, args, {
        cwd: root,
        env: gitEnvironment(),
        encoding: "utf8",
        maxBuffer: GIT_MAX_BUFFER,
        timeout: GIT_TIMEOUT_MS,
        shell: false,
        windowsHide: true,
      }, (error, stdout) => {
        if (error) reject(error);
        else resolveOutput(stdout);
      });
    } catch (error) {
      reject(error);
    }
  });
}

function isStableGitFailure(error: unknown): boolean {
  if (!error || typeof error !== "object") return false;
  const failure = error as { code?: unknown; killed?: unknown; signal?: unknown };
  return failure.killed !== true && !failure.signal && failure.code === 128;
}

function readGitFile(root: string, commit: string, file: string): Promise<GitFileRead> {
  return fileCache.get(JSON.stringify([root, commit, file]), async () => {
    try {
      const text = await runGit(root, ["show", `${commit}:${file}`]);
      return { value: { status: "ok", text }, ttlMs: Infinity };
    } catch (error) {
      if (isStableGitFailure(error)) {
        return { value: { status: "missing" }, ttlMs: STABLE_FAILURE_TTL_MS };
      }
      return { value: { status: "error" }, ttlMs: TRANSIENT_FAILURE_TTL_MS };
    }
  });
}

async function targetIsNewer(root: string, runningCommit: string, availableCommit: string): Promise<AncestryCheck> {
  if (runningCommit === availableCommit) {
    return { newer: false, incomplete: false, transient: false };
  }
  try {
    await runGit(root, ["merge-base", "--is-ancestor", runningCommit, availableCommit]);
    return { newer: true, incomplete: false, transient: false };
  } catch (error) {
    if (error && typeof error === "object") {
      const failure = error as { code?: unknown; killed?: unknown; signal?: unknown };
      if (failure.killed !== true && !failure.signal && failure.code === 1) {
        return { newer: false, incomplete: false, transient: false };
      }
    }
    if (isStableGitFailure(error)) {
      return { newer: false, incomplete: true, transient: false };
    }
    return { newer: false, incomplete: true, transient: true };
  }
}

function parseVersion(text: string): string | undefined {
  const value = text.trim();
  return value.length <= 64 && /^v?\d+\.\d+\.\d+(?:[-+][\w.-]+)*$/.test(value) ? value : undefined;
}

function normalizeChangelogLine(rawLine: string): string | undefined {
  let text = rawLine.trim();
  if (!text) return undefined;
  while (/^>\s?/.test(text)) text = text.replace(/^>\s?/, "").trimStart();
  if (!text) return undefined;
  if (/^#{1,6}(?:\s|$)/.test(text)) return undefined;
  if (/^(?:`{3,}|~{3,})/.test(text)) return undefined;
  const compact = text.replace(/\s+/g, "");
  if (/^(?:-{3,}|\*{3,}|_{3,})$/.test(compact)) return undefined;

  let previous = "";
  do {
    previous = text;
    text = text
      .replace(/^(?:[-*+•–—]|\d+[.)]|[A-Za-z][.)])(?:\s+|$)/, "")
      .replace(/^\[[ xX]\]\s*/, "")
      .trimStart();
  } while (text !== previous);

  text = text
    .replace(/^\*\*([^*]+)\*\*(?=\s|$)/, "$1")
    .replace(/^__([^_]+)__(?=\s|$)/, "$1")
    .replace(/^~~(.+?)~~$/, "$1")
    .replace(/^(?:feat|fix|perf|refactor|chore|docs|build|style|test)(?:\([^)]+\))?!?:\s+/i, "")
    .replace(/\s+/g, " ")
    .trim();
  return text || undefined;
}

function changelogItems(changelog: string): string[] {
  const items: string[] = [];
  let inComment = false;
  for (const rawLine of changelog.split(/\r?\n/)) {
    const line = rawLine.trim();
    if (inComment) {
      if (line.includes("-->")) inComment = false;
      continue;
    }
    if (line.startsWith("<!--")) {
      if (!line.includes("-->")) inComment = true;
      continue;
    }
    const item = normalizeChangelogLine(rawLine);
    if (item) items.push(item);
  }
  return items;
}

function truncateChange(text: string): string {
  if (text.length <= MAX_CHANGE_LENGTH) return text;
  let cut = text.slice(0, MAX_CHANGE_LENGTH);
  const last = cut.charCodeAt(cut.length - 1);
  if (last >= 0xd800 && last <= 0xdbff) cut = cut.slice(0, -1);
  return cut;
}

type AddedChanges = {
  total: number;
  preview: string[];
  full: string[];
};

function addedChanges(runningChangelog: string, availableChangelog: string): AddedChanges {
  const remaining = new Map<string, number>();
  for (const item of changelogItems(runningChangelog)) {
    remaining.set(item, (remaining.get(item) ?? 0) + 1);
  }

  const preview: string[] = [];
  const full: string[] = [];
  let total = 0;
  for (const item of changelogItems(availableChangelog)) {
    const count = remaining.get(item) ?? 0;
    if (count > 0) {
      if (count === 1) remaining.delete(item);
      else remaining.set(item, count - 1);
      continue;
    }
    total += 1;
    if (full.length < MAX_FULL_CHANGE_ITEMS) {
      const change = truncateChange(item);
      full.push(change);
      if (preview.length < MAX_CHANGE_ITEMS) preview.push(change);
    }
  }
  return { total, preview, full };
}

function fullObjectHash(value: unknown): string | undefined {
  if (typeof value !== "string" || !FULL_OBJECT_HASH.test(value)) return undefined;
  return value.toLowerCase();
}

function sourceCommit(value: unknown): string | undefined {
  if (!value || typeof value !== "object" || Array.isArray(value)) return undefined;
  return fullObjectHash((value as Record<string, unknown>).sourceCommit);
}

async function computeReleaseNotes(
  root: string,
  runningCommit: string | undefined,
  availableCommit: string | undefined,
): Promise<TimedValue<LauncherReleaseNotes | undefined>> {
  try {
    const readVersion = (commit: string | undefined) => commit
      ? readGitFile(root, commit, VERSION_FILE)
      : Promise.resolve<GitFileRead>({ status: "missing" });
    const readChangelog = (commit: string | undefined) => commit
      ? readGitFile(root, commit, CHANGELOG_FILE)
      : Promise.resolve<GitFileRead>({ status: "missing" });
    const missingCommit = !runningCommit || !availableCommit;
    const ancestry = missingCommit
      ? Promise.resolve<AncestryCheck>({ newer: false, incomplete: true, transient: false })
      : targetIsNewer(root, runningCommit, availableCommit);

    const [runningVersionFile, runningChangelogFile, availableVersionFile, availableChangelogFile, check] = await Promise.all([
      readVersion(runningCommit),
      readChangelog(runningCommit),
      readVersion(availableCommit),
      readChangelog(availableCommit),
      ancestry,
    ]);

    const runningVersion = runningVersionFile.status === "ok" ? parseVersion(runningVersionFile.text) : undefined;
    const availableVersion = availableVersionFile.status === "ok" ? parseVersion(availableVersionFile.text) : undefined;
    const snapshotsComplete = runningVersionFile.status === "ok"
      && runningChangelogFile.status === "ok"
      && availableVersionFile.status === "ok"
      && availableChangelogFile.status === "ok"
      && runningVersion !== undefined
      && availableVersion !== undefined;
    const added = snapshotsComplete && check.newer
      ? addedChanges(runningChangelogFile.text, availableChangelogFile.text)
      : { total: 0, preview: [], full: [] };
    const changes = added.preview;
    const notes: LauncherReleaseNotes | undefined = runningVersion !== undefined
      || availableVersion !== undefined
      || changes.length > 0
      ? {
          ...(runningVersion !== undefined ? { runningVersion } : {}),
          ...(availableVersion !== undefined ? { availableVersion } : {}),
          changes,
          changeCount: added.total,
          fullChanges: added.full,
        }
      : undefined;

    const fileReads = [runningVersionFile, runningChangelogFile, availableVersionFile, availableChangelogFile];
    const transient = check.transient || fileReads.some((read) => read.status === "error");
    const incomplete = check.incomplete || fileReads.some((read) => read.status !== "ok");
    const ttlMs = transient ? TRANSIENT_FAILURE_TTL_MS : incomplete ? STABLE_FAILURE_TTL_MS : Infinity;
    return { value: notes, ttlMs };
  } catch {
    return { value: undefined, ttlMs: TRANSIENT_FAILURE_TTL_MS };
  }
}

export async function withLauncherReleaseNotes(
  root: string,
  freshness: Record<string, unknown>,
): Promise<Record<string, unknown>> {
  try {
    if (!freshness || typeof freshness !== "object" || typeof root !== "string" || !root.trim()) return freshness;
    const normalizedRoot = resolve(root);
    const runningCommit = sourceCommit(freshness.runningBuild);
    const availableCommit = freshness.availableBuildState === "not_built"
      ? fullObjectHash(freshness.diskHeadCommit)
      : sourceCommit(freshness.availableBuild);
    if (!runningCommit && !availableCommit) return freshness;

    const notes = await resultCache.get(
      JSON.stringify([normalizedRoot, runningCommit ?? "", availableCommit ?? ""]),
      () => computeReleaseNotes(normalizedRoot, runningCommit, availableCommit),
    );
    if (!notes) return freshness;
    return {
      ...freshness,
      releaseNotes: {
        ...(notes.runningVersion !== undefined ? { runningVersion: notes.runningVersion } : {}),
        ...(notes.availableVersion !== undefined ? { availableVersion: notes.availableVersion } : {}),
        changes: [...notes.changes],
        changeCount: notes.changeCount,
        fullChanges: [...notes.fullChanges],
      },
    };
  } catch {
    return freshness;
  }
}
