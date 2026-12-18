import { describe, expect, it } from "vitest";

import { createAdaptivePollingResolver } from "../app/pollingPolicy";
import {
  ACTIVE_BACKGROUND_SYNC_POLL_MS,
  ACTIVE_INDEX_POLL_MS,
  ACTIVE_SESSION_DETAIL_POLL_MS,
  CONVERSATIONS_CATALOG_POLL_MS,
  resolveChatLiveQueryPolicy,
} from "./chatLiveQueryPolicy";

const baseInput = {
  chatPollingVisible: true,
  chatStartupWarmupActive: false,
  directSessionBackgroundSyncActive: false,
  groupBackgroundSyncActive: false,
  directSessionPanelActive: true,
  standardGroupRoomActive: false,
  sessionStreamAvailable: true,
  sessionStreamShouldConnect: true,
  sessionStreamConnected: true,
  groupStreamShouldConnect: false,
  groupStreamConnected: false,
  activeSessionId: "session-live",
  activeRootSessionId: "session-live",
};

describe("resolveChatLiveQueryPolicy", () => {
  it("lets the open direct session stream own live direct-session queries", () => {
    const policy = resolveChatLiveQueryPolicy(baseInput);

    expect(policy.directSessionStreamOwnsLiveQueries).toBe(true);
    expect(policy.groupStreamOwnsLiveQueries).toBe(false);
    expect(policy.sessionsRefetchInterval).toBe(false);
    expect(policy.conversationsRefetchInterval).toBe(false);
    expect(policy.sessionDetailRefetchInterval).toBe(false);
    expect(policy.childSessionsRefetchInterval).toBe(false);
    expect(policy.sessionsPolling).toEqual({ foregroundMs: false, backgroundMs: false });
    expect(policy.sessionDetailPolling).toEqual({ foregroundMs: false, backgroundMs: false });
    expect(policy.childSessionsPolling).toEqual({ foregroundMs: false, backgroundMs: false });
  });

  it("keeps polling while stream should connect but is not open yet", () => {
    const policy = resolveChatLiveQueryPolicy({
      ...baseInput,
      sessionStreamConnected: false,
    });

    expect(policy.directSessionStreamOwnsLiveQueries).toBe(false);
    expect(policy.sessionsRefetchInterval).toBe(ACTIVE_INDEX_POLL_MS);
    expect(policy.sessionDetailRefetchInterval).toBe(ACTIVE_SESSION_DETAIL_POLL_MS);
    expect(policy.sessionsPolling).toEqual({ foregroundMs: ACTIVE_INDEX_POLL_MS, backgroundMs: false });
    expect(policy.sessionDetailPolling).toEqual({
      foregroundMs: ACTIVE_SESSION_DETAIL_POLL_MS,
      backgroundMs: false,
    });
  });

  it("falls back to foreground polling when direct stream cannot own the query", () => {
    const policy = resolveChatLiveQueryPolicy({
      ...baseInput,
      sessionStreamAvailable: false,
      sessionStreamShouldConnect: false,
      sessionStreamConnected: false,
    });

    expect(policy.directSessionStreamOwnsLiveQueries).toBe(false);
    expect(policy.sessionsRefetchInterval).toBe(ACTIVE_INDEX_POLL_MS);
    expect(policy.conversationsRefetchInterval).toBe(CONVERSATIONS_CATALOG_POLL_MS);
    expect(policy.sessionDetailRefetchInterval).toBe(ACTIVE_SESSION_DETAIL_POLL_MS);
    expect(policy.childSessionsRefetchInterval).toBe(ACTIVE_INDEX_POLL_MS);
    expect(policy.sessionsPolling).toEqual({ foregroundMs: ACTIVE_INDEX_POLL_MS, backgroundMs: false });
    expect(policy.conversationsPolling).toEqual({
      foregroundMs: CONVERSATIONS_CATALOG_POLL_MS,
      backgroundMs: false,
    });
    expect(policy.sessionDetailPolling).toEqual({
      foregroundMs: ACTIVE_SESSION_DETAIL_POLL_MS,
      backgroundMs: false,
    });
    expect(policy.childSessionsPolling).toEqual({
      foregroundMs: ACTIVE_INDEX_POLL_MS,
      backgroundMs: false,
    });
  });

  it("uses background sync intervals when the page is hidden and no stream owns the query", () => {
    const policy = resolveChatLiveQueryPolicy({
      ...baseInput,
      chatPollingVisible: false,
      sessionStreamAvailable: false,
      sessionStreamShouldConnect: false,
      sessionStreamConnected: false,
      directSessionBackgroundSyncActive: true,
    });

    expect(policy.sessionsRefetchInterval).toBe(ACTIVE_BACKGROUND_SYNC_POLL_MS);
    expect(policy.conversationsRefetchInterval).toBe(ACTIVE_BACKGROUND_SYNC_POLL_MS);
    expect(policy.sessionDetailRefetchInterval).toBe(ACTIVE_BACKGROUND_SYNC_POLL_MS);
    expect(policy.childSessionsRefetchInterval).toBe(ACTIVE_BACKGROUND_SYNC_POLL_MS);
    expect(policy.sessionsPolling.backgroundMs).toBe(ACTIVE_BACKGROUND_SYNC_POLL_MS);
    expect(policy.conversationsPolling.backgroundMs).toBe(ACTIVE_BACKGROUND_SYNC_POLL_MS);
    expect(policy.sessionDetailPolling.backgroundMs).toBe(ACTIVE_BACKGROUND_SYNC_POLL_MS);
    expect(policy.childSessionsPolling.backgroundMs).toBe(ACTIVE_BACKGROUND_SYNC_POLL_MS);
    expect(policy.directRefetchIntervalInBackground).toBe(true);

    const query = {
      state: { data: [], dataUpdatedAt: 1, dataUpdateCount: 1, isInvalidated: false, status: "success" },
    } as never;
    const hidden = createAdaptivePollingResolver({
      ...policy.sessionsPolling,
      pageVisible: false,
    });
    expect(hidden(query)).toBe(ACTIVE_BACKGROUND_SYNC_POLL_MS);
    const visible = createAdaptivePollingResolver({
      ...policy.sessionsPolling,
      pageVisible: true,
    });
    expect(visible(query)).toBe(ACTIVE_INDEX_POLL_MS);
  });

  it("lets open group streams suppress the shared conversation index without suppressing direct sessions", () => {
    const policy = resolveChatLiveQueryPolicy({
      ...baseInput,
      directSessionPanelActive: false,
      standardGroupRoomActive: true,
      sessionStreamShouldConnect: false,
      sessionStreamConnected: false,
      groupStreamShouldConnect: true,
      groupStreamConnected: true,
    });

    expect(policy.directSessionStreamOwnsLiveQueries).toBe(false);
    expect(policy.groupStreamOwnsLiveQueries).toBe(true);
    expect(policy.sessionsRefetchInterval).toBe(ACTIVE_INDEX_POLL_MS);
    expect(policy.conversationsRefetchInterval).toBe(false);
    expect(policy.sessionDetailRefetchInterval).toBe(ACTIVE_SESSION_DETAIL_POLL_MS);
    expect(policy.conversationsPolling.foregroundMs).toBe(false);
  });

  it("does not treat a group stream intent as ownership until the socket is open", () => {
    const policy = resolveChatLiveQueryPolicy({
      ...baseInput,
      directSessionPanelActive: false,
      standardGroupRoomActive: true,
      sessionStreamShouldConnect: false,
      sessionStreamConnected: false,
      groupStreamShouldConnect: true,
      groupStreamConnected: false,
    });

    expect(policy.groupStreamOwnsLiveQueries).toBe(false);
    expect(policy.conversationsRefetchInterval).toBe(CONVERSATIONS_CATALOG_POLL_MS);
  });
});
