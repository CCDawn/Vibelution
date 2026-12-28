import { describe, expect, it } from "vitest";
import { currentInstanceWindowTitle, instanceWindowTitle } from "./instanceWindowTitle";
import shellSource from "./AppShell?raw";

describe("instance window titles", () => {
  it("keeps the workbench title off the full Launcher inventory path", () => {
    expect(shellSource).toContain("queryKeys.launcherCurrentInstance()");
    expect(shellSource).toContain("getCurrentInstanceIdentity({ signal })");
    expect(shellSource).not.toContain("getLocalBranchInstances");
    expect(shellSource).not.toContain("queryKeys.launcherBranchInstances()");
  });
  it("distinguishes workbench and Launcher roles", () => {
    expect(instanceWindowTitle("workbench", "main")).toBe("Vibelution 工作台");
    expect(instanceWindowTitle("launcher", "main")).toBe("Vibelution 启动管理");
    expect(instanceWindowTitle("workbench", "supervisor")).toBe("Vibelution 测试工作台");
    expect(instanceWindowTitle("launcher", "supervisor")).toBe("Vibelution 启动管理");
    expect(instanceWindowTitle("workbench", "branch+codex/fix")).toBe("Vibelution 测试工作台");
    expect(instanceWindowTitle("workbench", "retired+old-branch")).toBe("Vibelution 测试工作台");
  });

  it("uses environment titles without leaking legacy branch or build suffixes", () => {
    expect(currentInstanceWindowTitle("workbench", {
      currentId: "worktree:/srv/releases/vibe-4905058f4",
      currentShortName: "branch+vibe-4905058f4",
      currentWorkbenchTitle: "Vibelution 测试工作台 · vibe-4905058f4",
    })).toBe("Vibelution 工作台");
    expect(currentInstanceWindowTitle("workbench", {
      currentId: "worktree:sample",
      currentShortName: "branch+vibe-4905058f4",
    })).toBe("Vibelution 测试工作台");
    expect(currentInstanceWindowTitle("workbench", {
      items: [{ current: true, shortName: "main", path: "W:\\Projects\\Vibelution-dev" }],
    })).toBe("Vibelution 开发工作台");
    expect(currentInstanceWindowTitle("workbench", {
      items: [{ current: true, shortName: "branch+release", workbenchTitle: "Vibelution 工作台" }],
    })).toBe("Vibelution 工作台");
  });

  it("prefers the Launcher-assigned current titles", () => {
    expect(
      currentInstanceWindowTitle("workbench", {
        currentWorkbenchTitle: "supervisor 台",
        currentLauncherTitle: "supervisor 控",
      }),
    ).toBe("supervisor 台");
    expect(
      currentInstanceWindowTitle("launcher", {
        currentWorkbenchTitle: "supervisor 台",
        currentLauncherTitle: "supervisor 控",
      }),
    ).toBe("supervisor 控");
  });
});
