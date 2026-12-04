export type ConversationNotice = {
  eventId: string;
  reportRef: string;
  outcome: "milestone" | "completed" | "needs_user" | "failed";
  title: string;
};

export type ConversationNoticeState = "shown" | "failed" | "unknown";

type ConversationNoticeHost = {
  nextConversationNotice(): Promise<ConversationNotice | null>;
  settleConversationNotice(eventId: string, state: ConversationNoticeState): Promise<unknown>;
};

type PumpOptions = {
  host: ConversationNoticeHost;
  notify(notice: ConversationNotice, onClick: () => void, signal: AbortSignal): Promise<ConversationNoticeState>;
  openAssistant(): void | Promise<unknown>;
  available?(): boolean;
  onError?(reason: "transport" | "notification" | "open"): void;
  intervalMs?: number;
  signal?: AbortSignal;
};

function wait(ms: number, signal: AbortSignal): Promise<void> {
  if (signal.aborted) return Promise.resolve();
  return new Promise(resolve => {
    const finish = () => {
      clearTimeout(timer);
      signal.removeEventListener("abort", finish);
      resolve();
    };
    const timer = setTimeout(finish, ms);
    timer.unref?.();
    signal.addEventListener("abort", finish, { once: true });
  });
}

/** Resident Electron-main consumer. The Host reserves each notice before its
 * RPC returns. A lost claim, submission, or settlement is never a resend. */
export function startConversationNoticePump(options: PumpOptions): { stop(): Promise<void> } {
  const stopping = new AbortController();
  const signal = options.signal ? AbortSignal.any([stopping.signal, options.signal]) : stopping.signal;
  const intervalMs = options.intervalMs ?? 15_000;
  const error = (reason: "transport" | "notification" | "open") => {
    if (!signal.aborted) options.onError?.(reason);
  };

  async function submit(notice: ConversationNotice): Promise<ConversationNoticeState> {
    if (signal.aborted) return "unknown";
    let clicked = false;
    const open = () => {
      if (clicked || signal.aborted) return;
      clicked = true;
      void Promise.resolve().then(() => {
        if (!signal.aborted) return options.openAssistant();
      }).catch(() => error("open"));
    };
    try {
      return await options.notify(notice, open, signal);
    } catch {
      error("notification");
      return "unknown";
    }
  }

  async function run() {
    let delay = 0;
    while (!signal.aborted) {
      await wait(delay, signal);
      if (signal.aborted) return;
      delay = intervalMs;
      try {
        if (options.available?.() === false) continue;
        const notice = await options.host.nextConversationNotice();
        if (notice === null) continue;
        const state = await submit(notice);
        await options.host.settleConversationNotice(notice.eventId, state);
        delay = 0;
      } catch {
        // The private claim fence survives both lost RPC responses and restart.
        error("transport");
      }
    }
  }

  const done = run();
  return {
    async stop() {
      stopping.abort();
      await done;
    },
  };
}
