import { beforeEach, describe, expect, it, vi } from "vitest";

import {
  fetchSessionToolApprovalExternalPreview,
  parseSessionExternalToolApprovalPreview,
  resolveSessionToolApprovalExternalDecision,
  type SessionExternalToolApprovalPreview,
} from "./chat";
import type { SessionToolApprovalRequest } from "./types";

const { fetchJsonMock } = vi.hoisted(() => ({ fetchJsonMock: vi.fn() }));
vi.mock("./client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("./client")>();
  return { ...actual, fetchJson: fetchJsonMock };
});

beforeEach(() => {
  fetchJsonMock.mockReset();
});

const revision = "a".repeat(64);

function request(overrides: Partial<SessionToolApprovalRequest> = {}): SessionToolApprovalRequest {
  return {
    requestId: "req-1",
    sessionId: "session-a",
    turnId: "turn-a",
    agentId: "agent-a",
    callId: "call-1",
    toolName: "exec_command",
    approval: "on_request",
    risk: "execute",
    argumentsHash: "hash",
    argumentSummary: { command: "echo ready" },
    sessionGrantScope: { kind: "shell_command_family", family: "echo" },
    decisionFingerprint: "decision-a",
    configRevision: 3,
    configHash: "config-hash-a",
    permissionPreset: "request_approval",
    availableDecisions: ["accept", "decline", "cancel"],
    externalTaskApproval: true,
    createdAt: "2026-01-01T00:00:00Z",
    status: "pending",
    decision: null,
    resolvedAt: null,
    ...overrides,
  };
}

function preview(overrides: Partial<SessionExternalToolApprovalPreview> = {}): SessionExternalToolApprovalPreview {
  return {
    taskId: "eat-task-1",
    sessionId: "session-a",
    agentId: "agent-a",
    requestId: "req-1",
    turnId: "turn-a",
    callId: "call-1",
    toolName: "exec_command",
    revision,
    approval: "on_request",
    risk: "execute",
    permissionPreset: "request_approval",
    decisionFingerprint: "decision-a",
    configRevision: 3,
    configHash: "config-hash-a",
    argumentsJson: '{"command":"echo ready","value":9007199254740993}',
    executionArgumentsJson: '{"command":"echo ready","value":9007199254740993,"timeoutSeconds":30}',
    ...overrides,
  };
}

describe("session external tool approval API", () => {
  it("loads a bound preview and validates its complete identity", async () => {
    fetchJsonMock.mockResolvedValueOnce(preview());
    const current = request();
    await expect(fetchSessionToolApprovalExternalPreview(current)).resolves.toEqual(preview());
    expect(fetchJsonMock).toHaveBeenCalledWith(
      "/api/sessions/session-a/tool-approvals/req-1/external-preview",
    );
  });

  it("rejects preview identity, revision, field-set and argument corruption", () => {
    const current = request();
    expect(parseSessionExternalToolApprovalPreview(preview(), current)).toEqual(preview());
    const missingTaskId = { ...preview() } as Record<string, unknown>;
    delete missingTaskId.taskId;
    const cases: unknown[] = [
      preview({ sessionId: "other" }),
      preview({ requestId: "other" }),
      preview({ agentId: "other" }),
      preview({ turnId: "other" }),
      preview({ callId: "other" }),
      preview({ toolName: "other" }),
      preview({ approval: "other" }),
      preview({ risk: "other" }),
      preview({ permissionPreset: "other" }),
      preview({ decisionFingerprint: "other" }),
      preview({ configRevision: 4 }),
      preview({ configHash: "other" }),
      preview({ revision: "a".repeat(63) }),
      preview({ revision: "A".repeat(64) }),
      preview({ revision: `${revision} ` }),
      preview({ taskId: "" }),
      preview({ argumentsJson: "not-json" }),
      preview({ executionArgumentsJson: "[]" }),
      { ...preview(), extra: "leak" },
      missingTaskId,
    ];
    for (const bad of cases) {
      expect(() => parseSessionExternalToolApprovalPreview(bad, current)).toThrow(/could not be verified/);
    }
  });

  it("rejects an invalid preview response from the server and non-external requests", async () => {
    const current = request();
    fetchJsonMock.mockResolvedValueOnce(preview({ sessionId: "other" }));
    await expect(fetchSessionToolApprovalExternalPreview(current)).rejects.toThrow(/could not be verified/);
    fetchJsonMock.mockClear();
    await expect(fetchSessionToolApprovalExternalPreview(request({ externalTaskApproval: false })))
      .rejects.toThrow(/not an external task approval/);
    expect(fetchJsonMock).not.toHaveBeenCalled();
  });

  it.each([
    ["accept", "accepted"],
    ["decline", "declined"],
    ["cancel", "cancelled"],
  ] as const)("posts a bound %s decision with the expected revision", async (decision, status) => {
    const current = request();
    fetchJsonMock.mockResolvedValueOnce({ ...current, status, decision });
    await expect(resolveSessionToolApprovalExternalDecision(current, decision, revision))
      .resolves.toMatchObject({ requestId: "req-1", status, decision, externalTaskApproval: true });
    expect(fetchJsonMock).toHaveBeenCalledWith(
      "/api/sessions/session-a/tool-approvals/req-1/external-decision",
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ decision, expected_revision: revision }),
      },
    );
  });

  it("rejects unconfirmed decision responses and invalid local requests", async () => {
    const current = request();
    for (const bad of [
      { ...current, status: "pending", decision: null },
      { ...current, status: "accepted", decision: "decline" },
      { ...current, requestId: "other", status: "accepted", decision: "accept" },
      { ...current, status: "accepted", decision: "accept", externalTaskApproval: false },
    ]) {
      fetchJsonMock.mockResolvedValueOnce(bad);
      await expect(resolveSessionToolApprovalExternalDecision(current, "accept", revision))
        .rejects.toThrow(/could not be confirmed/);
    }
    fetchJsonMock.mockClear();
    await expect(resolveSessionToolApprovalExternalDecision(current, "accept", "a".repeat(63)))
      .rejects.toThrow(/revision is invalid/);
    await expect(resolveSessionToolApprovalExternalDecision(current, "acceptAlways" as never, revision))
      .rejects.toThrow(/decision is invalid/);
    await expect(resolveSessionToolApprovalExternalDecision(request({ externalTaskApproval: false }), "accept", revision))
      .rejects.toThrow(/not an external task approval/);
    expect(fetchJsonMock).not.toHaveBeenCalled();
  });
});
