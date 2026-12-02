import { describe, expect, it } from "vitest";

import type { BackendHealth, CodeFreshness } from "../api/types";
import { readLoadedReleaseId, resolvePageFreshnessAction } from "./codeFreshnessAction";

function freshnessWithLayers(requiredAction: string, verdict: CodeFreshness["verdict"] = "current"): CodeFreshness {
  return {
    schemaVersion: 3,
    verdict,
    backend: {
      available: true,
      behind: false,
      behindCount: 0,
      reason: "",
      running: null,
      disk: null,
    },
    frontend: { available: true, stale: false, reason: "", builtFromCommit: "", frontendTree: "" },
    layers: {
      frontend: { current: true, action: "none" },
      backend: { current: true, action: "none" },
      desktopShell: { current: true, action: "none" },
    },
    requiredAction: requiredAction as CodeFreshness["requiredAction"],
  } as CodeFreshness;
}

function health(partial: Partial<BackendHealth>): BackendHealth {
  return { status: "ok", ...partial } as BackendHealth;
}

describe("resolvePageFreshnessAction — legacy backends without layers", () => {
  it("keeps the historical verdict behavior: behind verdicts ask for a restart", () => {
    for (const verdict of ["backend_behind", "frontend_behind", "backend_and_frontend_behind"] as const) {
      expect(resolvePageFreshnessAction({ freshness: { verdict } as CodeFreshness, health: null, loadedRelease: "" }))
        .toEqual({ action: "restart_backend" });
    }
  });

  it("keeps current, unknown, and missing verdicts silent", () => {
    for (const freshness of [
      { verdict: "current" },
      { verdict: "unknown" },
      undefined,
      null,
    ]) {
      expect(resolvePageFreshnessAction({ freshness: freshness as CodeFreshness, health: null, loadedRelease: "" }))
        .toEqual({ action: "none" });
    }
  });
});

describe("resolvePageFreshnessAction — layered requiredAction", () => {
  it("maps replace_shell and restart_backend straight through", () => {
    expect(resolvePageFreshnessAction({
      freshness: freshnessWithLayers("replace_shell"),
      health: health({ servingRelease: "release-a", activeRelease: "release-a" }),
      loadedRelease: "release-a",
    })).toEqual({ action: "replace_shell" });
    expect(resolvePageFreshnessAction({
      freshness: freshnessWithLayers("restart_backend"),
      health: health({ servingRelease: "release-a", activeRelease: "release-a" }),
      loadedRelease: "release-a",
    })).toEqual({ action: "restart_backend" });
  });

  it("reload_assistant_host needs nothing from this page", () => {
    expect(resolvePageFreshnessAction({
      freshness: freshnessWithLayers("reload_assistant_host"),
      health: health({ servingRelease: "release-a", activeRelease: "release-a" }),
      loadedRelease: "release-a",
    })).toEqual({ action: "none" });
  });

  it("reload_assistant_host still honors a switched-elsewhere document reload", () => {
    expect(resolvePageFreshnessAction({
      freshness: freshnessWithLayers("reload_assistant_host"),
      health: health({ servingRelease: "release-new", activeRelease: "release-new" }),
      loadedRelease: "release-old",
    })).toEqual({ action: "reload_page", needsSwitchFirst: false, reloadedFromSwitch: true });
  });

  it("reload_page with a pending switch asks to switch first", () => {
    expect(resolvePageFreshnessAction({
      freshness: freshnessWithLayers("reload_page"),
      health: health({ servingRelease: "release-old", activeRelease: "release-new" }),
      loadedRelease: "release-old",
    })).toEqual({ action: "reload_page", needsSwitchFirst: true, reloadedFromSwitch: false });
  });

  it("reload_page with the switch already applied asks for a plain reload", () => {
    expect(resolvePageFreshnessAction({
      freshness: freshnessWithLayers("reload_page"),
      health: health({ servingRelease: "release-new", activeRelease: "release-new" }),
      loadedRelease: "release-new",
    })).toEqual({ action: "reload_page", needsSwitchFirst: false, reloadedFromSwitch: false });
  });

  it("reload_page without comparable health releases degrades to a plain reload", () => {
    expect(resolvePageFreshnessAction({
      freshness: freshnessWithLayers("reload_page"),
      health: health({}),
      loadedRelease: "",
    })).toEqual({ action: "reload_page", needsSwitchFirst: false, reloadedFromSwitch: false });
  });
});

describe("resolvePageFreshnessAction — none with a stale loaded document", () => {
  it("asks for a reload when the backend already serves a different release", () => {
    expect(resolvePageFreshnessAction({
      freshness: freshnessWithLayers("none"),
      health: health({ servingRelease: "release-new", activeRelease: "release-new" }),
      loadedRelease: "release-old",
    })).toEqual({ action: "reload_page", needsSwitchFirst: false, reloadedFromSwitch: true });
  });

  it("stays silent when the loaded release matches serving or either side is unknown", () => {
    const freshness = freshnessWithLayers("none");
    expect(resolvePageFreshnessAction({
      freshness, health: health({ servingRelease: "release-new" }), loadedRelease: "release-new",
    })).toEqual({ action: "none" });
    expect(resolvePageFreshnessAction({
      freshness, health: health({ servingRelease: "release-new" }), loadedRelease: "",
    })).toEqual({ action: "none" });
    expect(resolvePageFreshnessAction({
      freshness, health: health({}), loadedRelease: "release-old",
    })).toEqual({ action: "none" });
  });

  it("ignores a behind verdict once layers exist and nothing is required", () => {
    const freshness = { ...freshnessWithLayers("none", "backend_behind"), backend: { ...freshnessWithLayers("none").backend, behind: true, behindCount: 2 } };
    expect(resolvePageFreshnessAction({
      freshness, health: health({ servingRelease: "release-a", activeRelease: "release-a" }), loadedRelease: "release-a",
    })).toEqual({ action: "none" });
  });
});

describe("readLoadedReleaseId", () => {
  it("reads the injected release meta", () => {
    const meta = { content: "release-abc123  " } as HTMLMetaElement;
    const doc = { querySelector: (selector: string) => (selector === 'meta[name="vibelution-release"]' ? meta : null) } as unknown as Document;
    expect(readLoadedReleaseId(doc)).toBe("release-abc123");
  });

  it("returns empty without the meta or without a document", () => {
    const doc = { querySelector: () => null } as unknown as Document;
    expect(readLoadedReleaseId(doc)).toBe("");
    expect(readLoadedReleaseId(null)).toBe("");
    expect(readLoadedReleaseId(undefined)).toBe("");
  });
});
