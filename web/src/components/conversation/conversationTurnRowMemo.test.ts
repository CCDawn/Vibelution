import { describe, expect, it } from "vitest";

import type { ConversationMessage } from "../../api/types";
import {
  agentMessageTimelineRowIdentityIsEqual,
  conversationPerformanceNowMs,
  conversationTurnRowPropsAreEqual,
  transcriptCellSequenceMatches,
  type ConversationTurnRowProps,
} from "./conversationTurnRowMemo";

describe("conversationTurnRowMemo", () => {
  it("matches identical transcript cell sequences by reference", () => {
    const cell = { id: "a" } as any;
    expect(transcriptCellSequenceMatches([cell], [cell])).toBe(true);
    expect(transcriptCellSequenceMatches([cell], [{ id: "a" } as any])).toBe(false);
  });

  it("compares timeline row identities", () => {
    const base = {
      messageId: "m1",
      rowKey: "r1",
      messageKey: "k1",
      processKey: "p1",
      answerKey: "a1",
    };
    expect(agentMessageTimelineRowIdentityIsEqual(base, { ...base })).toBe(true);
    expect(agentMessageTimelineRowIdentityIsEqual(base, { ...base, answerKey: "a2" })).toBe(false);
  });

  it("returns a finite performance clock", () => {
    expect(Number.isFinite(conversationPerformanceNowMs())).toBe(true);
  });

  it("does not invalidate historical turn rows for legacy latest-user id changes", () => {
    const message = {
      id: "history-user",
      role: "user",
      content: "earlier",
      timestamp: "2026-01-01T00:00:00.000Z",
    } as unknown as ConversationMessage;
    const previous = {
      message,
      rowIdentity: {
        messageId: "history-user",
        rowKey: "row-1",
        messageKey: "message-1",
        processKey: "process-1",
        answerKey: "answer-1",
      },
    } as unknown as ConversationTurnRowProps;
    const next = {
      ...previous,
      latestUserMessageId: "new-user",
    } as ConversationTurnRowProps;

    expect(conversationTurnRowPropsAreEqual(previous, next)).toBe(true);
    expect(conversationTurnRowPropsAreEqual(
      previous,
      {
        ...previous,
        composerPlaceholder: "changed",
      } as ConversationTurnRowProps,
    )).toBe(false);
  });
});
