import type { ChatNextStateSignalSummary, RuntimeSummary, SessionDetail, SessionSummary } from "../../api/types";
import type { TranslationKey } from "../../i18n/dictionary";
import {
  activityExecution,
  activityOutputActive,
  activityPhase,
  isActivityResting,
  resolveSessionActivity,
  sessionActivityStatusLabel,
} from "../sessionActivityState";
import {
  buildVisiblePanelRows,
  type CompactPanelRow,
} from "../chatCompactPanel";
import { formatRelativeTime } from "../chatShellFormat";

export function chatControlSignalLabel(
  signal: ChatNextStateSignalSummary,
  lang: "zh" | "en",
): string {
  const summary = String(signal.summary || "").trim();
  const kind = String(signal.kind || "").trim().toLowerCase();
  const lowerSummary = summary.toLowerCase();
  if (lowerSummary.includes("tool failed") || kind.includes("tool")) {
    return lang === "zh" ? "工具失败" : "Tool failed";
  }
  if (lowerSummary.includes("provider") || kind.includes("provider")) {
    return lang === "zh" ? "模型通道" : "Provider";
  }
  if (lowerSummary.includes("interrupt") || kind.includes("interrupt")) {
    return lang === "zh" ? "已中断" : "Interrupted";
  }
  return summary || String(signal.kind || "").trim();
}

export type ActiveSkillContract = {
  status?: string;
  scope?: string;
  command?: string;
  args?: string;
  skillName?: string;
  skillPath?: string;
  skillHash?: string;
  description?: string;
  keyRules?: string[];
  activatedAt?: string;
  staleReason?: string;
};

export type ActiveSkillStatus = "active" | "stale" | "missing";

export type ChatActiveSkillViewModel = {
  activeSkillContract: ActiveSkillContract | null;
  activeSkillCommand: string;
  activeSkillName: string;
  activeSkillStatus: ActiveSkillStatus;
  activeSkillStatusLabel: string;
  activeSkillHash: string;
  activeSkillShortHash: string;
  activeSkillRuleCount: number;
  activeSkillSummary: string;
  activeSkillTitle: string;
  hasActiveSkill: boolean;
};

export function buildChatActiveSkillViewModel(options: {
  contract: ActiveSkillContract | null | undefined;
  lang: "zh" | "en";
  numberFormatter: Intl.NumberFormat;
  formatTime: (value: string) => string;
}): ChatActiveSkillViewModel {
  const { contract, lang, numberFormatter, formatTime } = options;
  const activeSkillContract = contract ?? null;
  const activeSkillCommand = String(activeSkillContract?.command ?? "").trim();
  const activeSkillName = String(activeSkillContract?.skillName ?? activeSkillCommand).trim();
  const activeSkillStatusValue = String(activeSkillContract?.status ?? "active").trim().toLowerCase();
  const activeSkillStatus: ActiveSkillStatus = ["active", "stale", "missing"].includes(activeSkillStatusValue)
    ? (activeSkillStatusValue as ActiveSkillStatus)
    : "active";
  const activeSkillStatusLabel = activeSkillStatus === "stale"
    ? (lang === "zh" ? "已变更" : "stale")
    : activeSkillStatus === "missing"
      ? (lang === "zh" ? "缺失" : "missing")
      : (lang === "zh" ? "生效中" : "active");
  const activeSkillHash = String(activeSkillContract?.skillHash ?? "").trim();
  const activeSkillShortHash = activeSkillHash ? activeSkillHash.slice(0, 8) : "";
  const activeSkillRuleCount = Array.isArray(activeSkillContract?.keyRules)
    ? activeSkillContract.keyRules.length
    : 0;
  const activeSkillSummary = activeSkillContract && (activeSkillName || activeSkillCommand)
    ? [
      activeSkillCommand ? `/${activeSkillCommand}` : "",
      activeSkillName,
      activeSkillStatusLabel,
      activeSkillShortHash ? `#${activeSkillShortHash}` : "",
    ].filter(Boolean).join(" · ")
    : "";
  const activeSkillTitle = activeSkillContract && (activeSkillName || activeSkillCommand)
    ? [
      lang === "zh" ? "当前 Skill Contract" : "Active Skill Contract",
      activeSkillCommand ? `/${activeSkillCommand}` : "",
      activeSkillName,
      activeSkillStatusLabel,
      activeSkillHash ? `hash ${activeSkillHash}` : "",
      activeSkillContract.scope ? `scope ${activeSkillContract.scope}` : "",
      activeSkillContract.activatedAt ? `${lang === "zh" ? "激活于" : "activated"} ${formatTime(activeSkillContract.activatedAt)}` : "",
      activeSkillRuleCount ? `${numberFormatter.format(activeSkillRuleCount)} ${lang === "zh" ? "条规则" : "rules"}` : "",
      activeSkillContract.staleReason ? `reason ${activeSkillContract.staleReason}` : "",
      activeSkillContract.skillPath || "",
    ].filter(Boolean).join(" · ")
    : "";

  return {
    activeSkillContract,
    activeSkillCommand,
    activeSkillName,
    activeSkillStatus,
    activeSkillStatusLabel,
    activeSkillHash,
    activeSkillShortHash,
    activeSkillRuleCount,
    activeSkillSummary,
    activeSkillTitle,
    hasActiveSkill: Boolean(activeSkillSummary),
  };
}

export type ChatMentalStateViewModel = {
  mental: RuntimeSummary["mentalState"] | undefined;
  mentalCognitiveStateValue: string;
  mentalSourceValue: string;
  mentalCognitiveStateLabel: string;
  mentalSourceLabel: string;
  mentalStateLabel: string;
  mentalSummary: string;
  mentalWhisper: string;
  mentalConfidence: string;
  mentalRelativeTime: string;
  mentalCompactLine: string;
};

export function buildChatMentalStateViewModel(options: {
  mental: RuntimeSummary["mentalState"] | null | undefined;
  lang: "zh" | "en";
  t: (key: TranslationKey) => string;
  locale: string;
  nowMs?: number;
}): ChatMentalStateViewModel {
  const { mental, t, locale, nowMs = Date.now() } = options;
  const mentalState = mental ?? undefined;
  const mentalCognitiveStateValue = String(mentalState?.cognitiveState ?? "unknown").trim().toLowerCase() || "unknown";
  const mentalSourceValue = String(mentalState?.source ?? "unavailable").trim().toLowerCase() || "unavailable";
  const mentalCognitiveStateLabel = (() => {
    switch (mentalCognitiveStateValue) {
      case "normal":
        return t("mentalCognitiveState_normal");
      case "productive":
        return t("mentalCognitiveState_productive");
      case "looping":
        return t("mentalCognitiveState_looping");
      case "thrashing":
        return t("mentalCognitiveState_thrashing");
      case "tunnel_vision":
        return t("mentalCognitiveState_tunnel_vision");
      case "disoriented":
        return t("mentalCognitiveState_disoriented");
      default:
        return t("mentalCognitiveState_unknown");
    }
  })();
  const mentalSourceLabel = (() => {
    switch (mentalSourceValue) {
      case "state":
        return t("mentalSourceState");
      case "diagnosis":
        return t("mentalSourceDiagnosis");
      default:
        return t("mentalSourceUnavailable");
    }
  })();
  // Never surface raw i18n keys like "mentalCognitiveState_unknown" in the rail badge.
  // Backend mood may be empty, English prose, or a dictionary key leaked through another domain.
  const moodRaw = String(mentalState?.mood || "").trim();
  const moodLooksLikeKey = /^[a-z][a-zA-Z0-9_]*$/.test(moodRaw) && moodRaw.includes("_");
  const mentalStateLabel = !moodRaw || moodLooksLikeKey
    ? mentalCognitiveStateLabel
    : moodRaw;
  const mentalSummary = mentalState?.feeling?.trim() || mentalState?.summary || t("mentalStatePending");
  const mentalWhisper = mentalState?.whisper?.trim() || t("mentalStatePending");
  const mentalConfidence =
    Number.isFinite(mentalState?.confidence)
      ? `${Math.round((mentalState?.confidence ?? 0) * 100)}%`
      : "--";
  const mentalRelativeTime = formatRelativeTime(mentalState?.updatedAt ?? "", nowMs, locale) || "--";
  const mentalCompactLine = [
    mentalSourceLabel,
    mentalConfidence !== "--" ? `${t("mentalConfidence")} ${mentalConfidence}` : "",
    mentalRelativeTime !== "--" ? mentalRelativeTime : "",
  ]
    .filter(Boolean)
    .join(" · ");

  return {
    mental: mentalState,
    mentalCognitiveStateValue,
    mentalSourceValue,
    mentalCognitiveStateLabel,
    mentalSourceLabel,
    mentalStateLabel,
    mentalSummary,
    mentalWhisper,
    mentalConfidence,
    mentalRelativeTime,
    mentalCompactLine,
  };
}

export type ChatSessionStateViewModel = {
  noActiveDirectSessionTitle: string;
  noActiveDirectSessionLine: string;
  activeSurfaceTitle: string;
  activeSurfaceStatus: string;
  activeSurfaceLine: string;
  sessionStateLabel: string;
  sessionStateLine: string;
  compactSessionStateLine: string;
  sessionStateValue: string;
  agentDirectSessionMismatch: boolean;
  agentPrimaryDirectSessionId: string;
  sessionBindingMismatchLine: string;
  currentTaskSummary: string;
  fileContextValue: string;
  sessionCompactRows: CompactPanelRow[];
};

export function buildChatSessionStateViewModel(options: {
  lang: "zh" | "en";
  t: (key: TranslationKey) => string;
  statusLabel: (value: string) => string;
  groupPanelActive: boolean;
  projectBusActive: boolean;
  activeSessionId: string | null | undefined;
  activeGroupRoomTitle: string | null | undefined;
  activeGroupRoomStatus: string | null | undefined;
  activeGroupRoomMode: string | null | undefined;
  activeGroupRoomPurpose: string | null | undefined;
  activeGroupRoundSummary: string | null | undefined;
  availableGroupParticipantCount: number;
  projectBusActiveAgentCount: number;
  detail: SessionDetail | null | undefined;
  directSessionActiveSummary: SessionSummary | null | undefined;
  runtimeMatchesSelectedSession: boolean;
  runtimeSessionState: string | null | undefined;
  runtimeSessionStateLine: string | null | undefined;
  runtimeTaskSummary: string | null | undefined;
  runtimeDefaultRoute: string | null | undefined;
  runtimeMismatchLine: string;
  sessionDetailBlockingError: boolean;
  sessionDetailErrorMessage: string;
  sessionDetailLoadingForActiveSession: boolean;
  activeAgentStatusMessage: string;
  latestControlSignalLine: string;
  latestControlSignalTitle: string;
  hasLatestControlSignal: boolean;
}): ChatSessionStateViewModel {
  const {
    lang,
    t,
    statusLabel,
    groupPanelActive,
    projectBusActive,
    activeSessionId,
    activeGroupRoomTitle,
    activeGroupRoomStatus,
    activeGroupRoomMode,
    activeGroupRoomPurpose,
    activeGroupRoundSummary,
    availableGroupParticipantCount,
    projectBusActiveAgentCount,
    detail,
    directSessionActiveSummary,
    runtimeMatchesSelectedSession,
    runtimeSessionState,
    runtimeSessionStateLine,
    runtimeTaskSummary,
    runtimeDefaultRoute,
    runtimeMismatchLine,
    sessionDetailBlockingError,
    sessionDetailErrorMessage,
    sessionDetailLoadingForActiveSession,
    activeAgentStatusMessage,
    latestControlSignalLine,
    latestControlSignalTitle,
    hasLatestControlSignal,
  } = options;

  const noActiveDirectSessionTitle = lang === "zh" ? "未选择会话" : "No session selected";
  const noActiveDirectSessionLine = lang === "zh" ? "选择或新建会话" : "Select or create a chat";
  const loadingDirectSessionTitle = t("loadingSession");
  const activeSurfaceTitle = groupPanelActive
    ? (
      projectBusActive
        ? (lang === "zh" ? "助手通知流" : "Agent notice stream")
        : activeGroupRoomTitle ?? (lang === "zh" ? "群聊加载中" : "Loading group")
    )
    : !activeSessionId
      ? noActiveDirectSessionTitle
      : detail?.agentDisplayName ?? detail?.title ?? directSessionActiveSummary?.agentDisplayName ?? directSessionActiveSummary?.title ?? loadingDirectSessionTitle;
  const runtimeActivity = runtimeMatchesSelectedSession ? runtimeSessionState : "";
  const sessionActivity = resolveSessionActivity(detail ?? directSessionActiveSummary ?? {}, {
    runtimeRunning: runtimeMatchesSelectedSession && activityExecution(runtimeActivity) === "running",
  });
  const sessionOutputActive = activityOutputActive(sessionActivity.execution);
  const displaySessionActivity = sessionOutputActive
    ? {
      ...sessionActivity,
      phase: sessionActivity.phase || activityPhase(runtimeActivity),
    }
    : sessionActivity;
  const directSessionStateValue = sessionOutputActive
    ? displaySessionActivity.phase || displaySessionActivity.execution
    : displaySessionActivity.outcome || displaySessionActivity.execution;
  const directSessionStateLabel = sessionActivityStatusLabel(displaySessionActivity, lang);
  const runtimeLineMatchesSessionActivity = sessionActivity.execution === "running"
    || (sessionActivity.execution === "idle" && isActivityResting(runtimeActivity));
  const activeSurfaceStatus = groupPanelActive
    ? (
      projectBusActive
        ? (lang === "zh" ? "全局广播" : "global broadcast")
        : statusLabel(activeGroupRoomStatus ?? "ready")
    )
    : directSessionStateLabel;
  const activeSurfaceLine = groupPanelActive
    ? (
      projectBusActive
        ? `${projectBusActiveAgentCount} ${lang === "zh" ? "位 active Agent · 全局广播/私信投递记录" : "active agents · broadcast/private delivery log"}`
        : (
          activeGroupRoundSummary
          || (lang === "zh"
            ? `${availableGroupParticipantCount} 位可用助手`
            : `${availableGroupParticipantCount} available agents · ${activeGroupRoomMode ?? "round_robin"} · ${activeGroupRoomPurpose ?? "discussion"}`)
        )
    )
    : "";

  const sessionStateLabel = (() => {
    if (groupPanelActive) {
      return activeSurfaceStatus;
    }
    return directSessionStateLabel;
  })();
  const sessionStateLine = groupPanelActive
    ? activeSurfaceLine
    : !activeSessionId
      ? noActiveDirectSessionLine
      : runtimeMatchesSelectedSession
        && runtimeLineMatchesSessionActivity
        && runtimeSessionStateLine
        ? runtimeSessionStateLine
        : runtimeMismatchLine || (sessionDetailBlockingError
          ? sessionDetailErrorMessage
          : activeAgentStatusMessage || detail?.taskSummary || directSessionActiveSummary?.taskSummary || (sessionDetailLoadingForActiveSession ? t("loadingSession") : t("preparingShell")));
  const compactSessionStateLine = detail?.lastTurnError
    ? [sessionStateLabel, detail.lastTurnError.httpStatus || detail.lastTurnError.reasonCode].filter(Boolean).join(" · ")
    : sessionStateLine;
  const agentDirectSessionMismatch = Boolean(detail?.agentDirectSessionMismatch);
  const agentPrimaryDirectSessionId = String(detail?.agentPrimaryDirectSessionId ?? "").trim();
  const sessionBindingMismatchLine = agentDirectSessionMismatch ? t("sessionBindingMismatchLine") : "";
  const sessionStateValue = groupPanelActive
    ? String(projectBusActive ? "ready" : activeGroupRoomStatus ?? "ready").trim().toLowerCase()
    : directSessionStateValue;

  const activeTask = detail?.activeTask ?? null;
  const activeTaskSummary = agentDirectSessionMismatch
    ? ""
    : activeTask?.goal
      || activeTask?.title
      || activeTask?.nextAction
      || activeTask?.latestSummary
      || "";
  const currentTaskSummary =
    activeTaskSummary
    || detail?.taskSummary
    || directSessionActiveSummary?.taskSummary
    || (runtimeMatchesSelectedSession ? runtimeTaskSummary : "")
    || t("preparingShell");
  const fileContextValue = detail?.defaultFileContext ?? (runtimeMatchesSelectedSession ? runtimeDefaultRoute : undefined) ?? "workspace";
  const sessionCompactRows = buildVisiblePanelRows(
    [
      {
        label: t("fileContext"),
        value: fileContextValue,
        title: fileContextValue,
      },
      ...(agentDirectSessionMismatch ? [{
        label: t("sessionBinding"),
        value: t("sessionBindingHistorical"),
        title: `${sessionBindingMismatchLine} ${agentPrimaryDirectSessionId}`,
      }] : []),
      ...(hasLatestControlSignal ? [{
        label: t("nextStateSignalsLabel"),
        value: latestControlSignalLine,
        title: latestControlSignalTitle,
      }] : []),
    ],
    [t("preparingShell"), t("loadingSession"), t("loadingContext")],
  );

  return {
    noActiveDirectSessionTitle,
    noActiveDirectSessionLine,
    activeSurfaceTitle,
    activeSurfaceStatus,
    activeSurfaceLine,
    sessionStateLabel,
    sessionStateLine,
    compactSessionStateLine,
    sessionStateValue,
    agentDirectSessionMismatch,
    agentPrimaryDirectSessionId,
    sessionBindingMismatchLine,
    currentTaskSummary,
    fileContextValue,
    sessionCompactRows,
  };
}

type AgentSessionTabOrderFields = Pick<SessionSummary, "id"> & {
  createdAt?: string;
  updatedAt?: string;
  lastActive?: string;
};

/** First parseable epoch-ms among the ordered candidates; 0 when none parse. */
function parseSessionTabOrderMs(...values: Array<string | undefined>): number {
  for (const value of values) {
    const parsed = Date.parse(String(value || "").trim());
    if (Number.isFinite(parsed) && parsed > 0) {
      return parsed;
    }
  }
  return 0;
}

/**
 * Tab order is a viewing affordance. Running activity (`updatedAt` / `lastActive`)
 * must not reshuffle tabs or the selected highlight looks stolen.
 *
 * Compare parsed epoch milliseconds, never the raw timestamp strings. The
 * optimistic create shell writes `toISOString()` (UTC, `Z`, milliseconds) while
 * the session index writes local-offset timestamps; string comparison orders
 * those by character code instead of by time, so a just-created tab jumps around
 * the strip until every source agrees on one format. `createdAt` stays the
 * primary key (activity must not reorder tabs); `updatedAt` / `lastActive` are
 * only fallbacks for a row that has no `createdAt`, and a row with no parseable
 * timestamp at all sorts last so an unfinished shell cannot steal the head.
 */
export function compareAgentSessionTabOrder(
  left: AgentSessionTabOrderFields,
  right: AgentSessionTabOrderFields,
): number {
  const leftMs = parseSessionTabOrderMs(left.createdAt, left.updatedAt, left.lastActive);
  const rightMs = parseSessionTabOrderMs(right.createdAt, right.updatedAt, right.lastActive);
  if (leftMs !== rightMs) {
    if (!leftMs) {
      return 1;
    }
    if (!rightMs) {
      return -1;
    }
    return leftMs - rightMs;
  }
  return String(left.id || "").localeCompare(String(right.id || ""));
}

export function buildAgentSessionTabs(options: {
  sessions: SessionSummary[] | null | undefined;
  selectedChatAgentDirectSessionId: string | null | undefined;
}): SessionSummary[] {
  const sessions = options.sessions ?? [];
  void options.selectedChatAgentDirectSessionId;
  return sessions
    .filter((session): session is SessionSummary => Boolean(session))
    .filter((session) => String(session.archiveState?.status || "").toLowerCase() !== "archived")
    .filter((session, index, items) => items.findIndex((item) => item.id === session.id) === index)
    .sort(compareAgentSessionTabOrder);
}

/** Parameter editors require this session's current, writable detail snapshot. */
export function canLoadSessionParameters(sessionId: string | null, detail: SessionDetail | undefined): boolean {
  return Boolean(sessionId && detail?.id === sessionId && !detail.provisionalTranscript && !detail.readOnly && !detail.externalTaskSession);
}
