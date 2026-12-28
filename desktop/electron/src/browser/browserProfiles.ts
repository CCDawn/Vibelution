import { randomUUID } from "node:crypto";
import { mkdirSync, readFileSync, renameSync, rmSync, writeFileSync } from "node:fs";
import { dirname, isAbsolute } from "node:path";

export type BrowserProfileKind = "global" | "account" | "project" | "temporary";
export type NewBrowserProfileKind = Exclude<BrowserProfileKind, "global">;
export type BrowserProfile = { id: string; label: string; kind: BrowserProfileKind; allowAgent: boolean };
export type BrowserAccounts = { activeId: string; profiles: BrowserProfile[] };

const GLOBAL_PROFILE: BrowserProfile = { id: "global", label: "全局", kind: "global", allowAgent: true };
const GLOBAL_PARTITION = "persist:vibelution-assistant-browser";

export function isNewBrowserProfileKind(value: unknown): value is NewBrowserProfileKind {
  return value === "account" || value === "project" || value === "temporary";
}
export function isBrowserProfileId(value: unknown): value is string {
  return value === GLOBAL_PROFILE.id || (typeof value === "string" && /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/.test(value));
}
export function isBrowserProfileLabel(value: unknown): value is string {
  return typeof value === "string" && value.trim().length > 0 && value.length <= 80
    && !/[\u0000-\u001f\u007f\ud800-\udfff]/u.test(value);
}
export function browserPartition(profile: BrowserProfile): string {
  if (profile.kind === "global") return GLOBAL_PARTITION;
  const partition = `vibelution-assistant-browser-profile-${profile.id}`;
  return profile.kind === "temporary" ? partition : `persist:${partition}`;
}

function validStoredProfile(value: unknown): value is BrowserProfile {
  if (!value || typeof value !== "object") return false;
  const { id, label, kind, allowAgent } = value as Partial<BrowserProfile>;
  return isBrowserProfileId(id) && isBrowserProfileLabel(label) && typeof allowAgent === "boolean"
    && (id === GLOBAL_PROFILE.id ? kind === "global" : kind === "account" || kind === "project");
}

/** Main-process metadata only. Chromium owns the contents of each partition. */
export class BrowserProfiles {
  private accounts: BrowserAccounts = { activeId: GLOBAL_PROFILE.id, profiles: [{ ...GLOBAL_PROFILE }] };

  constructor(private readonly path?: string) {
    if (!path) return;
    if (!isAbsolute(path)) throw new Error("BROWSER_PROFILES_PATH_INVALID");
    let raw: string;
    try {
      raw = readFileSync(path, "utf8");
    } catch (error) {
      if ((error as NodeJS.ErrnoException).code === "ENOENT") return;
      throw new Error("BROWSER_PROFILES_READ_FAILED");
    }
    try {
      const stored = JSON.parse(raw);
      if (stored.version !== 1 || !Array.isArray(stored.profiles) || !stored.profiles.every(validStoredProfile)) {
        throw new Error("invalid profiles");
      }
      const profiles: BrowserProfile[] = stored.profiles.map(({ id, label, kind, allowAgent }: BrowserProfile) => ({ id, label, kind, allowAgent }));
      const ids = new Set(profiles.map(profile => profile.id));
      if (ids.size !== profiles.length || !ids.has(GLOBAL_PROFILE.id) || !ids.has(stored.activeId)) {
        throw new Error("invalid profile selection");
      }
      this.accounts = { activeId: stored.activeId, profiles };
    } catch {
      throw new Error("BROWSER_PROFILES_READ_FAILED");
    }
  }

  snapshot(): BrowserAccounts {
    return { activeId: this.accounts.activeId, profiles: this.accounts.profiles.map(profile => ({ ...profile })) };
  }

  get active(): BrowserProfile {
    return this.get(this.accounts.activeId)!;
  }

  get(id: string): BrowserProfile | undefined {
    return this.accounts.profiles.find(profile => profile.id === id);
  }

  create(kind: NewBrowserProfileKind, label: string): void {
    this.update({
      ...this.accounts,
      profiles: [...this.accounts.profiles, { id: randomUUID(), label: label.trim(), kind, allowAgent: false }],
    }, kind !== "temporary");
  }

  select(profile: BrowserProfile): void {
    if (profile.id === this.accounts.activeId) return;
    this.update({ ...this.accounts, activeId: profile.id }, true);
  }

  setAgentAccess(profile: BrowserProfile, allowed: boolean): void {
    if (profile.allowAgent === allowed) return;
    this.update({
      ...this.accounts,
      profiles: this.accounts.profiles.map(entry => entry.id === profile.id ? { ...entry, allowAgent: allowed } : entry),
    }, profile.kind !== "temporary");
  }

  private update(accounts: BrowserAccounts, persist: boolean): void {
    if (persist && this.path) {
      const profiles = accounts.profiles.filter(profile => profile.kind !== "temporary");
      const activeId = profiles.some(profile => profile.id === accounts.activeId) ? accounts.activeId : GLOBAL_PROFILE.id;
      const temporary = `${this.path}.${randomUUID()}.tmp`;
      try {
        mkdirSync(dirname(this.path), { recursive: true });
        writeFileSync(temporary, JSON.stringify({ version: 1, activeId, profiles }), { flag: "wx", mode: 0o600 });
        renameSync(temporary, this.path);
      } catch {
        try { rmSync(temporary, { force: true }); } catch { /* Preserve the original write failure. */ }
        throw new Error("BROWSER_PROFILES_WRITE_FAILED");
      }
    }
    this.accounts = accounts;
  }
}
