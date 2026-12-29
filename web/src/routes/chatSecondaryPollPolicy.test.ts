import { describe, expect, it } from "vitest";

import {
  CHAT_RUNTIME_STATUS_POLL_MS,
  CHAT_SECONDARY_PET_POLL_MS,
  CHAT_SECONDARY_PROJECT_BUS_POLL_MS,
  CHAT_SECONDARY_RUNTIME_POLL_MS,
  CHAT_SECONDARY_TEAMS_POLL_MS,
  resolveChatSecondaryPollPolicy,
} from "./chatSecondaryPollPolicy";

const base = {
  chatPollingVisible: true,
  chatStartupWarmupActive: false,
  secondaryChatDataEnabled: true,
  directSessionPanelActive: true,
  teamsPickerNeeded: false,
  projectBusActive: false,
};

describe("resolveChatSecondaryPollPolicy", () => {
  it("uses long intervals for runtime/pet when secondary data is enabled", () => {
    const policy = resolveChatSecondaryPollPolicy(base);
    expect(policy.runtimeRefetchInterval).toBe(CHAT_SECONDARY_RUNTIME_POLL_MS);
    expect(policy.petRefetchInterval).toBe(CHAT_SECONDARY_PET_POLL_MS);
    // Directory needs teams even without group picker; use the slower cadence.
    expect(policy.teamsRefetchInterval).toBe(CHAT_SECONDARY_TEAMS_POLL_MS * 2);
    expect(policy.projectBusRefetchInterval).toBe(false);
    expect(policy.runtimePolling).toEqual({ foregroundMs: CHAT_SECONDARY_RUNTIME_POLL_MS });
    expect(policy.runtimeStatusPolling).toEqual({ foregroundMs: CHAT_RUNTIME_STATUS_POLL_MS });
    expect(policy.petPolling).toEqual({ foregroundMs: CHAT_SECONDARY_PET_POLL_MS });
    expect(policy.teamsPolling).toEqual({ foregroundMs: CHAT_SECONDARY_TEAMS_POLL_MS * 2 });
    expect(policy.projectBusPolling).toEqual({ foregroundMs: false });
  });

  it("polls teams faster when the group picker surface needs fresher membership", () => {
    const policy = resolveChatSecondaryPollPolicy({ ...base, teamsPickerNeeded: true });
    expect(policy.teamsRefetchInterval).toBe(CHAT_SECONDARY_TEAMS_POLL_MS);
    expect(policy.teamsPolling.foregroundMs).toBe(CHAT_SECONDARY_TEAMS_POLL_MS);
  });

  it("polls project bus slower than the old 3s tick when active", () => {
    const policy = resolveChatSecondaryPollPolicy({ ...base, projectBusActive: true });
    expect(policy.projectBusRefetchInterval).toBe(CHAT_SECONDARY_PROJECT_BUS_POLL_MS);
    expect(policy.projectBusPolling.foregroundMs).toBe(CHAT_SECONDARY_PROJECT_BUS_POLL_MS);
  });

  it("disables secondary polls when secondary data is not enabled", () => {
    const policy = resolveChatSecondaryPollPolicy({ ...base, secondaryChatDataEnabled: false });
    expect(policy.runtimeRefetchInterval).toBe(false);
    expect(policy.petRefetchInterval).toBe(false);
    expect(policy.teamsRefetchInterval).toBe(false);
    expect(policy.runtimePolling.foregroundMs).toBe(false);
    expect(policy.runtimeStatusPolling.foregroundMs).toBe(false);
    expect(policy.petPolling.foregroundMs).toBe(false);
    expect(policy.teamsPolling.foregroundMs).toBe(false);
  });

  it("keeps running-session polling alive while the active session detail settles", () => {
    const policy = resolveChatSecondaryPollPolicy({
      ...base,
      secondaryChatDataEnabled: false,
      runtimeStatusPollingEnabled: true,
    });
    expect(policy.runtimeStatusRefetchInterval).toBe(CHAT_RUNTIME_STATUS_POLL_MS);
    expect(policy.runtimeStatusPolling.foregroundMs).toBe(CHAT_RUNTIME_STATUS_POLL_MS);
  });
});

it("refreshes global indicators before the active detail settles", () => {
  const policy = resolveChatSecondaryPollPolicy({
    ...base, secondaryChatDataEnabled: false, globalStatusPollingEnabled: true,
  });
  expect(policy.runtimeRefetchInterval).toBe(false);
  expect(policy.petRefetchInterval).toBe(CHAT_SECONDARY_PET_POLL_MS);
  expect(policy.teamsRefetchInterval).toBe(CHAT_SECONDARY_TEAMS_POLL_MS * 2);
});
