import { describe, expect, it } from "vitest";

import type { SessionTurnItem } from "../../api/types/chat";
import type { ConversationMessage } from "../../api/types";
import { dictionaryChat } from "../../i18n/domains/dictionaryChat";
import {
  buildTodoContinuationDraft,
  deriveLatestTodoChecklist,
  deriveSessionTodoChecklist,
  resolveTodoContinuationAvailability,
  todoContinuationBlockReasonCopy,
  type TodoChecklistSnapshot,
  type TodoContinuationAvailabilityInput,
} from "./conversationTodoChecklistModel";

type ToolCallItemInput = Extract<SessionTurnItem, { type: "tool_call" }>;

function toolCallItem(input: unknown, overrides: Partial<ToolCallItemInput> = {}): ToolCallItemInput {
  return {
    id: `id-${Math.random().toString(36).slice(2)}`,
    itemId: `item-${Math.random().toString(36).slice(2)}`,
    type: "tool_call",
    version: 3,
    sessionId: "session-1",
    turnId: "turn-1",
    status: "completed",
    revision: 1,
    sequence: 1,
    callId: `call-${Math.random().toString(36).slice(2)}`,
    toolName: "todo_write",
    input: typeof input === "string" ? input : JSON.stringify(input),
    ...overrides,
  } as ToolCallItemInput;
}

function assistantItem(sequence: number): SessionTurnItem {
  return {
    id: `answer-${sequence}`,
    itemId: `answer-${sequence}`,
    type: "agent_message",
    version: 3,
    sessionId: "session-1",
    turnId: "turn-1",
    phase: "final_answer",
    status: "completed",
    revision: 1,
    sequence,
    text: "done",
  } as SessionTurnItem;
}

const SNAPSHOT_A: TodoChecklistSnapshot = {
  items: [
    { content: "a", activeForm: "doing a", status: "completed" },
    { content: "b", activeForm: "doing b", status: "in_progress" },
    { content: "c", activeForm: "doing c", status: "pending" },
  ],
  completedCount: 1,
  total: 3,
  hasUnfinished: true,
};

describe("deriveLatestTodoChecklist", () => {
  it("derives the checklist from the latest todo_write call", () => {
    const snapshot = deriveLatestTodoChecklist([
      toolCallItem({ todos: SNAPSHOT_A.items }, { sequence: 1 }),
    ]);

    expect(snapshot).toEqual({ items: SNAPSHOT_A.items, completedCount: 1, total: 3, hasUnfinished: true });
  });

  it("applies full-replacement semantics: the last call wins over earlier ones", () => {
    const snapshot = deriveLatestTodoChecklist([
      toolCallItem({ todos: SNAPSHOT_A.items }, { sequence: 1 }),
      toolCallItem(
        { todos: [{ content: "only", activeForm: "only", status: "completed" }] },
        { sequence: 2 },
      ),
    ]);

    expect(snapshot?.total).toBe(1);
    expect(snapshot?.items[0]?.content).toBe("only");
    expect(snapshot?.hasUnfinished).toBe(false);
  });

  it("falls back to the previous valid snapshot when a later one is unparsable", () => {
    const snapshot = deriveLatestTodoChecklist([
      toolCallItem({ todos: SNAPSHOT_A.items }, { sequence: 1 }),
      toolCallItem("{ still streaming", { sequence: 2 }),
    ]);

    expect(snapshot?.total).toBe(3);
  });

  it("clears a previous checklist when the last full snapshot is explicitly empty", () => {
    expect(deriveLatestTodoChecklist([
      toolCallItem({ todos: SNAPSHOT_A.items }, { sequence: 1 }),
      toolCallItem({ todos: [] }, { sequence: 2 }),
    ])).toBeUndefined();
  });

  it("does not resurrect cleared items when a later snapshot is still malformed", () => {
    expect(deriveLatestTodoChecklist([
      toolCallItem({ todos: SNAPSHOT_A.items }, { sequence: 1 }),
      toolCallItem({ todos: [] }, { sequence: 2 }),
      toolCallItem("{ still streaming", { sequence: 3 }),
    ])).toBeUndefined();
  });

  it("replaces a clear with the next valid checklist", () => {
    const snapshot = deriveLatestTodoChecklist([
      toolCallItem({ todos: [] }, { sequence: 1 }),
      toolCallItem({ todos: SNAPSHOT_A.items }, { sequence: 2 }),
    ]);
    expect(snapshot).toEqual(SNAPSHOT_A);
  });

  it.each([
    { status: "failed" as const },
    { output: JSON.stringify({ status: "error", code: "INVALID_TODOS" }) },
  ])("keeps the previous snapshot when a later call explicitly fails: %j", (failure) => {
    const snapshot = deriveLatestTodoChecklist([
      toolCallItem({ todos: SNAPSHOT_A.items }, { sequence: 1 }),
      toolCallItem({ todos: [] }, { sequence: 2, ...failure }),
    ]);
    expect(snapshot).toEqual(SNAPSHOT_A);
  });

  it.each(["pending", "running"] as const)("keeps a %s snapshot available while the tool streams", (status) => {
    expect(deriveLatestTodoChecklist([
      toolCallItem({ todos: SNAPSHOT_A.items }, { status }),
    ])).toEqual(SNAPSHOT_A);
  });

  it("returns undefined when the turn has no todo_write call", () => {
    expect(deriveLatestTodoChecklist([assistantItem(1)])).toBeUndefined();
    expect(deriveLatestTodoChecklist(undefined)).toBeUndefined();
  });

  it("ignores other tools and malformed todo entries", () => {
    const snapshot = deriveLatestTodoChecklist([
      toolCallItem({ todos: SNAPSHOT_A.items }, {
        toolName: "grep_search_tool",
        sequence: 1,
      }),
      toolCallItem({ todos: [{ content: "", status: "pending" }, "junk", { content: "ok", status: "weird" }] }, { sequence: 2 }),
    ]);

    expect(snapshot).toBeUndefined();
  });

  it("defaults a missing activeForm to content and accepts JSON string input", () => {
    const snapshot = deriveLatestTodoChecklist([
      toolCallItem({ todos: [{ content: "祈使句", status: "in_progress" }] }),
    ]);

    expect(snapshot?.items[0]).toEqual({
      content: "祈使句",
      activeForm: "祈使句",
      status: "in_progress",
    });
  });
});

function assistantMessage(
  id: string,
  turnItems: SessionTurnItem[],
  status: "completed" | "running",
): ConversationMessage {
  return {
    id,
    role: "assistant",
    timestamp: "2026-10-12T10:00:00Z",
    turnId: `${id}-turn`,
    status,
    turnItems,
  };
}

describe("deriveSessionTodoChecklist", () => {
  it("returns undefined when no assistant turn carried a checklist", () => {
    expect(deriveSessionTodoChecklist(undefined)).toBeUndefined();
    expect(deriveSessionTodoChecklist([])).toBeUndefined();
    expect(deriveSessionTodoChecklist([
      { id: "u1", role: "user", timestamp: "2026-10-12T10:00:00Z", content: "hi" },
    ])).toBeUndefined();
    expect(deriveSessionTodoChecklist([assistantMessage("a1", [assistantItem(1)], "completed")])).toBeUndefined();
  });

  it("projects the newest checklist turn and its settled state", () => {
    const projection = deriveSessionTodoChecklist([
      assistantMessage("a1", [
        toolCallItem({ todos: SNAPSHOT_A.items }, { sequence: 1 }),
        { ...assistantItem(2), terminal: true } as SessionTurnItem,
      ], "completed"),
      assistantMessage("a2", [assistantItem(1)], "running"),
    ]);

    expect(projection?.messageId).toBe("a1");
    expect(projection?.turnSettled).toBe(true);
    expect(projection?.snapshot.total).toBe(3);
  });

  it("stops at a later clear instead of recovering an older turn's checklist", () => {
    expect(deriveSessionTodoChecklist([
      assistantMessage("a1", [toolCallItem({ todos: SNAPSHOT_A.items })], "completed"),
      assistantMessage("a2", [toolCallItem({ todos: [] })], "completed"),
      assistantMessage("a3", [toolCallItem("{ still streaming")], "running"),
    ])).toBeUndefined();
  });

  it("ignores a failed later turn and retains the last valid session snapshot", () => {
    const projection = deriveSessionTodoChecklist([
      assistantMessage("a1", [toolCallItem({ todos: SNAPSHOT_A.items })], "completed"),
      assistantMessage("a2", [toolCallItem({ todos: [] }, { status: "failed" })], "completed"),
    ]);
    expect(projection?.messageId).toBe("a1");
    expect(projection?.snapshot).toEqual(SNAPSHOT_A);
  });

  it("marks the projection unsettled while the checklist turn is still running", () => {
    const projection = deriveSessionTodoChecklist([
      assistantMessage("a1", [assistantItem(1)], "completed"),
      assistantMessage("a2", [toolCallItem({ todos: SNAPSHOT_A.items }, { sequence: 1 })], "running"),
    ]);

    expect(projection?.messageId).toBe("a2");
    expect(projection?.turnSettled).toBe(false);
  });
});

describe("todo continuation draft", () => {
  it("uses the newest persisted checklist and keeps completed items out of repeated work", () => {
    const older = assistantMessage("older", [
      toolCallItem({
        todos: [{ content: "old unfinished item", activeForm: "doing old work", status: "pending" }],
      }, { sequence: 1 }),
      { ...assistantItem(2), terminal: true } as SessionTurnItem,
    ], "completed");
    const newer = assistantMessage("newer", [
      toolCallItem({
        todos: [
          { content: "  Keep finished work  ", activeForm: "finishing", status: "completed" },
          { content: "  Verify contract ", activeForm: "verifying", status: "in_progress" },
          { content: "   Add regression test", activeForm: "adding tests", status: "pending" },
        ],
      }, { sequence: 1 }),
      { ...assistantItem(2), terminal: true } as SessionTurnItem,
    ], "completed");

    const projection = deriveSessionTodoChecklist([older, newer]);
    const draft = buildTodoContinuationDraft(projection, "zh");

    expect(projection?.messageId).toBe("newer");
    expect(draft).toContain(dictionaryChat.zh.todoContinuePromptIntro);
    expect(draft).toContain(`1. [${dictionaryChat.zh.todoProgressRunning}] Verify contract`);
    expect(draft).toContain(`2. [${dictionaryChat.zh.todoProgressPending}] Add regression test`);
    expect(draft).toContain("1. Keep finished work");
    expect(draft).toContain(dictionaryChat.zh.todoContinuePromptCompleted);
    expect(draft).toContain(dictionaryChat.zh.todoContinuePromptClosing);
    expect(draft).not.toContain("old unfinished item");
    expect(draft.match(/Verify contract/g)).toHaveLength(1);
  });

  it("uses localized English copy and marks an absent completed group as none", () => {
    const projection = {
      messageId: "newer",
      turnSettled: true,
      snapshot: {
        items: [{ content: "Finish checks", activeForm: "checking", status: "pending" as const }],
        completedCount: 0,
        total: 1,
        hasUnfinished: true,
      },
    };

    const draft = buildTodoContinuationDraft(projection, "en");

    expect(draft).toContain(dictionaryChat.en.todoContinuePromptIntro);
    expect(draft).toContain(`1. [${dictionaryChat.en.todoProgressPending}] Finish checks`);
    expect(draft).toContain(dictionaryChat.en.todoContinuePromptNone);
    expect(draft).toContain(dictionaryChat.en.todoContinuePromptClosing);
    expect(draft).not.toContain(dictionaryChat.zh.todoContinuePromptIntro);
  });

  it.each([
    ["no projection", undefined],
    ["a running turn", {
      messageId: "running",
      turnSettled: false,
      snapshot: SNAPSHOT_A,
    }],
    ["an all-complete turn", {
      messageId: "complete",
      turnSettled: true,
      snapshot: {
        items: [{ content: "done", activeForm: "doing", status: "completed" as const }],
        completedCount: 1,
        total: 1,
        hasUnfinished: false,
      },
    }],
  ])("returns no draft for %s", (_label, projection) => {
    expect(buildTodoContinuationDraft(projection, "zh")).toBe("");
  });
});

describe("resolveTodoContinuationAvailability", () => {
  const ready: TodoContinuationAvailabilityInput = {
    hasDraft: false,
    composerAvailable: true,
    composerDisabled: false,
    readOnly: false,
    busy: false,
    pending: false,
    editing: false,
    queuedCount: 0,
    attachmentCount: 0,
    referenceCount: 0,
  };

  it("allows a clean, idle composer to receive the draft", () => {
    expect(resolveTodoContinuationAvailability(ready)).toEqual({ canPrefill: true });
  });

  it.each([
    ["an unavailable surface", { composerAvailable: false }, "unavailable"],
    ["a read-only session", { readOnly: true }, "read-only"],
    ["a running turn", { busy: true }, "busy"],
    ["a pending submit", { pending: true }, "busy"],
    ["inline message editing", { editing: true }, "editing"],
    ["a queued message", { queuedCount: 1 }, "queued"],
    ["a pending attachment", { attachmentCount: 1 }, "attachments"],
    ["a pending session reference", { referenceCount: 1 }, "attachments"],
    ["an occupied draft", { hasDraft: true }, "existing-draft"],
    ["a disabled composer", { composerDisabled: true }, "unavailable"],
  ] as const)("blocks %s without touching state", (_label, patch, reason) => {
    expect(resolveTodoContinuationAvailability({ ...ready, ...patch })).toEqual({
      canPrefill: false,
      reason,
    });
  });

  it("provides localized block-reason copy", () => {
    expect(todoContinuationBlockReasonCopy("existing-draft", "zh"))
      .toBe(dictionaryChat.zh.todoContinueBlockedExistingDraft);
    expect(todoContinuationBlockReasonCopy("busy", "en"))
      .toBe(dictionaryChat.en.todoContinueBlockedBusy);
  });
});
