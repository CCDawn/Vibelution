import { Brain, CircleStop, RotateCw } from "lucide-react";
import { useEffect, useRef, useState } from "react";

import { useNowTick } from "../../app/useNowTick";
import { dictionaryChat } from "../../i18n/domains/dictionaryChat";
import { VButton, VStatusChip } from "../vui";
import {
  ACTIVE_TURN_RECONNECT_ACTION_COOLDOWN_MS,
  activeTurnElapsedSeconds,
  formatActiveTurnStatusLine,
  resolveActiveTurnDisconnectSeconds,
  resolveActiveTurnProgressStage,
  resolveActiveTurnRetryProgress,
  resolveActiveTurnStallSeconds,
  shouldShowActiveTurnReconnectAction,
  shouldShowNoOutputStall,
  type ActiveTurnStatusMessageLike,
} from "./conversationActiveTurnStatusPresentation";
import { useActiveTurnStreamState } from "./activeTurnStreamState";
import styles from "./ConversationActiveTurnStatusNote.styles";

export type ConversationActiveTurnStatusNoteProps = {
  message: ActiveTurnStatusMessageLike & { timestamp?: string | null };
  lang: "zh" | "en" | string;
  statusLabel?: string;
  companionMode?: boolean;
  phase?: string;
  /** The work disclosure owns the single thinking label when present. */
  advisoriesOnly?: boolean;
};

/** Routine execution has one label. Only actionable stream problems add feedback. */
export function ConversationActiveTurnStatusNote({
  message, lang, statusLabel, companionMode = false, phase = "", advisoriesOnly = false,
}: ConversationActiveTurnStatusNoteProps) {
  const stage = phase === "stopping" ? "stopping" : resolveActiveTurnProgressStage(message);
  const streamState = useActiveTurnStreamState();
  const showHeartbeat = !advisoriesOnly || companionMode;
  const stoppingStage = stage === "stopping";
  // A healthy waiting turn owns a live elapsed counter now; companion mode
  // and stopping keep no timer, while disconnect/stall advisories still tick.
  const clockActive = !companionMode && (
    streamState.streamConnected === false
    || shouldShowNoOutputStall(stage)
    || (showHeartbeat && !stoppingStage)
  );
  const nowMs = useNowTick(clockActive);
  const langKey = lang === "en" ? "en" : "zh";
  const companionStopping = companionMode && phase === "stopping";
  const retryProgress = companionMode ? null : resolveActiveTurnRetryProgress(message);
  const turnStartedAt = message.turnStartedAt || message.timestamp;
  const elapsedSeconds = companionMode || stoppingStage
    ? null
    : activeTurnElapsedSeconds(turnStartedAt, nowMs);
  const statusLine = formatActiveTurnStatusLine({
    stage,
    elapsedSeconds,
    language: langKey,
    retryProgress,
  });
  const heartbeatText = companionMode
    ? companionStopping ? (langKey === "zh" ? "正在停止" : "Stopping")
      : (langKey === "zh" ? "正在输入…" : "Typing…")
    : statusLine.text;
  const disconnectSeconds = companionMode ? null : resolveActiveTurnDisconnectSeconds({
    streamConnected: streamState.streamConnected,
    streamDisconnectedSinceMs: streamState.streamDisconnectedSinceMs,
    nowMs,
  });
  const lastActivity = Math.max(streamState.lastStreamActivityAtMs?.() ?? 0,
    streamState.lastAssistantDeltaAtMs ?? 0) || null;
  const stallSeconds = companionMode || !shouldShowNoOutputStall(stage) ? null
    : resolveActiveTurnStallSeconds({ lastAssistantDeltaAtMs: lastActivity,
      turnStartedAt, nowMs });
  const showStall = stallSeconds !== null;
  const [reconnectPending, setReconnectPending] = useState(false);
  const cooldownRef = useRef<number | null>(null);
  useEffect(() => () => {
    if (cooldownRef.current !== null) window.clearTimeout(cooldownRef.current);
  }, []);
  useEffect(() => {
    if (disconnectSeconds === null && cooldownRef.current !== null) {
      window.clearTimeout(cooldownRef.current);
      cooldownRef.current = null;
      setReconnectPending(false);
    }
  }, [disconnectSeconds]);
  const showReconnect = shouldShowActiveTurnReconnectAction({ disconnectSeconds,
    hasReconnectHandler: typeof streamState.reconnectSessionStream === "function" });
  const reconnect = () => {
    if (reconnectPending) return;
    setReconnectPending(true);
    cooldownRef.current = window.setTimeout(() => {
      cooldownRef.current = null;
      setReconnectPending(false);
    }, ACTIVE_TURN_RECONNECT_ACTION_COOLDOWN_MS);
    streamState.reconnectSessionStream?.();
  };
  const visibleElapsedSeconds = !companionMode && !stoppingStage && elapsedSeconds !== null && elapsedSeconds >= 1
    ? elapsedSeconds
    : null;
  if (!showHeartbeat && disconnectSeconds === null && !showStall) return null;
  const Icon = companionStopping ? CircleStop : Brain;
  return (
    <div className={showHeartbeat ? styles.note : styles.advisoryNote}
      role="status" aria-live="polite"
      aria-label={!companionMode && showHeartbeat ? [statusLabel, heartbeatText].filter(Boolean).join(" · ") : undefined}
      data-active-turn-stage={stage}
      data-active-turn-elapsed-seconds={visibleElapsedSeconds !== null ? String(visibleElapsedSeconds) : undefined}
      data-active-turn-disconnected={disconnectSeconds !== null ? "true" : undefined}
      data-active-turn-stalled={showStall ? "true" : undefined}
      data-companion-typing-status={companionMode ? "true" : undefined}>
      <div className={styles.body}>
        {showHeartbeat ? <span className={styles.textRow} data-testid="active-turn-heartbeat">
          <Icon className={styles.icon} size={16} aria-hidden="true" />
          <span className={`${styles.textHead} ${companionStopping ? "" : styles.activityShimmer}`}>{heartbeatText}</span>
        </span> : null}
        {disconnectSeconds !== null ? <VStatusChip tone="warning" className={styles.advisory} data-testid="active-turn-disconnected">
          {dictionaryChat[langKey].chatStreamDisconnectedReconnecting}
        </VStatusChip> : null}
        {showReconnect ? <VButton variant="ghost" density="compact" className={styles.reconnectAction}
          icon={<RotateCw size={14} aria-hidden="true" />} isDisabled={reconnectPending}
          aria-label={dictionaryChat[langKey].reconnectStream} data-testid="active-turn-reconnect"
          data-active-turn-reconnect-pending={reconnectPending ? "true" : undefined} onClick={reconnect}>
          {dictionaryChat[langKey].reconnectStream}
        </VButton> : null}
        {showStall ? <VStatusChip tone="warning" className={styles.advisory} data-testid="active-turn-stalled">
          {dictionaryChat[langKey].chatStreamNoOutputStalled}
        </VStatusChip> : null}
      </div>
    </div>
  );
}
