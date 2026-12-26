import { describe, expect, it } from "vitest";

import type { AgentConfigHealthIssue, AgentConfigWorkspaceAgent } from "../../api/types";

import {
  governanceStatusLabel,
  issueLabel,
  issueNextStep,
  issuePanelLabel,
  issueTone,
  modeLabel,
  runtimeEvidenceReasonLabel,
  runtimeNextStep,
  runtimeStatusLabel,
  runtimeStatusTone,
  workspaceHealthStatusLabel,
} from "./agentStatusPresentation";

function issue(severity: AgentConfigHealthIssue["severity"], code = "x"): AgentConfigHealthIssue {
  return {
    code,
    severity,
    title: `${severity}-title`,
    message: `${severity}-message`,
  } as AgentConfigHealthIssue;
}

describe("agentStatusPresentation", () => {
  it("ranks health tone by severity", () => {
    expect(issueTone([])).toBe("ok");
    expect(issueTone([issue("info")])).toBe("info");
    expect(issueTone([issue("warning"), issue("info")])).toBe("warning");
    expect(issueTone([issue("blocking"), issue("warning")])).toBe("blocking");
    expect(issueLabel([issue("blocking")], "zh")).toBe("阻塞");
    expect(issuePanelLabel([issue("info")], { statusReminders: "提醒", healthIssues: "问题" })).toBe("提醒");
    expect(issuePanelLabel([issue("warning")], { statusReminders: "提醒", healthIssues: "问题" })).toBe("问题");
  });

  it("labels tool governance request status", () => {
    expect(governanceStatusLabel("pending_review", "zh")).toBe("待审批");
    expect(governanceStatusLabel("applied", "en")).toBe("Applied");
    expect(governanceStatusLabel("rejected", "zh")).toBe("已拒绝");
  });

  it("labels workspace health and runtime states", () => {
    expect(workspaceHealthStatusLabel("blocked", "zh")).toBe("阻塞");
    expect(modeLabel("supervised_evolution", "en")).toBe("Supervised");

    const running = {
      status: "active",
      runtimeStatus: { state: "running", label: "Running" },
    } as AgentConfigWorkspaceAgent;
    expect(runtimeStatusTone(running)).toBe("running");
    expect(runtimeStatusLabel(running, "zh")).toBe("运行中");
    expect(runtimeNextStep(running, "zh")).toContain("会话");
  });

  it("uses readable runtime guidance and evidence labels", () => {
    const failed = {
      status: "active",
      runtimeStatus: { state: "failed", label: "Failed" },
    } as AgentConfigWorkspaceAgent;
    const unknown = {
      status: "active",
      runtimeStatus: { state: "unknown", label: "Unknown" },
    } as AgentConfigWorkspaceAgent;
    expect(runtimeNextStep(failed, "zh")).not.toMatch(/raw log|日志证据/);
    expect(runtimeNextStep(failed, "en")).not.toMatch(/raw log|log evidence/i);
    expect(runtimeNextStep(unknown, "zh")).not.toContain("WorkRun");
    expect(runtimeEvidenceReasonLabel("run", "zh")).toBe("来自本次运行");
    expect(runtimeEvidenceReasonLabel("source_run", "zh")).toBe("来自来源运行");
    expect(runtimeEvidenceReasonLabel("session", "zh")).toBe("来自关联会话");
    expect(runtimeEvidenceReasonLabel("fallback", "zh")).toBe("来自备用记录");
    expect(runtimeEvidenceReasonLabel("missing", "zh")).toBe("暂无运行记录");
    expect(runtimeEvidenceReasonLabel("missing", "en")).toBe("No run record yet");
  });

  it("guides next steps for inbox reminders", () => {
    const next = issueNextStep([issue("info", "pending_inbox_messages")], "zh");
    expect(next).toContain("Inbox");
  });
});
