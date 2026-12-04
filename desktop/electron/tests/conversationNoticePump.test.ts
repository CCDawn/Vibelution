import { afterEach, describe, expect, it, vi } from "vitest";
import {
  startConversationNoticePump,
  type ConversationNotice,
  type ConversationNoticeState,
} from "../src/assistant/conversationNoticePump.js";

afterEach(() => vi.useRealTimers());

const first: ConversationNotice = {
  eventId: "conversation-" + "a".repeat(64),
  reportRef: "session-a/turn-a",
  outcome: "milestone",
  title: "托管会话有关键进展",
};
const second: ConversationNotice = { ...first, eventId: "conversation-" + "b".repeat(64) };

function held<T>() {
  let release!: (value: T) => void;
  const pending = new Promise<T>(resolve => { release = resolve; });
  return { pending, release };
}

function fixture() {
  const host = {
    nextConversationNotice: vi.fn<() => Promise<ConversationNotice | null>>()
      .mockResolvedValueOnce(first).mockResolvedValue(null),
    settleConversationNotice: vi.fn<(id: string, state: ConversationNoticeState) => Promise<void>>()
      .mockResolvedValue(undefined),
  };
  return { host, openAssistant: vi.fn(), onError: vi.fn() };
}

describe("resident subscription notice pump", () => {
  it("settles sequentially in Main, and a later click opens even without an existing PA window", async () => {
    vi.useFakeTimers();
    const dependencies = fixture();
    const a = held<ConversationNoticeState>();
    let click!: () => void;
    const notify = vi.fn((notice: ConversationNotice, onClick: () => void) => {
      if (notice.eventId !== first.eventId) return Promise.resolve("failed" as const);
      click = onClick;
      return a.pending;
    });
    dependencies.host.nextConversationNotice.mockReset()
      .mockResolvedValueOnce(first).mockResolvedValueOnce(second).mockResolvedValue(null);
    const pump = startConversationNoticePump({ ...dependencies, notify, intervalMs: 40 });
    await vi.advanceTimersByTimeAsync(100);
    expect(dependencies.host.nextConversationNotice).toHaveBeenCalledOnce();
    expect(dependencies.host.settleConversationNotice).not.toHaveBeenCalled();

    a.release("shown");
    await vi.advanceTimersByTimeAsync(10);
    expect(notify).toHaveBeenCalledTimes(2);
    expect(dependencies.host.settleConversationNotice.mock.calls).toEqual([
      [first.eventId, "shown"], [second.eventId, "failed"],
    ]);
    expect(dependencies.openAssistant).not.toHaveBeenCalled();
    click();
    click();
    await vi.advanceTimersByTimeAsync(1);
    expect(dependencies.openAssistant).toHaveBeenCalledOnce();

    await pump.stop();
    click();
    await vi.advanceTimersByTimeAsync(1);
    expect(dependencies.openAssistant).toHaveBeenCalledOnce();
  });

  it("keeps pumping after lost settlement without submitting the claimed event again", async () => {
    vi.useFakeTimers();
    const dependencies = fixture();
    dependencies.host.settleConversationNotice.mockRejectedValueOnce(new Error("lost receipt"));
    const notify = vi.fn().mockResolvedValue("shown");
    const pump = startConversationNoticePump({ ...dependencies, notify, intervalMs: 30 });
    await vi.advanceTimersByTimeAsync(100);
    expect(notify).toHaveBeenCalledOnce();
    expect(dependencies.host.nextConversationNotice.mock.calls.length).toBeGreaterThan(1);
    expect(dependencies.onError).toHaveBeenCalledExactlyOnceWith("transport");
    await pump.stop();
  });

  it("seals interrupted notification submission as unknown and avoids an unsafe repeat", async () => {
    vi.useFakeTimers();
    const dependencies = fixture();
    const notify = vi.fn().mockRejectedValue(new Error("notification outcome unavailable"));
    const pump = startConversationNoticePump({ ...dependencies, notify, intervalMs: 30 });
    await vi.advanceTimersByTimeAsync(100);
    expect(notify).toHaveBeenCalledOnce();
    expect(dependencies.host.settleConversationNotice).toHaveBeenCalledExactlyOnceWith(first.eventId, "unknown");
    expect(dependencies.onError).toHaveBeenCalledExactlyOnceWith("notification");
    await pump.stop();
  });

  it("settles a claim returned after shutdown without calling the notifier", async () => {
    vi.useFakeTimers();
    const dependencies = fixture();
    const claim = held<ConversationNotice | null>();
    dependencies.host.nextConversationNotice.mockReset().mockReturnValueOnce(claim.pending);
    const notify = vi.fn();
    const exiting = new AbortController();
    const pump = startConversationNoticePump({ ...dependencies, notify, signal: exiting.signal });
    await vi.advanceTimersByTimeAsync(1);
    exiting.abort();
    claim.release(first);
    await pump.stop();
    expect(notify).not.toHaveBeenCalled();
    expect(dependencies.host.settleConversationNotice).toHaveBeenCalledExactlyOnceWith(first.eventId, "unknown");
    expect(dependencies.onError).not.toHaveBeenCalled();
  });

  it("skips an unavailable host and starts polling after it recovers", async () => {
    vi.useFakeTimers();
    const dependencies = fixture();
    let ready = false;
    const notify = vi.fn().mockResolvedValue("shown");
    const pump = startConversationNoticePump({ ...dependencies, notify, available: () => ready, intervalMs: 25 });
    await vi.advanceTimersByTimeAsync(50);
    expect(dependencies.host.nextConversationNotice).not.toHaveBeenCalled();
    ready = true;
    await vi.advanceTimersByTimeAsync(30);
    expect(notify).toHaveBeenCalledOnce();
    await pump.stop();
  });
});
