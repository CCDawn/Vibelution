import { beforeEach, describe, expect, it, vi } from "vitest";

import {
  UPDATE_BANNER_DISMISSED_STORAGE_KEY,
  assistantHostBusyNote,
  assistantHostReloadBannerCopy,
  assistantHostReloadFailedNote,
  isUpdateBannerVerdict,
  isLauncherUpdateAvailable,
  updateRestartTarget,
  resolveUpdateRestartTarget,
  launcherUpdateBannerCopy,
  frontendUpdateBannerCopy,
  frontendReloadBannerCopy,
  frontendSwitchRejectedNote,
  readStoredUpdateBannerDismissedHead,
  shouldShowUpdateBanner,
  storeUpdateBannerDismissedHead,
  updateBannerAssistantReloadLabel,
  updateBannerCopy,
  updateBannerHeadToken,
  updateBannerReloadLabel,
  updateBannerRestartHoldsForShellExit,
  updateBannerRestartLabel,
  updateBannerRestartReloadsDocument,
  updateBannerSwitchAndReloadLabel,
  updateBannerSwitchPendingLabel,
  updateBannerTriggerLabel,
} from "./updateBanner";

describe("resolveUpdateRestartTarget", () => {
  it("ignores legacy update flags for an unidentified desktop without hiding confirmed differences", () => {
    const read = { current: null, label: "", shellStale: true, updateAvailable: true, runningBuild: null,
      shellReason: "missing_provenance", availableBuildState: "not_built" as const };
    expect(isLauncherUpdateAvailable(read)).toBe(false);
    expect(updateRestartTarget(read)).toBe("unknown");
    expect(isLauncherUpdateAvailable({ ...read, shellReason: "provenance_mismatch" })).toBe(true);
  });
  it("waits for a fresh version before choosing the restart target", async () => {
    let resolve!: (value: { current: boolean; label: string }) => void;
    const readFreshness = vi.fn(() => new Promise<{ current: boolean; label: string }>((done) => { resolve = done; }));
    let settled = false;
    const result = resolveUpdateRestartTarget({ hasBridge: true, readFreshness }).then((target) => { settled = true; return target; });
    await Promise.resolve();
    expect(settled).toBe(false);
    resolve({ current: false, label: "stale" });
    expect(await result).toBe("shell");
  });

  it("uses the workbench only with a current version or no bridge", async () => {
    const readFreshness = vi.fn().mockResolvedValue({ current: true, label: "current" });
    await expect(resolveUpdateRestartTarget({ hasBridge: true, readFreshness })).resolves.toBe("workbench");
    readFreshness.mockClear();
    await expect(resolveUpdateRestartTarget({ hasBridge: false, readFreshness })).resolves.toBe("workbench");
    expect(readFreshness).not.toHaveBeenCalled();
  });

  it("rejects unknown or missing versions and preserves read failures", async () => {
    for (const value of [undefined, { current: null, label: "unknown" }]) {
      await expect(resolveUpdateRestartTarget({ hasBridge: true, readFreshness: async () => value as never })).rejects.toThrow("UPDATE_VERSION_UNAVAILABLE");
    }
    const error = new Error("offline");
    await expect(resolveUpdateRestartTarget({ hasBridge: true, readFreshness: async () => { throw error; } })).rejects.toBe(error);
  });

  it("uses the short workbench restart when only the frontend release differs", () => {
    expect(updateRestartTarget({
      current: false,
      label: "frontend",
      runningBuild: { kind: "unpackaged", id: "old-release", sourceCommit: "b".repeat(40) } as never,
      availableBuild: { kind: "unpackaged", id: "new-release", sourceCommit: "b".repeat(40) } as never,
      availableBuildState: "ready",
      diskHeadCommit: "b".repeat(40),
      updateAvailable: true,
    })).toBe("workbench");
  });

  it("keeps the shell path when the packaged backend source is behind", () => {
    expect(updateRestartTarget({
      current: false,
      label: "backend",
      runningBuild: { kind: "packaged", id: "old-release", sourceCommit: "a".repeat(40) } as never,
      availableBuild: { kind: "packaged", id: "new-release", sourceCommit: "b".repeat(40) } as never,
      availableBuildState: "ready",
      diskHeadCommit: "b".repeat(40),
      updateAvailable: true,
    })).toBe("shell");
  });

  it("keeps the workbench restart when an unpackaged shell provenance lags the checkout", () => {
    expect(updateRestartTarget({
      current: true,
      label: "current",
      shellStale: false,
      runningBuild: { kind: "unpackaged", id: "dist-release", sourceCommit: "a".repeat(40) } as never,
      availableBuild: { kind: "unpackaged", id: "dist-release", sourceCommit: "a".repeat(40) } as never,
      availableBuildState: "ready",
      diskHeadCommit: "b".repeat(40),
      updateAvailable: false,
    })).toBe("workbench");
  });
});

describe("updateBanner verdict gate", () => {
  it("updates the desktop shell and project in one operation whenever the shell is behind", () => {
    for (const verdict of ["current", "backend_behind", "frontend_behind", "backend_and_frontend_behind"] as const) {
      const launcherFreshness = { current: false, label: "stale", shellStale: true };
      expect(shouldShowUpdateBanner({ verdict, diskHead: "new-head", dismissedHead: "", launcherFreshness })).toBe(true);
      expect(updateRestartTarget(launcherFreshness)).toBe("shell");
    }
    expect(updateRestartTarget({ current: true, label: "current" })).toBe("workbench");
    expect(updateRestartTarget({ current: null, label: "unknown" })).toBe("unknown");
    expect(updateRestartTarget(undefined)).toBe("unknown");
  });
  it("prompts for stale backend or frontend code", () => {
    expect(isUpdateBannerVerdict("backend_behind")).toBe(true);
    expect(isUpdateBannerVerdict("backend_and_frontend_behind")).toBe(true);
    expect(isUpdateBannerVerdict("frontend_behind")).toBe(true);
  });

  it("does not prompt for current or unknown verdicts", () => {
    expect(isUpdateBannerVerdict("current")).toBe(false);
    expect(isUpdateBannerVerdict("unknown")).toBe(false);
    expect(isUpdateBannerVerdict(undefined)).toBe(false);
    expect(isUpdateBannerVerdict(null)).toBe(false);
  });
});

describe("shouldShowUpdateBanner", () => {
  it("keeps a dismissal when backend and Launcher return different lengths of the same commit", () => {
    const fullHead = "a1b2c3d4e5f67890123456789012345678901234ab";
    const shortHead = fullHead.slice(0, 12);
    const launcherFreshness = { current: false, label: "stale" };
    expect(shouldShowUpdateBanner({ verdict: "current", diskHead: fullHead, dismissedHead: shortHead, launcherFreshness })).toBe(false);
    expect(shouldShowUpdateBanner({ verdict: "current", diskHead: shortHead, dismissedHead: fullHead, launcherFreshness })).toBe(false);
    expect(shouldShowUpdateBanner({ verdict: "current", diskHead: "b1b2c3d4e5f6", dismissedHead: fullHead, launcherFreshness })).toBe(true);
  });
  it("keeps a stale Launcher visible even when the workbench is current", () => {
    const launcherFreshness = { current: false, label: "stale", shellStale: true };
    expect(shouldShowUpdateBanner({ verdict: "current", diskHead: "new-head", dismissedHead: "", launcherFreshness })).toBe(true);
    expect(shouldShowUpdateBanner({ verdict: "current", diskHead: "new-head", dismissedHead: "new-head", launcherFreshness })).toBe(false);
    expect(isLauncherUpdateAvailable({ current: null, label: "unknown" })).toBe(false);
    expect(isLauncherUpdateAvailable({ current: true, label: "current" })).toBe(false);
    expect(launcherUpdateBannerCopy("zh").detail).toContain("换上最新桌面壳");
    expect(launcherUpdateBannerCopy("zh").detail).not.toContain("打开启动管理");
    expect(launcherUpdateBannerCopy("en").detail).toContain("desktop shell");
    expect(frontendUpdateBannerCopy("zh").title).toContain("前端有更新");
    expect(updateBannerRestartLabel("zh")).toBe("重启更新");
  });
  it("shows when the backend is behind and no dismissal matches the disk HEAD", () => {
    expect(shouldShowUpdateBanner({
      verdict: "backend_behind",
      diskHead: "e91a851dfabc",
      dismissedHead: "",
    })).toBe(true);
    expect(shouldShowUpdateBanner({
      verdict: "backend_and_frontend_behind",
      diskHead: "e91a851dfabc",
      dismissedHead: "0d6622f79old",
    })).toBe(true);
  });

  it("stays hidden for current verdicts, missing HEAD, and a matching dismissal", () => {
    expect(shouldShowUpdateBanner({
      verdict: "current",
      diskHead: "e91a851dfabc",
      dismissedHead: "",
    })).toBe(false);
    expect(shouldShowUpdateBanner({
      verdict: "backend_behind",
      diskHead: "",
      dismissedHead: "",
    })).toBe(false);
    expect(shouldShowUpdateBanner({
      verdict: "backend_behind",
      diskHead: undefined,
      dismissedHead: "",
    })).toBe(false);
    // Dismissed for THIS commit: no repeat, ...
    expect(shouldShowUpdateBanner({
      verdict: "backend_behind",
      diskHead: "e91a851dfabc",
      dismissedHead: "e91a851dfabc",
    })).toBe(false);
    // ... but a NEW commit re-prompts.
    expect(shouldShowUpdateBanner({
      verdict: "backend_behind",
      diskHead: "newcommit999",
      dismissedHead: "e91a851dfabc",
    })).toBe(true);
  });
});

describe("updateBannerCopy", () => {
  it("bilingual title carries the restart-to-apply message", () => {
    expect(updateBannerCopy("zh", "e91a851dfabc", false).title).toBe("代码已更新，重启后生效");
    expect(updateBannerCopy("en", "e91a851dfabc", false).title).toBe("Code updated — restart to apply");
  });

  it("detail names the moved-ahead main with a short commit token", () => {
    expect(updateBannerCopy("zh", "e91a851dfabc", false).detail).toBe("main 已前进到 @e91a851。");
    expect(updateBannerCopy("en", "e91a851dfabc", false).detail).toBe("main has moved ahead to @e91a851.");
  });

  it("mentions the frontend build only when it is also behind", () => {
    expect(updateBannerCopy("zh", "e91a851dfabc", true).detail)
      .toBe("main 已前进到 @e91a851。 重启会同时加载新的前端构建。");
    expect(updateBannerCopy("en", "e91a851dfabc", true).detail)
      .toBe("main has moved ahead to @e91a851. The restart also loads the new frontend build.");
  });

  it("degrades gracefully without a HEAD", () => {
    expect(updateBannerHeadToken("")).toBe("");
    expect(updateBannerCopy("zh", "", false).detail).toBe("main 已前进。");
  });

  it("speaks about uncommitted workspace changes when only the dirty digest differs", () => {
    // behindCount null/0 with a behind verdict = no new commits on main; the
    // copy must not claim that main moved ahead.
    for (const commitsBehind of [null, 0]) {
      const zh = updateBannerCopy("zh", "e91a851dfabc", false, commitsBehind);
      expect(zh.title).toBe("工作区有未提交变化，重启后生效");
      expect(zh.detail).toContain("工作区");
      expect(zh.detail).not.toContain("main 已前进");

      const en = updateBannerCopy("en", "e91a851dfabc", false, commitsBehind);
      expect(en.title).toBe("Working tree changed — restart to apply");
      expect(en.detail).toContain("working-tree state");
      expect(en.detail).not.toContain("main has moved ahead");
    }
  });

  it("keeps the moved-ahead copy for real commit divergence and unknown counts", () => {
    expect(updateBannerCopy("zh", "e91a851dfabc", false, 3).detail).toBe("main 已前进到 @e91a851。");
    // A caller that cannot tell keeps the previous framing.
    expect(updateBannerCopy("zh", "e91a851dfabc", false, undefined).detail).toBe("main 已前进到 @e91a851。");
  });

  it("still mentions the frontend build in the dirty-workspace variant when it is also behind", () => {
    expect(updateBannerCopy("zh", "e91a851dfabc", true, null).detail)
      .toBe("运行中的代码基于较早的工作区状态，重启后会按当前代码运行。 重启会同时加载新的前端构建。");
    expect(updateBannerCopy("en", "e91a851dfabc", true, null).detail)
      .toBe("The running code was loaded from an earlier working-tree state; restart to serve the current changes. The restart also loads the new frontend build.");
  });
});

describe("layered reload copy", () => {
  it("assistant-host reload copy names the host, not the page, bilingually", () => {
    expect(assistantHostReloadBannerCopy("zh").title).toBe("个人助理需要重载才能用上新代码");
    expect(assistantHostReloadBannerCopy("zh").detail).toContain("本页面不受影响");
    expect(assistantHostReloadBannerCopy("en").title).toContain("Personal assistant");
    expect(updateBannerAssistantReloadLabel("zh")).toBe("重载个人助理");
    expect(updateBannerAssistantReloadLabel("en")).toBe("Reload personal assistant");
    expect(assistantHostBusyNote("zh")).toBe("个人助理正在处理任务。空闲后会尝试自动重载，也可稍后手动重试。");
    expect(assistantHostBusyNote("en")).toContain("try to reload when idle");
    expect(assistantHostReloadFailedNote("zh")).toBe("重载个人助理失败，可稍后重试");
    expect(assistantHostReloadFailedNote("en")).toContain("Failed to reload the personal assistant");
  });

  it("reload copy promises a refresh instead of a restart, bilingually", () => {
    expect(frontendReloadBannerCopy("zh").title).toBe("界面有更新，刷新即可生效");
    expect(frontendReloadBannerCopy("zh").detail).toContain("不需要重启");
    expect(frontendReloadBannerCopy("en").title).toContain("refresh to apply");
    expect(frontendReloadBannerCopy("en").detail).toContain("no restart is needed");
  });

  it("action labels distinguish refresh from switch-and-refresh", () => {
    expect(updateBannerReloadLabel("zh")).toBe("刷新页面");
    expect(updateBannerSwitchAndReloadLabel("zh")).toBe("切换并刷新");
    expect(updateBannerSwitchPendingLabel("zh")).toBe("正在切换…");
    expect(updateBannerReloadLabel("en")).toBe("Refresh page");
    expect(updateBannerSwitchAndReloadLabel("en")).toBe("Switch and refresh");
    expect(updateBannerSwitchPendingLabel("en")).toBe("Switching…");
  });

  it("topbar trigger reads refresh for reload-only states and update otherwise", () => {
    expect(updateBannerTriggerLabel("zh", true)).toBe("待刷新");
    expect(updateBannerTriggerLabel("zh", false)).toBe("有更新");
    expect(updateBannerTriggerLabel("en", true)).toBe("Refresh ready");
    expect(updateBannerTriggerLabel("en", false)).toBe("Update available");
  });

  it("switch rejection copy names the backend restart requirement", () => {
    expect(frontendSwitchRejectedNote("zh")).toContain("重启后端");
    expect(frontendSwitchRejectedNote("en")).toContain("restarting the backend");
  });
});

describe("updateBannerRestartReloadsDocument", () => {
  it("reloads the open document after an accepted restart so the new frontend build loads", () => {
    expect(updateBannerRestartReloadsDocument(undefined)).toBe(true);
    expect(updateBannerRestartReloadsDocument("")).toBe(true);
    expect(updateBannerRestartReloadsDocument("restart_accepted", true)).toBe(true);
  });

  it("leaves the current document in place when the restart was only queued", () => {
    expect(updateBannerRestartReloadsDocument("restart_queued")).toBe(false);
    expect(updateBannerRestartReloadsDocument(" restart_queued ")).toBe(false);
    expect(updateBannerRestartReloadsDocument("restart_queued", true)).toBe(false);
  });

  it("leaves the current document in place when the Launcher rejects the restart", () => {
    expect(updateBannerRestartReloadsDocument("user_restart_pause_failed", false)).toBe(false);
    expect(updateBannerRestartReloadsDocument("unexpected_rejection", false)).toBe(false);
  });

  it("keeps the overlay and does not reload when the desktop shell is being replaced", () => {
    expect(updateBannerRestartReloadsDocument("restart_accepted", true, "restart-latest-shell")).toBe(false);
    expect(updateBannerRestartHoldsForShellExit("restart-latest-shell", true)).toBe(true);
    expect(updateBannerRestartHoldsForShellExit("restart-latest-shell", false)).toBe(false);
    expect(updateBannerRestartHoldsForShellExit("restart", true)).toBe(false);
  });
});

describe("updateBanner dismissed-head storage", () => {
  beforeEach(() => {
    const store = new Map<string, string>();
    vi.stubGlobal("localStorage", {
      getItem: (key: string) => store.get(key) ?? null,
      setItem: (key: string, value: string) => {
        store.set(key, value);
      },
    });
    vi.stubGlobal("window", { localStorage: globalThis.localStorage });
  });

  it("persists the dismissed commit under the dedicated key", () => {
    expect(readStoredUpdateBannerDismissedHead()).toBe("");
    storeUpdateBannerDismissedHead("e91a851dfabc");
    expect(readStoredUpdateBannerDismissedHead()).toBe("e91a851dfabc");
    expect(localStorage.getItem(UPDATE_BANNER_DISMISSED_STORAGE_KEY)).toBe("e91a851dfabc");
  });

  it("falls back to the in-memory dismissal when storage throws", () => {
    vi.stubGlobal("localStorage", {
      getItem: () => {
        throw new Error("storage blocked");
      },
      setItem: () => {
        throw new Error("storage blocked");
      },
    });
    vi.stubGlobal("window", { localStorage: globalThis.localStorage });
    expect(readStoredUpdateBannerDismissedHead()).toBe("");
    expect(() => storeUpdateBannerDismissedHead("e91a851dfabc")).not.toThrow();
  });

  it("reads nothing when window is unavailable", () => {
    vi.stubGlobal("window", undefined);
    expect(readStoredUpdateBannerDismissedHead()).toBe("");
    expect(() => storeUpdateBannerDismissedHead("e91a851dfabc")).not.toThrow();
  });
});
