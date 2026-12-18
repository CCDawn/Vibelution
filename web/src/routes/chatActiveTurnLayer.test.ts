import { describe, expect, it } from "vitest";

import type { ConversationMessage, SessionDetail, SessionStreamEvent, SessionTurnItem } from "../api/types";
import * as chatActiveTurnLayerModule from "./chatActiveTurnLayer";
import {
  activeTurnLayerToConversationMessage,
  type ActiveTurnLayerState,
  type ActiveTurnAuthority,
  activeTurnLayerTextLength,
  activeTurnTerminalRefreshKey,
  bindActiveTurnLayerToTurnId,
  createOptimisticActiveTurnLayer,
  projectActiveTurnLayerMessage,
  reconcileActiveTurnLayerItemsWithMessages,
  selectFirstUnpaintedRunningTool,
  isActiveTurnSettledByDetail,
  mergeAssistantDeltaIntoActiveTurnLayer,
  runningToolStartedAtEpochMs,
  runningToolPaintKeys,
  settleActiveTurnLayerFromDetail,
  settleActiveTurnLayerFromIndexFrame,
  toolStartToFirstPaintMs,
} from "./chatActiveTurnLayer";

function assistantDelta(
  patch: Partial<Extract<SessionStreamEvent, { type: "assistant_delta" }>>,
): Extract<SessionStreamEvent, { type: "assistant_delta" }> {
  return {
    type: "assistant_delta",
    sessionId: "session-1",
    turnId: "turn-1",
    ledgerSeq: 1,
    stage: "responding",
    content: "",
    thought: "",
    contentDelta: "",
    thoughtDelta: "",
    replaceContent: false,
    replaceThought: false,
    feedbackEvents: [],
    updatedAt: "2026-06-26T08:30:00Z",
    done: false,
    ...patch,
  };
}

function messageTurnStartedAt(message: ConversationMessage | undefined) {
  return message?.role === "assistant" ? message.turnStartedAt : undefined;
}

describe("chat active turn layer", () => {
  it.each(["success", "completed", "done", "succeeded", " COMPLETED "])("does not mark successful outcome %s as interrupted", (terminalReason) => {
    const layer = mergeAssistantDeltaIntoActiveTurnLayer(undefined, assistantDelta({
      ledgerSeq: 10,
      turnItems: [{ type: "agent_message", phase: "commentary", text: "partial" } as SessionTurnItem],
    }))!;
    const authority: ActiveTurnAuthority = {
      id: "session-1", currentPhase: "ready", activeTurnId: "",
      lastTurnTerminalTurnId: "turn-1", terminalReason, ledgerSeq: 11,
    };
    expect(projectActiveTurnLayerMessage(layer, [], authority)?.metadata?.interrupted).toBe(false);
  });

  it("ends activity after a matching terminal receipt while preserving partial output until hydration", () => {
    const layer = mergeAssistantDeltaIntoActiveTurnLayer(undefined, assistantDelta({
      ledgerSeq: 10,
      turnItems: [{
        id: "commentary:1", itemId: "commentary", version: 3,
        sessionId: "session-1", turnId: "turn-1", type: "agent_message",
        phase: "commentary", status: "completed", terminal: false,
        revision: 1, sequence: 1, text: "partial output",
        createdAt: "2026-10-23T01:20:00Z", updatedAt: "2026-10-23T01:20:00Z",
      }],
    }))!;
    const authority: ActiveTurnAuthority = {
      id: "session-1", currentPhase: "ready", activeTurnId: "",
      lastTurnTerminalTurnId: "turn-1", terminalReason: "stopped_by_user", ledgerSeq: 11,
    };
    const projected = projectActiveTurnLayerMessage(layer, [], authority)!;
    expect(projected.status).toBe("completed");
    expect(projected.metadata).toMatchObject({ interrupted: true, processStage: "stopped_by_user" });
    expect(projected.turnItems).toBe(layer.turnItems);
    expect(layer.status).toBe("running");
    expect(isActiveTurnSettledByDetail(layer, { ...authority, messages: [] } as SessionDetail)).toBe(false);
    const canonicalMessage = {
      ...projected, id: "canonical-final", metadata: {},
      turnItems: [{ ...layer.turnItems[0], phase: "final_answer", terminal: true }],
    } as ConversationMessage;
    expect(projectActiveTurnLayerMessage(layer, [canonicalMessage], authority)).toBeUndefined();
  });

  it.each([
    { id: "another-session" },
    { lastTurnTerminalTurnId: "previous-turn" },
    { activeTurnId: "next-turn" },
    { currentPhase: "running" },
    { currentPhase: "" },
    { terminalReason: "running" },
    { ledgerSeq: 9 },
    { ledgerSeq: 0 },
  ])("keeps activity when the terminal receipt does not prove this layer has ended: %j", (patch) => {
    const layer = mergeAssistantDeltaIntoActiveTurnLayer(undefined, assistantDelta({ ledgerSeq: 10 }))!;
    const authority: ActiveTurnAuthority = {
      id: "session-1", currentPhase: "ready", activeTurnId: "",
      lastTurnTerminalTurnId: "turn-1", terminalReason: "stopped_by_user", ledgerSeq: 11,
      ...patch,
    };
    expect(projectActiveTurnLayerMessage(layer, [], authority)?.status).toBe("running");
  });

  it("shows sending before admission and sent only after acceptance", () => {
    expect(createOptimisticActiveTurnLayer({ sessionId: "session-1", accepted: false })?.processStage).toBe("sending");
    expect(createOptimisticActiveTurnLayer({ sessionId: "session-1", accepted: true })?.processStage).toBe("user_submit");
  });
  it("selects each running tool once for first-paint telemetry", () => {
    const first = {
      id: "tool-a:1",
      itemId: "tool-a",
      version: 3,
      sessionId: "session-1",
      turnId: "turn-1",
      type: "tool_call",
      status: "running",
      revision: 1,
      sequence: 2,
      terminal: false,
      callId: "call-a",
      toolName: "glob_tool",
      createdAt: "2026-08-10T00:00:00Z",
      updatedAt: "2026-08-10T00:00:00Z",
    } satisfies SessionTurnItem;
    const second = {
      ...first,
      id: "tool-b:1",
      itemId: "tool-b",
      callId: "call-b",
      toolName: "grep_search_tool",
      sequence: 3,
    } satisfies SessionTurnItem;
    const layer = {
      id: "active",
      sessionId: "session-1",
      turnId: "turn-1",
      updatedAt: "2026-08-10T00:00:00Z",
      status: "running",
      turnItems: [first, second],
      ledgerSeq: 3,
    } satisfies ActiveTurnLayerState;

    expect(selectFirstUnpaintedRunningTool(layer, [])).toMatchObject({
      tool: { callId: "call-a" },
      toolIds: ["call-a", "call-b"],
      runningToolIds: ["call-a", "call-b"],
    });
    expect(selectFirstUnpaintedRunningTool(layer, ["call-a"])).toMatchObject({
      tool: { callId: "call-b" },
      toolIds: ["call-b"],
    });
    expect(selectFirstUnpaintedRunningTool(layer, ["call-a", "call-b"]).tool).toBeUndefined();
  });

  it("measures tool paint from the running revision instead of model call creation", () => {
    const runningTool = {
      id: "tool-a:2",
      itemId: "tool-a",
      version: 3,
      sessionId: "session-1",
      turnId: "turn-1",
      type: "tool_call",
      status: "running",
      revision: 2,
      sequence: 2,
      terminal: false,
      callId: "call-a",
      toolName: "glob_tool",
      createdAt: "2026-08-10T00:00:00.000Z",
      updatedAt: "2026-08-10T00:00:01.250Z",
      metadata: { executionStartedAtEpochMs: 1_786_294_801_125 },
    } satisfies SessionTurnItem;

    expect(runningToolStartedAtEpochMs(runningTool)).toBe(1_786_294_801_125);
    expect(runningToolStartedAtEpochMs({ ...runningTool, metadata: {} })).toBe(
      Date.parse("2026-08-10T00:00:01.250Z"),
    );
  });

  it("does not consume first-paint telemetry before a start timestamp arrives", () => {
    const placeholder = {
      id: "tool-a:0",
      itemId: "tool-a",
      version: 3,
      sessionId: "session-1",
      turnId: "turn-1",
      type: "tool_call",
      status: "running",
      revision: 0,
      sequence: 2,
      terminal: false,
      callId: "call-a",
      toolName: "glob_tool",
    } satisfies SessionTurnItem;
    const layer = {
      id: "active",
      sessionId: "session-1",
      turnId: "turn-1",
      updatedAt: "2026-08-10T00:00:00Z",
      status: "running",
      turnItems: [placeholder],
      ledgerSeq: 2,
    } satisfies ActiveTurnLayerState;

    expect(selectFirstUnpaintedRunningTool(layer, [])).toMatchObject({
      tool: undefined,
      toolIds: [],
      runningToolIds: ["call-a"],
    });
    expect(selectFirstUnpaintedRunningTool({
      ...layer,
      turnItems: [{
        ...placeholder,
        revision: 1,
        metadata: { executionStartedAtEpochMs: 1_786_294_801_125 },
      }],
    }, [])).toMatchObject({
      tool: { callId: "call-a" },
      toolIds: ["call-a"],
    });
  });

  it("measures from the placeholder row's first paint when exact start arrives later", () => {
    const tool = {
      id: "tool-late:1",
      itemId: "tool-late",
      version: 3,
      sessionId: "session-1",
      turnId: "turn-1",
      type: "tool_call",
      status: "running",
      revision: 1,
      sequence: 2,
      callId: "call-late",
      toolName: "grep_search_tool",
      metadata: { executionStartedAtEpochMs: 1_000 },
    } satisfies SessionTurnItem;

    expect(toolStartToFirstPaintMs(tool, 1_055, 6_000)).toBe(55);
    expect(toolStartToFirstPaintMs(tool, 999, 6_000)).toBe(1);
  });

  it("keeps a bounded name-occurrence fallback when a placeholder call id changes", () => {
    const base = {
      id: "tool-a:1",
      itemId: "tool-a",
      version: 3,
      sessionId: "session-1",
      turnId: "turn-1",
      type: "tool_call",
      status: "completed",
      revision: 1,
      sequence: 1,
      callId: "call-a",
      toolName: "grep_search_tool",
    } satisfies SessionTurnItem;
    const layer = {
      id: "active",
      sessionId: "session-1",
      turnId: "turn-1",
      updatedAt: "2026-08-10T00:00:00Z",
      status: "running",
      turnItems: [base, {
        ...base,
        id: "tool-placeholder:1",
        itemId: "tool-placeholder",
        callId: "placeholder-id",
        status: "running",
        sequence: 2,
      }],
      ledgerSeq: 2,
    } satisfies ActiveTurnLayerState;

    expect(runningToolPaintKeys(layer)).toEqual([{
      toolId: "placeholder-id",
      fallbackKey: "tool:grep_search_tool:1",
      ordinalKey: "tool-ordinal:1",
    }]);

    const regressedFirstTool = {
      ...base,
      id: "tool-a-exact:2",
      itemId: "tool-a-exact",
      callId: "call-a-exact",
      status: "running" as const,
      revision: 2,
      metadata: { executionStartedAtEpochMs: 1_786_294_801_125 },
    };
    const secondTool = {
      ...base,
      id: "tool-b:1",
      itemId: "tool-b",
      callId: "call-b",
      toolName: "grep_search_tool",
      status: "running" as const,
      sequence: 2,
      metadata: { executionStartedAtEpochMs: 1_786_294_806_000 },
    };
    const regressedLayer = {
      ...layer,
      turnItems: [regressedFirstTool, secondTool],
    } satisfies ActiveTurnLayerState;

    expect(selectFirstUnpaintedRunningTool(
      regressedLayer,
      ["placeholder-call-id", "tool:grep_search_tool:0"],
    )).toMatchObject({
      toolId: "call-b",
      toolIds: ["call-b"],
    });

    expect(selectFirstUnpaintedRunningTool(
      {
        ...regressedLayer,
        turnItems: [{ ...regressedFirstTool, toolName: "temporary_tool" }, secondTool],
      },
      ["tool-ordinal:0"],
    )).toMatchObject({
      toolId: "call-b",
      toolIds: ["call-b"],
    });
  });

  it("requests one authoritative index refresh only for terminal active layers", () => {
    const answerItem = {
      id: "answer:1",
      itemId: "answer",
      version: 3,
      sessionId: "session-1",
      turnId: "turn-1",
      type: "agent_message",
      phase: "final_answer",
      status: "completed",
      revision: 1,
      sequence: 1,
      terminal: true,
      text: "DONE",
      createdAt: "2026-08-10T00:00:00Z",
      updatedAt: "2026-08-10T00:00:00Z",
    } satisfies SessionTurnItem;
    const layer = mergeAssistantDeltaIntoActiveTurnLayer(
      undefined,
      assistantDelta({ done: true, ledgerSeq: 9, turnItems: [answerItem] }),
    );
    expect(activeTurnTerminalRefreshKey(layer)).toBe("turn-1:completed:9");
    expect(activeTurnTerminalRefreshKey({ ...layer!, status: "running" })).toBe("");
    expect(activeTurnTerminalRefreshKey(undefined)).toBe("");
  });

  it.each(["reasoning", "agent_message"] as const)("only retires same-revision %s once detail covers its text", (type) => {
    const item = {
      id: "text:1", itemId: "text", version: 3 as const, sessionId: "session-1", turnId: "turn-1",
      type, status: "running" as const, revision: 1, sequence: 1, text: "abcd",
      ...(type === "agent_message" ? { phase: "final_answer" as const } : {}),
    } satisfies SessionTurnItem;
    const layer = mergeAssistantDeltaIntoActiveTurnLayer(undefined, assistantDelta({ turnItems: [item] }))!;
    const message = {
      id: "live", role: "assistant" as const, status: "running" as const, turnId: "turn-1",
      timestamp: "2026-01-01T00:00:00Z", turnItems: [{ ...item, text: "abc" }],
    };
    expect(reconcileActiveTurnLayerItemsWithMessages(layer, [message])?.turnItems).toEqual([item]);
    expect(reconcileActiveTurnLayerItemsWithMessages(layer, [{ ...message, turnItems: [item] }])?.turnItems).toEqual([]);
    expect(reconcileActiveTurnLayerItemsWithMessages(layer, [{ ...message, turnItems: [{ ...item, text: "abcdef" }] }])?.turnItems).toEqual([]);
    expect(reconcileActiveTurnLayerItemsWithMessages(layer, [{ ...message, turnItems: [{ ...item, revision: 2, text: "rewrite" }] }])?.turnItems).toEqual([]);
  });

  it("clears the layer when done arrives with no visible turnItems", () => {
    expect(mergeAssistantDeltaIntoActiveTurnLayer(
      undefined,
      assistantDelta({ done: true, ledgerSeq: 9, turnItems: [] }),
    )).toBeUndefined();
  });

  it("keeps an in-flight shell when a done frame merges into an already-reconciled empty layer", () => {
    const answerItem = {
      id: "answer:1",
      itemId: "answer",
      version: 3,
      sessionId: "session-1",
      turnId: "turn-1",
      type: "agent_message",
      phase: "final_answer",
      status: "completed",
      revision: 1,
      sequence: 1,
      terminal: true,
      text: "正文答案",
      createdAt: "2026-09-25T08:00:00Z",
      updatedAt: "2026-09-25T08:00:00Z",
    } satisfies SessionTurnItem;
    const canonicalMessage = {
      id: "assistant-final",
      role: "assistant",
      status: "completed",
      turnId: "turn-1",
      timestamp: "2026-09-25T08:00:01Z",
      turnItems: [answerItem],
    } as ConversationMessage;
    const streamed = mergeAssistantDeltaIntoActiveTurnLayer(
      undefined,
      assistantDelta({ ledgerSeq: 5, stage: "responding", turnItems: [answerItem] }),
    );
    // The canonical transcript already commits the answer item, so the
    // reconcile pass empties the overlay while the turn is not settled yet.
    const reconciled = reconcileActiveTurnLayerItemsWithMessages(streamed, [canonicalMessage]);
    expect(reconciled).toMatchObject({ turnItems: [], processStage: "responding" });
    // Defect ③⑦a: the terminal frame (items already committed) must keep the
    // shell alive instead of deleting the layer ahead of the throttled
    // authoritative detail apply.
    const shell = mergeAssistantDeltaIntoActiveTurnLayer(
      reconciled,
      assistantDelta({ done: true, ledgerSeq: 9, stage: "", turnItems: [] }),
    );
    expect(shell).toMatchObject({
      status: "running",
      processStage: "responding",
      turnItems: [],
      ledgerSeq: 9,
      turnId: "turn-1",
    });
    // The shell keeps projecting as the in-flight row while no canonical
    // commit is in the message window...
    expect(projectActiveTurnLayerMessage(shell, [])).not.toBeUndefined();
    // ...and the settle handoff hides it in the same pass that renders the
    // committed canonical answer.
    expect(projectActiveTurnLayerMessage(shell, [canonicalMessage])).toBeUndefined();
    // The whole-layer settle path retires the shell once the authoritative
    // detail is applied.
    expect(settleActiveTurnLayerFromDetail(shell, {
      id: "session-1",
      messages: [canonicalMessage],
    } as SessionDetail)).toBeUndefined();
  });

  it("requests an authoritative index refresh when persisted detail settles a still-running layer", () => {
    const layer = mergeAssistantDeltaIntoActiveTurnLayer(
      undefined,
      assistantDelta({ done: false, ledgerSeq: 8 }),
    );
    const detail = {
      id: "session-1",
      ledgerSeq: 10,
      messages: [{
        id: "assistant-final",
        role: "assistant",
        status: "completed",
        turnId: "turn-1",
        timestamp: "2026-08-10T00:00:01Z",
        turnItems: [{
          id: "answer:1",
          itemId: "answer",
          version: 3,
          sessionId: "session-1",
          turnId: "turn-1",
          type: "agent_message",
          phase: "final_answer",
          status: "completed",
          revision: 1,
          sequence: 10,
          terminal: true,
          text: "DONE",
          createdAt: "2026-08-10T00:00:01Z",
          updatedAt: "2026-08-10T00:00:01Z",
        }],
      }],
    } as SessionDetail;

    expect(activeTurnTerminalRefreshKey(layer, detail)).toBe("turn-1:detail:10");
    expect(activeTurnTerminalRefreshKey({ ...layer!, status: "completed" }, detail)).toBe("turn-1:detail:10");
  });

  it("keeps the active turn start stable across streaming delta frames", () => {
    const start = "2026-08-10T00:00:00.000Z";
    const optimistic = createOptimisticActiveTurnLayer({
      sessionId: "session-1",
      turnId: "optimistic-submit",
      clientSubmissionId: "submission-1",
      updatedAt: start,
    });
    expect(optimistic?.startedAt).toBe(start);
    const bound = bindActiveTurnLayerToTurnId(optimistic, "turn-1");
    expect(bound?.startedAt).toBe(start);
    expect(messageTurnStartedAt(activeTurnLayerToConversationMessage(bound))).toBe(start);

    const first = mergeAssistantDeltaIntoActiveTurnLayer(
      bound,
      assistantDelta({ turnId: "turn-1", ledgerSeq: 1, updatedAt: "2026-08-10T00:00:02.000Z", stage: "model_thinking" }),
    );
    const second = mergeAssistantDeltaIntoActiveTurnLayer(
      first,
      assistantDelta({ turnId: "turn-1", ledgerSeq: 2, updatedAt: "2026-08-10T00:00:09.000Z", stage: "responding" }),
    );
    expect(first?.startedAt).toBe(start);
    expect(second?.startedAt).toBe(start);
    expect(second?.updatedAt).toBe("2026-08-10T00:00:09.000Z");
    expect(messageTurnStartedAt(activeTurnLayerToConversationMessage(second))).toBe(start);
  });

  it("preserves the optimistic submission start when the first delta binds a canonical turn", () => {
    const start = "2026-08-10T00:00:00.000Z";
    const optimistic = createOptimisticActiveTurnLayer({
      sessionId: "session-1",
      turnId: "optimistic-submit",
      updatedAt: start,
    });
    const merged = mergeAssistantDeltaIntoActiveTurnLayer(
      optimistic,
      assistantDelta({ turnId: "turn-accepted", ledgerSeq: 1, updatedAt: "2026-08-10T00:00:03.000Z" }),
    );
    expect(merged?.startedAt).toBe(start);
    expect(messageTurnStartedAt(activeTurnLayerToConversationMessage(merged))).toBe(start);
  });

  it("starts a layer from its first frame timestamp when no previous layer exists", () => {
    const frameAt = "2026-08-10T00:00:04.000Z";
    const layer = mergeAssistantDeltaIntoActiveTurnLayer(
      undefined,
      assistantDelta({ updatedAt: frameAt }),
    );
    expect(layer?.startedAt).toBe(frameAt);
    expect(messageTurnStartedAt(activeTurnLayerToConversationMessage(layer))).toBe(frameAt);
  });

  it("keeps clientSubmissionId when an optimistic layer binds to a canonical turn", () => {
    const optimistic = createOptimisticActiveTurnLayer({
      sessionId: "session-1",
      turnId: "optimistic-submit",
      clientSubmissionId: "submission-1",
      updatedAt: "2026-08-10T00:00:00Z",
    });
    const bound = mergeAssistantDeltaIntoActiveTurnLayer(
      optimistic,
      assistantDelta({ turnId: "turn-accepted" }),
    );

    expect(bound?.clientSubmissionId).toBe("submission-1");
    expect(activeTurnLayerToConversationMessage(bound)?.metadata?.clientSubmissionId).toBe("submission-1");
  });

  it("creates optimistic layers with empty turnItems and processStage metadata", () => {
    const optimistic = createOptimisticActiveTurnLayer({
      sessionId: "session-1",
      turnId: "optimistic-submit",
      clientSubmissionId: "submission-1",
      updatedAt: "2026-08-10T00:00:00Z",
    });
    expect(optimistic).toMatchObject({
      status: "pending",
      processStage: "user_submit",
      turnItems: [],
    });
    const message = activeTurnLayerToConversationMessage(optimistic);
    expect(message).toMatchObject({
      role: "assistant",
      status: "pending",
      turnItems: [],
      metadata: {
        processStage: "user_submit",
        activeStatusSource: "optimistic_submit",
      },
    });
  });

  it("keeps in-flight empty turnItems without injecting a status-only package", () => {
    const optimistic = createOptimisticActiveTurnLayer({
      sessionId: "session-1",
      turnId: "optimistic-submit",
      updatedAt: "2026-08-10T00:00:00Z",
    });
    const running = mergeAssistantDeltaIntoActiveTurnLayer(
      optimistic,
      assistantDelta({
        turnId: "turn-1",
        stage: "model_thinking",
        turnItems: [],
        done: false,
      }),
    );
    expect(running).toMatchObject({
      status: "running",
      processStage: "model_thinking",
      turnItems: [],
    });
    expect(activeTurnLayerToConversationMessage(running)?.metadata?.processStage).toBe("model_thinking");
  });

  it("keeps AgentMessage projection behind the shared conversation adapter", () => {
    expect("activeTurnLayerToAgentMessage" in chatActiveTurnLayerModule).toBe(false);
  });it("does not settle the active layer for a process-only same-turn assistant packet", () => {
    const active = mergeAssistantDeltaIntoActiveTurnLayer(undefined, assistantDelta({ contentDelta: "临时回答" }));
    const detail = {
      id: "session-1",
      messages: [
        {
          id: "assistant-process",
          role: "assistant",
          content: "",
          timestamp: "2026-06-26T08:31:00Z",
          feedbackEvents: [
            {
              sequence: 1,
              kind: "status",
              status: "running",
              name: "model_request",
              summary: "正在请求模型",
            },
          ],
          metadata: { turnId: "turn-1" },
        } satisfies ConversationMessage,
      ],
    } as SessionDetail;

    expect(isActiveTurnSettledByDetail(active, detail)).toBe(false);
  });  it("does not settle the active layer for same-turn native process-only transcript", () => {
    const active = mergeAssistantDeltaIntoActiveTurnLayer(
      undefined,
      assistantDelta({
        contentDelta: "",
        codexTranscript: {
          version: 1,
          source: "native",
          messageId: "session-1-message-live-turn-1",
          cells: [
            {
              id: "native-live-answer",
              kind: "assistant_markdown",
              messageId: "session-1-message-live-turn-1",
              status: "completed",
              tone: "neutral",
              text: "流式阶段的 native 回答。",
            },
          ],
        },
      }),
    );
    const detail = {
      id: "session-1",
      messages: [
        {
          id: "assistant-final-tool",
          role: "assistant",
          content: "",
          timestamp: "2026-06-26T08:31:00Z",
          codexTranscript: {
            version: 1,
            source: "native",
            messageId: "assistant-final-tool",
            cells: [
              {
                id: "native-tool",
                kind: "tool_call",
                messageId: "assistant-final-tool",
                status: "completed",
                tone: "neutral",
                title: "npm build",
                summary: "构建完成",
              },
            ],
          },
          metadata: { turnId: "turn-1" },
        } satisfies ConversationMessage,
      ],
    } as SessionDetail;

    expect(isActiveTurnSettledByDetail(active, detail)).toBe(false);
  });

  it("settles an older live layer when a newer different turn has committed", () => {
    const active = mergeAssistantDeltaIntoActiveTurnLayer(
      undefined,
      assistantDelta({
        turnId: "turn-old",
        updatedAt: "2026-08-28T13:18:00Z",
        stage: "model_thinking",
      }),
    );
    const detail = {
      id: "session-1",
      messages: [{
        id: "assistant-new-final",
        role: "assistant",
        status: "completed",
        turnId: "turn-new",
        timestamp: "2026-08-28T14:34:00Z",
        turnItems: [{
          id: "new-answer:1",
          itemId: "new-answer",
          version: 3,
          sessionId: "session-1",
          turnId: "turn-new",
          type: "agent_message",
          phase: "final_answer",
          status: "completed",
          revision: 1,
          sequence: 20,
          terminal: true,
          text: "新的最终回复",
          createdAt: "2026-08-28T14:34:00Z",
          updatedAt: "2026-08-28T14:34:00Z",
        }],
      }],
    } as SessionDetail;

    expect(isActiveTurnSettledByDetail(active, detail)).toBe(true);
  });

  it("does not let an older historical terminal turn settle the current live layer", () => {
    const active = mergeAssistantDeltaIntoActiveTurnLayer(
      undefined,
      assistantDelta({
        turnId: "turn-current",
        updatedAt: "2026-08-28T14:35:00Z",
      }),
    );
    const detail = {
      id: "session-1",
      messages: [{
        id: "assistant-old-final",
        role: "assistant",
        status: "completed",
        turnId: "turn-old",
        timestamp: "2026-08-28T14:34:00Z",
        turnItems: [{
          id: "old-answer:1",
          itemId: "old-answer",
          version: 3,
          sessionId: "session-1",
          turnId: "turn-old",
          type: "agent_message",
          phase: "final_answer",
          status: "completed",
          revision: 1,
          sequence: 19,
          terminal: true,
          text: "历史回复",
          createdAt: "2026-08-28T14:34:00Z",
          updatedAt: "2026-08-28T14:34:00Z",
        }],
      }],
    } as SessionDetail;

    expect(isActiveTurnSettledByDetail(active, detail)).toBe(false);
  });

  it("does not settle the active layer for a same-turn completed packet with only terminal tool items", () => {
    const active = mergeAssistantDeltaIntoActiveTurnLayer(
      undefined,
      assistantDelta({
        turnId: "turn-tools",
        updatedAt: "2026-09-14T15:21:00Z",
        stage: "tool_running",
      }),
    );
    const detail = {
      id: "session-1",
      messages: [{
        id: "assistant-mid-turn",
        role: "assistant",
        status: "completed",
        turnId: "turn-tools",
        timestamp: "2026-09-14T15:22:00Z",
        turnItems: [{
          id: "tool-call:1",
          itemId: "tool-call",
          version: 3,
          sessionId: "session-1",
          turnId: "turn-tools",
          type: "tool_call",
          callId: "call-1",
          toolName: "cli_tool",
          status: "completed",
          revision: 1,
          sequence: 1,
          terminal: true,
          createdAt: "2026-09-14T15:22:00Z",
          updatedAt: "2026-09-14T15:22:00Z",
        }],
      }],
    } as SessionDetail;

    expect(isActiveTurnSettledByDetail(active, detail)).toBe(false);
  });
});
describe("settleActiveTurnLayerFromIndexFrame", () => {
  function runningLayer(overrides: Partial<ActiveTurnLayerState> = {}): ActiveTurnLayerState {
    return {
      id: "session-1-active",
      sessionId: "session-1",
      turnId: "turn-1",
      updatedAt: "2026-09-14T15:20:00Z",
      status: "running",
      turnItems: [],
      ledgerSeq: 2,
      ...overrides,
    };
  }

  it("settles the local layer when the index frame names its own terminal turn", () => {
    const layer = runningLayer();
    const settled = settleActiveTurnLayerFromIndexFrame(layer, {
      status: "ready",
      currentPhase: "ready",
      lastTurnStatus: "completed",
      lastTurnTerminalTurnId: "turn-1",
      updatedAt: "2026-09-14T15:21:00Z",
    });
    expect(settled?.status).toBe("completed");
  });

  it("marks a provider failure as failed instead of completed", () => {
    const settled = settleActiveTurnLayerFromIndexFrame(runningLayer(), {
      status: "failed",
      currentPhase: "failed",
      lastTurnStatus: "failed",
      terminalReason: "failed_provider",
      updatedAt: "2026-09-14T15:21:00Z",
    });
    expect(settled?.status).toBe("failed");
  });

  it("settles a receipt that cannot name its turn once its clock passes the layer", () => {
    // Provider failures persist no terminal turn id, so the receipt clock is
    // the only ordering evidence the background window ever receives.
    const settled = settleActiveTurnLayerFromIndexFrame(runningLayer(), {
      status: "failed",
      currentPhase: "failed",
      lastTurnStatus: "failed",
      lastTurnTerminalTurnId: "",
      terminalReason: "failed_provider",
      updatedAt: "2026-09-14T15:21:00Z",
    });
    expect(settled?.status).toBe("failed");
  });

  it("keeps a newer local turn when an older receipt arrives late", () => {
    const layer = runningLayer({ updatedAt: "2026-09-14T15:30:00Z" });
    const kept = settleActiveTurnLayerFromIndexFrame(layer, {
      status: "ready",
      currentPhase: "ready",
      lastTurnStatus: "completed",
      lastTurnTerminalTurnId: "",
      updatedAt: "2026-09-14T15:21:00Z",
    });
    expect(kept).toBe(layer);
  });

  it("keeps a newer local turn when a different turn settled", () => {
    const layer = runningLayer({ turnId: "turn-2" });
    const kept = settleActiveTurnLayerFromIndexFrame(layer, {
      status: "ready",
      currentPhase: "ready",
      lastTurnStatus: "completed",
      lastTurnTerminalTurnId: "turn-1",
      updatedAt: "2026-09-14T15:21:00Z",
    });
    expect(kept).toBe(layer);
  });

  it("keeps the layer while the row is still executing", () => {
    const layer = runningLayer();
    const kept = settleActiveTurnLayerFromIndexFrame(layer, {
      status: "running",
      currentPhase: "running",
      updatedAt: "2026-09-14T15:21:00Z",
    });
    expect(kept).toBe(layer);
  });

  it("ignores layers that already settled", () => {
    const layer = runningLayer({ status: "completed" });
    const kept = settleActiveTurnLayerFromIndexFrame(layer, {
      status: "ready",
      lastTurnStatus: "completed",
      lastTurnTerminalTurnId: "turn-1",
    });
    expect(kept).toBe(layer);
  });

  it("returns undefined for a missing layer or patch", () => {
    expect(settleActiveTurnLayerFromIndexFrame(undefined, { status: "ready" })).toBeUndefined();
    expect(settleActiveTurnLayerFromIndexFrame(runningLayer(), undefined)).toBeDefined();
  });
});

import * as canonicalActiveTurn from "./chatActiveTurnLayer";
