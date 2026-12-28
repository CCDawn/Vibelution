import { describe, expect, it } from "vitest";
import { instanceWindowTitle } from "../src/windows/instanceWindowTitle.js";

describe("Electron instance window titles", () => {
  it("distinguishes workbench and Launcher roles", () => {
    expect(instanceWindowTitle("workbench", "main")).toBe("Vibelution 工作台");
    expect(instanceWindowTitle("workbench", "main", "/projects/Vibelution-dev")).toBe("Vibelution 开发工作台");
    expect(instanceWindowTitle("workbench", "main", "W:\\Projects\\Vibelution-dev")).toBe("Vibelution 开发工作台");
    expect(instanceWindowTitle("workbench", "branch+test", "/projects/Vibelution-dev")).toBe("Vibelution 测试工作台");
    expect(instanceWindowTitle("launcher", "main")).toBe("Vibelution 启动管理");
    expect(instanceWindowTitle("workbench", "supervisor")).toBe("Vibelution 测试工作台");
    expect(instanceWindowTitle("launcher", "supervisor")).toBe("Vibelution 启动管理");
    expect(instanceWindowTitle("workbench", "branch+codex/fix")).toBe("Vibelution 测试工作台");
    expect(instanceWindowTitle("workbench", "retired+old-branch")).toBe("Vibelution 测试工作台");
  });
});
