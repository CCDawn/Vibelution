/**
 * Hand-test substitute suite for ChatCodingRoute split regressions.
 *
 * Maps the manual smoke checklist to deterministic automated checks:
 * pure view-models, SSR markup, stream ownership contracts, and optional
 * live runtime probes when the workbench is already up.
 */
import { readFileSync } from "node:fs";
import { resolve } from "node:path";

import { describe, expect, it, vi } from "vitest";

import { fetchSessionDetail, isFetchAbortError, listSessions } from "../../api/chat";
import { BACKEND_HEALTH_TIMEOUT_MS, resetControlTokenForTests } from "../../api/client";
import { consumeGuardedEventStream } from "./guardedEventStream";

import { planAppliedAssistantDeltaDrain } from "../chatStreamApplyController";
import { routeSessionStreamEvent } from "../chatSessionStreamProtocol";
import {
  buildChatActiveSkillViewModel,
  buildChatSessionStateViewModel,
  buildAgentSessionTabs,
} from "./chatSessionSurfaceModel";
import { buildChatTokenStatusViewModel } from "./chatTokenStatusModel";
import { buildChatCacheDetailViewModel } from "./chatCacheDetailModel";
import {
  isCliAgentRunActiveForClose,
  cliAgentRunTabId,
  cliAgentRunIdFromTabId,
} from "./cliAgentRunModel";
import { resolveSessionStreamShouldConnect } from "./chatSessionStreamConnect";

const routeSource = readFileSync(resolve(import.meta.dirname, "./ChatCodingRouteWorkbench.tsx"), "utf8");
const groupSurfaceSource = readFileSync(resolve(import.meta.dirname, "./ChatCodingGroupSurface.tsx"), "utf8");
const sessionStreamSource = readFileSync(resolve(import.meta.dirname, "useSessionDetailStream.ts"), "utf8");
const groupStreamSource = readFileSync(resolve(import.meta.dirname, "useGroupRoomStream.ts"), "utf8");
const groupRoomEventStreamSource = readFileSync(resolve(import.meta.dirname, "chatRoomEventStream.ts"), "utf8");
const guardedEventStreamSource = readFileSync(resolve(import.meta.dirname, "guardedEventStream.ts"), "utf8");
const cacheDialogSource = readFileSync(resolve(import.meta.dirname, "useChatCacheDetailDialog.ts"), "utf8");
const cliTerminalHookSource = readFileSync(resolve(import.meta.dirname, "useChatCliAgentTerminal.ts"), "utf8");

const t = ((key: string) => key) as never;
const numberFormatter = new Intl.NumberFormat("zh-CN");
const compactNumberFormatter = new Intl.NumberFormat("zh-CN", { notation: "compact", maximumFractionDigits: 1 });

describe("chat hand-test substitute: direct session surface", () => {
  it("shows ready direct session title/status without group bus copy", () => {
    const model = buildChatSessionStateViewModel({
      lang: "zh",
      t,
      statusLabel: (value) => `status:${value}`,
      groupPanelActive: false,
      projectBusActive: false,
      activeSessionId: "session-1",
      activeGroupRoomTitle: null,
      activeGroupRoomStatus: null,
      activeGroupRoomMode: null,
      activeGroupRoomPurpose: null,
      activeGroupRoundSummary: null,
      availableGroupParticipantCount: 0,
      projectBusActiveAgentCount: 0,
      detail: {
        id: "session-1",
        title: "会话A",
        agentDisplayName: "周望舒",
        currentPhase: "ready",
        status: "ready",
        defaultFileContext: "src/app.ts",
        taskSummary: "待命",
      } as never,
      directSessionActiveSummary: null,
      runtimeMatchesSelectedSession: true,
      runtimeSessionState: "idle",
      runtimeSessionStateLine: "会话空闲",
      runtimeTaskSummary: "",
      runtimeDefaultRoute: "workspace",
      runtimeMismatchLine: "",
      sessionDetailBlockingError: false,
      sessionDetailErrorMessage: "",
      sessionDetailLoadingForActiveSession: false,
      activeAgentStatusMessage: "",
      latestControlSignalLine: "",
      latestControlSignalTitle: "",
      hasLatestControlSignal: false,
    });
    expect(model.activeSurfaceTitle).toBe("周望舒");
    expect(model.sessionStateLine).toBe("会话空闲");
    expect(model.sessionStateValue).toBe("idle");
    expect(model.sessionCompactRows.some((row) => row.value === "src/app.ts")).toBe(true);
  });

  it("compacts provider/turn failure into status line for status rail", () => {
    const model = buildChatSessionStateViewModel({
      lang: "zh",
      t,
      statusLabel: (value) => value,
      groupPanelActive: false,
      projectBusActive: false,
      activeSessionId: "session-1",
      activeGroupRoomTitle: null,
      activeGroupRoomStatus: null,
      activeGroupRoomMode: null,
      activeGroupRoomPurpose: null,
      activeGroupRoundSummary: null,
      availableGroupParticipantCount: 0,
      projectBusActiveAgentCount: 0,
      detail: {
        id: "session-1",
        title: "会话A",
        agentDisplayName: "Agent",
        currentPhase: "failed",
        status: "failed",
        defaultFileContext: "workspace",
        lastTurnError: { httpStatus: 429, reasonCode: "rate_limited", message: "too many" },
      } as never,
      directSessionActiveSummary: null,
      runtimeMatchesSelectedSession: false,
      runtimeSessionState: "",
      runtimeSessionStateLine: "",
      runtimeTaskSummary: "",
      runtimeDefaultRoute: "workspace",
      runtimeMismatchLine: "",
      sessionDetailBlockingError: false,
      sessionDetailErrorMessage: "",
      sessionDetailLoadingForActiveSession: false,
      activeAgentStatusMessage: "",
      latestControlSignalLine: "",
      latestControlSignalTitle: "",
      hasLatestControlSignal: false,
    });
    // compact line prefers httpStatus then reasonCode
    expect(model.compactSessionStateLine).toContain("429");
    expect(model.compactSessionStateLine).toMatch(/failed|429/);
  });

  it("surfaces historical-session binding mismatch for switch action", () => {
    const model = buildChatSessionStateViewModel({
      lang: "zh",
      t,
      statusLabel: (value) => value,
      groupPanelActive: false,
      projectBusActive: false,
      activeSessionId: "session-old",
      activeGroupRoomTitle: null,
      activeGroupRoomStatus: null,
      activeGroupRoomMode: null,
      activeGroupRoomPurpose: null,
      activeGroupRoundSummary: null,
      availableGroupParticipantCount: 0,
      projectBusActiveAgentCount: 0,
      detail: {
        id: "session-old",
        title: "旧会话",
        agentDisplayName: "Agent",
        currentPhase: "ready",
        status: "ready",
        defaultFileContext: "workspace",
        agentDirectSessionMismatch: true,
        agentPrimaryDirectSessionId: "session-primary",
      } as never,
      directSessionActiveSummary: null,
      runtimeMatchesSelectedSession: true,
      runtimeSessionState: "idle",
      runtimeSessionStateLine: "ok",
      runtimeTaskSummary: "",
      runtimeDefaultRoute: "workspace",
      runtimeMismatchLine: "",
      sessionDetailBlockingError: false,
      sessionDetailErrorMessage: "",
      sessionDetailLoadingForActiveSession: false,
      activeAgentStatusMessage: "",
      latestControlSignalLine: "",
      latestControlSignalTitle: "",
      hasLatestControlSignal: false,
    });
    expect(model.agentDirectSessionMismatch).toBe(true);
    expect(model.agentPrimaryDirectSessionId).toBe("session-primary");
    expect(model.sessionCompactRows.some((row) => row.label === "sessionBinding")).toBe(true);
  });
});

describe("chat hand-test substitute: token/cache panel", () => {
  it("builds four core metrics with provider cache hit percent", () => {
    const cache = buildChatCacheDetailViewModel({
      detail: undefined,
      lastCacheComposition: {
        source: "provider_usage",
        inputTokens: 1000,
        cachedInputTokens: 400,
        uncachedInputTokens: 600,
        cacheHitRate: 0.4,
        calibratedInputTokens: 1000,
        calibratedCachedInputTokens: 400,
        cacheCreationInputTokens: 0,
      } as never,
      lastCacheDiagnostics: {
        upperBoundInputTokens: 1000,
        upperBoundCachedInputTokens: 500,
        upperBoundCacheHitRate: 0.5,
      } as never,
      lang: "zh",
      t,
      numberFormatter,
    });
    const token = buildChatTokenStatusViewModel({
      detail: {
        llmUsage: {
          source: "provider_usage",
          inputTokens: 1000,
          outputTokens: 200,
          totalTokens: 1200,
          cachedInputTokens: 400,
          cacheCreationInputTokens: 0,
          uncachedInputTokens: 600,
          cacheHitRate: 0.4,
        },
      } as never,
      lastCacheComposition: {
        source: "provider_usage",
        calibratedInputTokens: 1000,
        calibratedCachedInputTokens: 400,
        inputTokens: 1000,
        cachedInputTokens: 400,
        cacheHitRate: 0.4,
      } as never,
      lastContextComposition: { limitTokens: 200000, totalTokens: 5000 } as never,
      compression: {
        enabled: true,
        currentTokens: 8000,
        effectiveTokenLimit: 100000,
        contextWindowLimit: 200000,
        usageRatio: 0.08,
        currentLevel: "normal",
        source: "runtime_state",
        policySource: "global",
        strategy: { levels: [], preserveErrors: true, errorProtectionKeywords: [], summaryStorage: "", algorithm: "" },
        lastCompression: null,
        compressionCount: 0,
        updatedAt: "",
      } as never,
      cache: {
        cacheDetailAvailable: cache.cacheDetailAvailable,
        cacheCompositionPercent: cache.cacheCompositionPercent,
        providerCachedInputTokens: cache.providerCachedInputTokens,
        providerCacheInputTokens: cache.providerCacheInputTokens,
        cacheCompositionSummary: cache.cacheCompositionSummary,
        cacheDetailOpenLabel: cache.cacheDetailOpenLabel,
        cacheCompositionTitle: cache.cacheCompositionTitle,
      },
      tokenSpeedTracker: { tokensPerSecond: 12.4, tokenCount: 88 } as never,
      activeSessionId: "session-1",
      groupPanelActive: false,
      sessionStateValue: "answering",
      sessionStateLabel: "回答中",
      sessionStateLine: "生成中",
      lang: "zh",
      t,
      numberFormatter,
      compactNumberFormatter,
      locale: "zh-CN",
      formatTime: (value) => value,
    });
    expect(token.tokenStatusMetrics.map((item) => item.key)).toEqual(["cache", "modelInput", "compression", "speed"]);
    expect(token.tokenStatusMetrics[0]?.value).toBe("40%");
    expect(token.tokenStatusMetrics[1]?.value).not.toBe("--");
    expect(token.tokenStatusMetrics[2]?.value).toBe("8%");
    expect(token.tokenStatusMetrics[3]?.value).toMatch(/t\/s|12/);
    expect(cache.cacheDetailAvailable).toBe(true);
    expect(cache.cacheDetailOpenLabel).toContain("缓存");
  });

  it("keeps cache dialog Escape close contract after split", () => {
    expect(cacheDialogSource).toContain("event.key === \"Escape\"");
    expect(cacheDialogSource).toContain("closeCacheDetail");
    expect(routeSource).toContain("useChatCacheDetailDialog");
    expect(routeSource).toContain("buildChatCacheDetailViewModel");
  });
});

describe("chat hand-test substitute: CLI terminal lifecycle", () => {
  it("wires open tab id + close-stop confirmation path", () => {
    expect(cliAgentRunIdFromTabId(cliAgentRunTabId("run-7"))).toBe("run-7");
    expect(isCliAgentRunActiveForClose(
      { id: "run-7", status: "running", terminalSessionId: "term-7" } as never,
      { alive: true, status: "running", terminalSessionId: "term-7" } as never,
    )).toBe(true);
    // Close-stop confirmation routes through the VConfirmDialog request state, not a blocking browser dialog.
    expect(cliTerminalHookSource).not.toContain("window.confirm(");
    expect(cliTerminalHookSource).toContain("setCliAgentCloseConfirm");
    expect(cliTerminalHookSource).toContain("confirmCliAgentClose");
    expect(cliTerminalHookSource).toContain("stopCliAgentTerminalSession");
    expect(routeSource).toContain("useChatCliAgentTerminal");
    expect(routeSource).toContain("<ChatCliAgentTerminalStack");
    expect(routeSource).toContain("onConfirm={confirmCliAgentClose}");
    expect(routeSource).toContain("cliAgentCloseConfirm.message");
  });
});

describe("chat hand-test substitute: stream ownership + apply", () => {
  it("keeps sole session/group stream owners and route wiring", () => {
    expect(sessionStreamSource).toContain("acquireSessionStream(streamSessionId, createSessionEventStream)");
    expect(sessionStreamSource).not.toContain("new EventSource(`/api/sessions/");
    expect(sessionStreamSource).not.toContain("/events?initial=light");
    expect(groupStreamSource).toContain("consumeChatRoomEventStream");
    expect(groupStreamSource).not.toContain("new EventSource(`/api/chat-rooms/");
    expect(groupRoomEventStreamSource).toContain("consumeGuardedEventStream");
    expect(guardedEventStreamSource).toContain("fetchWithControl");
    expect(routeSource).toContain("useSessionDetailStream");
    expect(routeSource).toContain("useGroupRoomStream");
    // route itself must not open these two EventSources
    expect(routeSource).not.toContain("new EventSource(`/api/sessions/");
    expect(routeSource).not.toContain("new EventSource(`/api/chat-rooms/");
  });
  it("routes assistant_delta payloads with explicit protocol acceptance", () => {
    const routed = routeSessionStreamEvent({
      activeSessionId: "session-1",
      expectedType: "assistant_delta",
      rawData: JSON.stringify({
        type: "assistant_delta",
        sessionId: "session-1",
        turnId: "turn-1",
        ledgerSeq: 2,
        stage: "responding",
        content: "",
        thought: "",
        contentDelta: "hello",
        thoughtDelta: "",
        replaceContent: false,
        replaceThought: false,
        feedbackEvents: [],
        updatedAt: "2026-07-20T00:00:00Z",
        done: false,
      }),
    });
    expect(routed.accepted).toBe(true);
    if (!routed.accepted) {
      throw new Error("expected accepted assistant_delta");
    }
    expect(routed.trace.eventRoute).toBe("assistant_delta");
  });

  it("connects stream only when route decision says connect", () => {
    expect(routeSource).toContain("resolveSessionStreamShouldConnect");
    expect(resolveSessionStreamShouldConnect({
      activeSessionId: "session-1",
      routeTargetMatches: true,
      chatPollingVisible: true,
      routeSwitchGraceActive: false,
    })).toBe(true);
    expect(resolveSessionStreamShouldConnect({
      activeSessionId: "session-1",
      routeTargetMatches: false,
      chatPollingVisible: true,
      routeSwitchGraceActive: false,
    })).toBe(false);
  });
});

describe("chat hand-test substitute: group/project-bus wiring", () => {
  it("keeps center surface extraction and action handler wiring", () => {
    expect(routeSource).toContain("<ChatCodingGroupSurface");
    expect(groupSurfaceSource).toContain("<ChatGroupCenterSurface");
    expect(routeSource).toContain("onSendProjectBusMessage={handleSendProjectBusMessage}");
    expect(routeSource).toContain("onStartGroupRound={handleStartGroupRound}");
    expect(routeSource).toContain("onStopGroupRound={handleStopGroupRound}");
    expect(routeSource).toContain("onRevokeProjectBusMessage={handleRevokeProjectBusMessage}");
  });

  it("shows project-bus surface copy in session state when bus active", () => {
    const model = buildChatSessionStateViewModel({
      lang: "zh",
      t,
      statusLabel: (value) => value,
      groupPanelActive: true,
      projectBusActive: true,
      activeSessionId: "",
      activeGroupRoomTitle: null,
      activeGroupRoomStatus: "ready",
      activeGroupRoomMode: "round_robin",
      activeGroupRoomPurpose: "discussion",
      activeGroupRoundSummary: null,
      availableGroupParticipantCount: 0,
      projectBusActiveAgentCount: 4,
      detail: null,
      directSessionActiveSummary: null,
      runtimeMatchesSelectedSession: false,
      runtimeSessionState: "",
      runtimeSessionStateLine: "",
      runtimeTaskSummary: "",
      runtimeDefaultRoute: "",
      runtimeMismatchLine: "",
      sessionDetailBlockingError: false,
      sessionDetailErrorMessage: "",
      sessionDetailLoadingForActiveSession: false,
      activeAgentStatusMessage: "",
      latestControlSignalLine: "",
      latestControlSignalTitle: "",
      hasLatestControlSignal: false,
    });
    expect(model.activeSurfaceTitle).toBe("助手通知流");
    expect(model.activeSurfaceLine).toContain("4");
    expect(model.activeSurfaceLine).toContain("全局广播");
  });
});

describe("chat hand-test substitute: agent tabs + skill chip", () => {
  it("keeps flat Agent session tabs in create order for the top strip", () => {
    const tabs = buildAgentSessionTabs({
      sessions: [
        { id: "other", sessionKind: "direct", createdAt: "2026-07-20T03:00:00Z", updatedAt: "2026-07-20T05:00:00Z" } as never,
        { id: "child", sessionKind: "child", createdAt: "2026-07-20T02:00:00Z", updatedAt: "2026-07-20T06:00:00Z" } as never,
        { id: "primary", sessionKind: "direct", createdAt: "2026-07-20T01:00:00Z", updatedAt: "2026-07-20T04:00:00Z" } as never,
      ],
      selectedChatAgentDirectSessionId: "primary",
    });
    expect(tabs.map((item) => item.id)).toEqual(["primary", "child", "other"]);
  });

  it("builds stale skill labels from the active skill contract", () => {
    const skill = buildChatActiveSkillViewModel({
      contract: { status: "stale", command: "review", skillName: "Review", skillHash: "deadbeef00" },
      lang: "zh",
      numberFormatter,
      formatTime: (value) => value,
    });
    expect(skill.hasActiveSkill).toBe(true);
    expect(skill.activeSkillStatusLabel).toBe("已变更");
  });
});

const liveWorkbenchBase = process.env.VIBELUTION_WORKBENCH_BASE?.trim();

describe("chat hand-test substitute: optional live runtime probe", () => {
  it.skipIf(!liveWorkbenchBase)("probes health/sessions/chat/sse when explicitly enabled", async () => {
    // Supply Node's missing base URL only. The workbench client owns authorization
    // and the stream reader handles partial frames and connection cleanup.
    const base = new URL(liveWorkbenchBase!);
    if (!["http:", "https:"].includes(base.protocol) || base.username || base.password) {
      throw new Error("Expected an HTTP(S) workbench URL without credentials");
    }
    const networkFetch = globalThis.fetch;
    const deadline = AbortSignal.timeout(18_000);
    resetControlTokenForTests();
    vi.stubGlobal("fetch", (path: string, init?: RequestInit) => {
      const url = new URL(path, base);
      if (url.origin !== base.origin) throw new Error("Unexpected workbench origin");
      const signal = init?.signal ? AbortSignal.any([deadline, init.signal]) : deadline;
      return networkFetch(url, { ...init, signal, redirect: "error" });
    });
    try {
      const health = await fetch("/api/health", { signal: AbortSignal.timeout(BACKEND_HEALTH_TIMEOUT_MS) });
      expect(health.ok).toBe(true);
      expect((await health.json()).status).toBe("ok");

      const [session] = await listSessions();
      expect(session?.id).toBeTruthy();
      const detail = await fetchSessionDetail(session.id, {
        transcriptScope: "none",
        includeSecondary: false,
        signal: AbortSignal.timeout(8000),
      });
      expect(detail.id).toBe(session.id);

      const chat = await fetch("/chat", { signal: AbortSignal.timeout(5000) });
      expect(chat.ok).toBe(true);
      expect(await chat.text()).toContain('id="root"');

      const done = new AbortController();
      try {
        await consumeGuardedEventStream({
          url: `/api/sessions/${encodeURIComponent(session.id)}/events?initial=light`,
          signal: AbortSignal.any([done.signal, AbortSignal.timeout(5000)]),
          onFrame: ({ event, data }) => {
            if (event !== "session_initial") return;
            expect(JSON.parse(data).sessionId).toBe(session.id);
            done.abort();
          },
        });
      } catch (error) {
        if (!done.signal.aborted || !isFetchAbortError(error)) throw error;
      }
      expect(done.signal.aborted, "No session_initial frame received").toBe(true);
    } finally {
      vi.unstubAllGlobals();
      resetControlTokenForTests();
    }
  }, 20_000);
});
