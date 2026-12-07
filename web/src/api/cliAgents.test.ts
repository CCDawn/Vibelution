import { afterEach, describe, expect, it, vi } from "vitest";

import { launchCliAgentTerminalSession, listCliAgentAdapters } from "./cliAgents";
import { resetControlTokenForTests, seedControlTokenForTests } from "./client";
import apiSource from "./cliAgents.ts?raw";
import panelSource from "../routes/chat/CliAgentRunTerminalPanel.tsx?raw";
import hookSource from "../routes/chat/useChatCliAgentTerminal.ts?raw";

describe("cliAgents catalog API", () => {
  it("owns CLI terminal session transports", () => {
    expect(apiSource).toContain("export function ensureCliAgentTerminalSession");
    expect(apiSource).toContain("export function sendCliAgentTerminalInput");
    expect(apiSource).toContain("export function resizeCliAgentTerminal");
    expect(apiSource).toContain("export function stopCliAgentTerminalSession");
    expect(apiSource).toContain('"/api/cli-agents/terminal-sessions/ensure"');
    expect(apiSource).toContain("/terminal-sessions/${encodeURIComponent(sessionId)}/stop");
  });

  it("keeps CLI terminal route modules free of cli-agents paths", () => {
    expect(panelSource).toContain("ensureCliAgentTerminalSession<");
    expect(panelSource).toContain("sendCliAgentTerminalInput<");
    expect(panelSource).toContain("resizeCliAgentTerminal<");
    expect(panelSource).not.toContain('"/api/cli-agents/terminal-sessions/ensure"');
    expect(panelSource).toContain("EventSource(`/api/cli-agents/terminal-sessions/");
    expect(hookSource).toContain("stopCliAgentTerminalSession<");
    expect(hookSource).not.toMatch(/[`'"]\/api\/cli-agents\//);
  });
});

afterEach(() => {
  vi.unstubAllGlobals();
  resetControlTokenForTests();
});

it("lists adapters and launches in the requested source session", async () => {
  seedControlTokenForTests();
  const adapters = { adapters: [{ id: "codex_code", label: "Codex", available: true }] };
  const launched = { cliRunId: "run-1", terminalSessionId: "terminal-1" };
  const fetch = vi.fn<typeof globalThis.fetch>()
    .mockResolvedValueOnce(Response.json(adapters))
    .mockResolvedValueOnce(Response.json(launched));
  vi.stubGlobal("fetch", fetch);

  await expect(listCliAgentAdapters()).resolves.toEqual(adapters);
  const body = { agentType: "codex_code", sourceSessionId: "session-1", cwd: "", mode: "readonly" } as const;
  await expect(launchCliAgentTerminalSession(body)).resolves.toEqual(launched);
  expect(fetch).toHaveBeenNthCalledWith(1, "/api/cli-agents/adapters", expect.objectContaining({ method: "GET" }));
  expect(fetch).toHaveBeenNthCalledWith(2, "/api/cli-agents/terminal-sessions/launch", expect.objectContaining({
    method: "POST",
    body: JSON.stringify(body),
  }));
});
