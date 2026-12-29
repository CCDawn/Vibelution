/**
 * Secondary Chat chrome polls (runtime / pet / teams / project bus).
 * Not owned by session/group SSE — keep intervals long and intent-gated (R1).
 */
import {
  resolvePollingInterval,
  type AdaptivePollingTarget,
  type PollingInterval,
} from "../app/pollingPolicy";

export const CHAT_SECONDARY_RUNTIME_POLL_MS = 20_000;
/** Running-session chrome cannot wait for the 20s secondary beat. */
export const CHAT_RUNTIME_STATUS_POLL_MS = 5_000;
export const CHAT_SECONDARY_PET_POLL_MS = 30_000;
export const CHAT_SECONDARY_TEAMS_POLL_MS = 15_000;
export const CHAT_SECONDARY_PROJECT_BUS_POLL_MS = 8_000;

export type ChatSecondaryPollPolicyInput = {
  chatPollingVisible: boolean;
  chatStartupWarmupActive: boolean;
  secondaryChatDataEnabled: boolean;
  /** Running-session status; independent of the active session detail settling. */
  runtimeStatusPollingEnabled?: boolean;
  globalStatusPollingEnabled?: boolean;
  /** True while the user is in the direct-session surface (not group/bus primary). */
  directSessionPanelActive: boolean;
  /** Group create composer or standard group room needs team picker freshness. */
  teamsPickerNeeded: boolean;
  projectBusActive: boolean;
};

export type ChatSecondaryPollPolicy = {
  runtimeRefetchInterval: PollingInterval;
  runtimeStatusRefetchInterval: PollingInterval;
  petRefetchInterval: PollingInterval;
  teamsRefetchInterval: PollingInterval;
  projectBusRefetchInterval: PollingInterval;
  /** Foreground inputs for adaptive polling; secondary lanes have no background cadence. */
  runtimePolling: AdaptivePollingTarget;
  runtimeStatusPolling: AdaptivePollingTarget;
  petPolling: AdaptivePollingTarget;
  teamsPolling: AdaptivePollingTarget;
  projectBusPolling: AdaptivePollingTarget;
  secondaryRefetchIntervalInBackground: boolean;
};

export function resolveChatSecondaryPollPolicy(input: ChatSecondaryPollPolicyInput): ChatSecondaryPollPolicy {
  const secondaryEnabled = input.secondaryChatDataEnabled;
  const globalStatusEnabled = input.globalStatusPollingEnabled ?? secondaryEnabled;
  const runtimeStatusEnabled = input.runtimeStatusPollingEnabled ?? secondaryEnabled;
  const background = input.chatStartupWarmupActive;
  const runtimePolling: AdaptivePollingTarget = {
    foregroundMs: secondaryEnabled ? CHAT_SECONDARY_RUNTIME_POLL_MS : false,
  };
  const runtimeStatusPolling: AdaptivePollingTarget = {
    foregroundMs: runtimeStatusEnabled ? CHAT_RUNTIME_STATUS_POLL_MS : false,
  };
  const petPolling: AdaptivePollingTarget = {
    foregroundMs: globalStatusEnabled ? CHAT_SECONDARY_PET_POLL_MS : false,
  };
  // Left-rail agent directory needs teams for membership partitioning; group picker
  // needs fresher data. Always poll (slower) when secondary chat data is on.
  const teamsPolling: AdaptivePollingTarget = {
    foregroundMs: globalStatusEnabled
      ? (input.teamsPickerNeeded ? CHAT_SECONDARY_TEAMS_POLL_MS : CHAT_SECONDARY_TEAMS_POLL_MS * 2)
      : false,
  };
  const projectBusPolling: AdaptivePollingTarget = {
    foregroundMs: input.projectBusActive ? CHAT_SECONDARY_PROJECT_BUS_POLL_MS : false,
  };

  return {
    runtimeRefetchInterval: resolvePollingInterval(input.chatPollingVisible, runtimePolling.foregroundMs),
    runtimeStatusRefetchInterval: resolvePollingInterval(input.chatPollingVisible, runtimeStatusPolling.foregroundMs),
    petRefetchInterval: resolvePollingInterval(input.chatPollingVisible, petPolling.foregroundMs),
    teamsRefetchInterval: resolvePollingInterval(input.chatPollingVisible, teamsPolling.foregroundMs),
    projectBusRefetchInterval: resolvePollingInterval(input.chatPollingVisible, projectBusPolling.foregroundMs),
    runtimePolling,
    runtimeStatusPolling,
    petPolling,
    teamsPolling,
    projectBusPolling,
    secondaryRefetchIntervalInBackground: background,
  };
}
