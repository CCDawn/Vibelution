import type { SessionTurnItem } from "../../api/types";
import type { CodexTranscriptCell } from "./codexTranscriptCells";
import {
  resolveActiveTurnReasoningSummary,
  resolveActiveTurnRetryProgress,
  visibleActiveTurnRetryProgress,
  type ActiveTurnRetryProgress,
} from "./conversationActiveTurnStatusPresentation";
import {
  codexTranscriptToolArguments,
  codexTranscriptToolDurationSeconds,
  codexTranscriptToolRawName,
  formatCodexTranscriptDuration,
} from "./conversationToolActivityModel";
import {
  conversationToolPresentationLabel,
  subjectFromToolArguments,
} from "./conversationToolPresentation";

/** Pure presentation helpers for the live process rail and tool group summaries. */

export const LIVE_PROCESS_TARGET_MAX_LENGTH = 60;
export const LIVE_PROCESS_REASONING_MAX_LENGTH = 100;

export function compactProcessActivityText(value: string, maxLength: number) {
  const compact = String(value ?? "").replace(/\s+/g, " ").trim();
  if (!compact) {
    return "";
  }
  if (compact.length <= maxLength) {
    return compact;
  }
  return `${compact.slice(0, Math.max(1, maxLength - 1)).trimEnd()}…`;
}

export function parseProcessTimestamp(value: string | null | undefined) {
  const raw = String(value ?? "").trim();
  if (!raw) {
    return null;
  }
  const parsed = Date.parse(raw);
  return Number.isFinite(parsed) ? parsed : null;
}

export function isRetryTranscriptCell(cell: CodexTranscriptCell) {
  const content = [
    cell.title,
    cell.summary,
    cell.text,
  ].map((value) => String(value ?? "").trim().toLowerCase()).filter(Boolean).join(" ");
  return Boolean(
    content.includes("model_retry")
    || content.includes("retrying")
    || content.includes("模型连接正在重试")
    || content.includes("模型请求重试")
    || content.includes("请求重试"),
  );
}

/** Count distinct tool calls in the current turn, stable by call id when present. */
export function processToolCallCount(cells: readonly CodexTranscriptCell[]) {
  const seen = new Set<string>();
  let count = 0;
  const countKey = (key: string) => {
    if (seen.has(key)) {
      return;
    }
    seen.add(key);
    count += 1;
  };
  for (const cell of cells) {
    if (cell.kind !== "tool_call") {
      continue;
    }
    const toolCalls = cell.toolLifecycleModel?.toolCalls ?? [];
    if (toolCalls.length > 0) {
      toolCalls.forEach((call, index) => {
        const callIdentity = String(call.toolCallId || call.rawOperationId || "").trim();
        countKey(callIdentity
          ? `call:${callIdentity}`
          : `cell:${String(cell.sourceItemId || cell.id || "").trim()}:${index}`);
      });
      continue;
    }
    countKey(`cell:${String(cell.sourceItemId || cell.id || "").trim()}`);
  }
  return count;
}

function scalarArgumentText(value: unknown): string {
  if (typeof value === "string" || typeof value === "number") {
    return String(value).replace(/\s+/g, " ").trim();
  }
  if (Array.isArray(value)) {
    return value.map(scalarArgumentText).filter(Boolean).join(" ").trim();
  }
  return "";
}

const FALLBACK_TARGET_KEYS = [
  "path",
  "file_path",
  "filePath",
  "file",
  "directory",
  "dir",
  "command",
  "cmd",
  "displayCommand",
  "query",
  "pattern",
  "regex",
  "search",
  "url",
  "href",
  "action",
] as const;

/**
 * One short target for a running tool row. Curated argument extraction runs
 * first (paths become basenames, search terms win for search tools); a bounded
 * scalar fallback covers action-style arguments. Never dumps raw JSON.
 */
export function processToolTargetSummary(
  toolName: string,
  toolArguments: Record<string, unknown> | null | undefined,
  language: "zh" | "en",
  maxLength = LIVE_PROCESS_TARGET_MAX_LENGTH,
) {
  const curated = subjectFromToolArguments({ toolName, toolArguments, language });
  if (curated) {
    return compactProcessActivityText(curated, maxLength);
  }
  const args = toolArguments && typeof toolArguments === "object" && !Array.isArray(toolArguments)
    ? toolArguments
    : null;
  if (!args) {
    return "";
  }
  for (const key of FALLBACK_TARGET_KEYS) {
    const value = scalarArgumentText(args[key]);
    if (value) {
      return compactProcessActivityText(value, maxLength);
    }
  }
  return "";
}

/**
 * Retry progress for the live process line. Structured turn items win; the
 * cell fallback keeps legacy/direct cell surfaces working with the same
 * existing visible-threshold policy.
 */
export function resolveProcessRetryProgress(
  cells: readonly CodexTranscriptCell[],
  turnItems?: readonly SessionTurnItem[] | null,
): ActiveTurnRetryProgress | null {
  if (turnItems?.length) {
    const fromItems = visibleActiveTurnRetryProgress(resolveActiveTurnRetryProgress({ turnItems }));
    if (fromItems) {
      return fromItems;
    }
  }
  for (let index = cells.length - 1; index >= 0; index -= 1) {
    const cell = cells[index];
    if (!cell || !isRetryTranscriptCell(cell)) {
      continue;
    }
    const progress = resolveActiveTurnRetryProgress({
      turnItems: [{
        type: "status",
        sequence: 0,
        revision: 0,
        title: cell.title ?? "",
        summary: cell.summary ?? "",
        text: cell.text ?? "",
      } as SessionTurnItem],
    });
    const visible = visibleActiveTurnRetryProgress(progress);
    if (visible) {
      return visible;
    }
  }
  return null;
}

export type ProcessLiveActivityKind = "tool" | "reasoning" | "retry";

export type ProcessLiveActivity = {
  kind: ProcessLiveActivityKind;
  text: string;
  /** Untruncated source for a native title hint when the visible text clips. */
  fullText?: string;
};

/**
 * One visible line describing incremental activity right now.
 * Tool > live reasoning > visible retry, in that order. With none of those,
 * returns null: the stage line already carries the turn state and must not be
 * repeated as a second activity row.
 */
export function resolveProcessLiveActivity(input: {
  cells: readonly CodexTranscriptCell[];
  language: "zh" | "en";
  retryProgress?: ActiveTurnRetryProgress | null;
}): ProcessLiveActivity | null {
  const { cells, language } = input;
  for (let index = cells.length - 1; index >= 0; index -= 1) {
    const cell = cells[index];
    if (!cell || cell.kind !== "tool_call") {
      continue;
    }
    if (cell.status !== "running" && cell.status !== "pending") {
      continue;
    }
    const rawName = codexTranscriptToolRawName(cell) || String(cell.title || "").trim();
    const toolArguments = codexTranscriptToolArguments(cell);
    const label = conversationToolPresentationLabel(rawName, language, toolArguments);
    const target = processToolTargetSummary(rawName, toolArguments, language);
    const text = [label, target].filter(Boolean).join(" · ");
    return { kind: "tool", text, fullText: text };
  }
  for (let index = cells.length - 1; index >= 0; index -= 1) {
    const cell = cells[index];
    if (!cell || cell.kind !== "reasoning_summary") {
      continue;
    }
    if (cell.status !== "running" && cell.status !== "pending") {
      continue;
    }
    const lastLine = resolveActiveTurnReasoningSummary(String(cell.text || cell.summary || ""));
    if (!lastLine) {
      continue;
    }
    return {
      kind: "reasoning",
      text: compactProcessActivityText(lastLine, LIVE_PROCESS_REASONING_MAX_LENGTH),
      fullText: lastLine,
    };
  }
  const visibleRetry = visibleActiveTurnRetryProgress(input.retryProgress ?? null);
  if (visibleRetry) {
    const maxAttempts = Math.max(visibleRetry.attempt, visibleRetry.maxAttempts);
    return {
      kind: "retry",
      text: language === "zh"
        ? `第 ${visibleRetry.attempt}/${maxAttempts} 次重试`
        : `Retrying (attempt ${visibleRetry.attempt}/${maxAttempts})`,
    };
  }
  return null;
}

export type ProcessToolGroupState = "running" | "failed" | "completed";

export type ProcessToolGroupSummary = {
  state: ProcessToolGroupState;
  label: string;
  target: string;
  count: number;
  durationLabel: string;
  text: string;
};

function runningToolElapsedLabel(cell: CodexTranscriptCell, nowMs: number) {
  const rawTimestamp = cell.toolLifecycleModel?.toolCalls?.[0]?.timestamp;
  const startedMs = parseProcessTimestamp(rawTimestamp);
  if (startedMs === null || !Number.isFinite(nowMs)) {
    return "";
  }
  const seconds = Math.floor((nowMs - startedMs) / 1000);
  if (seconds < 1) {
    return "";
  }
  return formatCodexTranscriptDuration(seconds);
}

function completedToolGroupDurationLabel(tools: readonly CodexTranscriptCell[]) {
  const durations = tools
    .map(codexTranscriptToolDurationSeconds)
    .filter((duration): duration is number => duration !== null);
  if (durations.length === 0) {
    return "";
  }
  const total = durations.reduce((sum, duration) => sum + duration, 0);
  if (!(total > 0)) {
    return "";
  }
  return formatCodexTranscriptDuration(total);
}

/** Collapsed-flow tool group line: semantic tool, state, count and duration. */
export function resolveProcessToolGroupSummary(
  tools: readonly CodexTranscriptCell[],
  language: "zh" | "en",
  nowMs: number,
): ProcessToolGroupSummary | null {
  const active = tools.find((cell) => cell.status === "running" || cell.status === "pending");
  const failed = tools.find((cell) => cell.status === "failed");
  const current = active ?? failed ?? tools[tools.length - 1];
  if (!current) {
    return null;
  }
  const zh = language === "zh";
  const rawName = codexTranscriptToolRawName(current) || String(current.title || "").trim();
  const toolArguments = codexTranscriptToolArguments(current);
  const label = conversationToolPresentationLabel(rawName, language, toolArguments);
  const state: ProcessToolGroupState = active
    ? "running"
    : current.status === "failed"
      ? "failed"
      : "completed";
  const target = state === "running"
    ? processToolTargetSummary(rawName, toolArguments, language)
    : "";
  const durationLabel = state === "running"
    ? runningToolElapsedLabel(active ?? current, nowMs)
    : state === "completed"
      ? completedToolGroupDurationLabel(tools)
      : "";
  const stateLabel = state === "running"
    ? (zh ? "进行中" : "Running")
    : state === "failed"
      ? (zh ? "失败" : "Failed")
      : (zh ? "已完成" : "Done");
  const countLabel = tools.length > 1
    ? (zh ? `共 ${tools.length} 项` : `${tools.length} actions`)
    : "";
  const text = [label, target, stateLabel, countLabel, durationLabel].filter(Boolean).join(" · ");
  return {
    state,
    label,
    target,
    count: tools.length,
    durationLabel,
    text,
  };
}
