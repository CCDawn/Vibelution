import { describe, expect, it } from "vitest";

import type { SessionExternalToolApprovalPreview } from "../../api/chat";
import {
  externalToolApprovalPreviewText,
  readableToolApprovalJson,
} from "./toolApprovalPreview";
import { toolApprovalRiskLabel } from "./toolApprovalLabels";

const preview: SessionExternalToolApprovalPreview = {
  taskId: "eat-task-1",
  sessionId: "session-a",
  agentId: "agent-a",
  requestId: "req-1",
  turnId: "turn-a",
  callId: "call-1",
  toolName: "exec_command",
  revision: "a".repeat(64),
  approval: "on_request",
  risk: "execute",
  permissionPreset: "request_approval",
  decisionFingerprint: "decision-a",
  configRevision: 3,
  configHash: "config-hash-a",
  argumentsJson: '{"command":"echo \\u202e hidden","count":9007199254740993}',
  executionArgumentsJson: '{"command":"echo \\u202e hidden","count":9007199254740993,"timeoutSeconds":30}',
};

describe("external task approval preview formatting", () => {
  it("decodes JSON strings without rounding large integers and escapes direction controls", () => {
    const readable = readableToolApprovalJson(preview.argumentsJson);
    expect(readable).toContain("9007199254740993");
    expect(readable).toContain("\\u202e");
    expect(readable).not.toContain("\u202e");
  });

  it("shows identity and both complete original and execution arguments", () => {
    const zh = externalToolApprovalPreviewText(preview, "zh");
    expect(zh).toContain("任务 ID: eat-task-1");
    expect(zh).toContain("完整原始参数:");
    expect(zh).toContain("完整执行参数（含默认值）:");
    expect(zh).toContain("9007199254740993");
    expect(zh).toContain("timeoutSeconds");
    expect(zh).toContain(toolApprovalRiskLabel("execute", "zh"));

    const en = externalToolApprovalPreviewText(preview, "en");
    expect(en).toContain("Task ID: eat-task-1");
    expect(en).toContain("Complete original arguments:");
    expect(en).toContain("Complete execution arguments (including defaults):");
    expect(en).toContain("9007199254740993");
  });
});
