import type { CodexTranscriptProjection, ConversationMessage, SessionTurnItem } from "../../api/types";
import type {
  CodexRolloutTraceEvent,
  CodexRolloutTraceEventKind,
  CodexRolloutTraceRuntimeKind,
  CodexRolloutTraceStatus,
} from "./codexRolloutTrace";
import {
  normalizeCodexToolLifecycleStatus,
  type CodexTerminalModelObservation,
  type CodexTerminalOperation,
  type CodexTerminalSession,
  type CodexToolCall,
  type CodexToolLifecycleModel,
  type CodexToolLifecycleStatus,
} from "./codexToolLifecycleModel";
import type {
  CodexTranscriptCell,
  CodexTranscriptCellKind,
  CodexTranscriptCellStatus,
  CodexTranscriptCellTone,
} from "./codexTranscriptCells";
import {
  normalizeCodexTranscriptToolFailures,
  settleCodexTranscriptActiveStatuses,
} from "./codexTranscriptCells";
import {
  codexTranscriptFromTurnItems,
  finalAnswerTextFromTurnItems,
} from "../../routes/chatTurnProtocol";
import { shouldDisplayTranscriptCell } from "./conversationDisplayProtocol";
import { conversationToolSemanticLabel } from "./conversationToolSemanticLabel";
import { settledThoughtDurationSeconds } from "./conversationThoughtDuration";

export type CodexTranscriptSurfaceMode = "native" | "empty";

export type CodexTranscriptProjectionGapReason =
  | "native_missing"
  | "native_empty"
  | "native_unusable";

export type CodexTranscriptProjectionGap = {
  reason: CodexTranscriptProjectionGapReason;
  projectedCellCount: number;
};

export type CodexTranscriptSurface = {
  mode: CodexTranscriptSurfaceMode;
  source: "turnItems" | "none";
  cells: CodexTranscriptCell[];
  hasAssistantMarkdown: boolean;
  suppressProjectedProcess: boolean;
  suppressProjectedResponse: boolean;
  suppressProjectedTurnStatus: boolean;
  suppressProjectedError: boolean;
  projectionGap?: CodexTranscriptProjectionGap;
};

type NativeToolLifecycleModelInput = Partial<
  Pick<CodexTranscriptProjection, "toolCalls" | "terminalOperations" | "terminalSessions" | "modelObservations">
>;

export function hasUsableNativeCodexTranscript(message: ConversationMessage) {
  return message.role === "assistant" && message.turnItems.length > 0;
}

type AnswerCoverageCacheEntry = {
  answerCells: CodexTranscriptCell[];
  projectedAnswer: string;
  result: boolean;
};

const answerCoverageCache = new WeakMap<CodexTranscriptCell, AnswerCoverageCacheEntry>();

/** True when native assistant_markdown already owns a displayable final answer. */
export function nativeAssistantMarkdownCoversProjectedAnswer(
  cells: CodexTranscriptCell[],
  projectedAnswer: string,
) {
  const answerCells = cells.filter((cell) => (
    cell.kind === "assistant_markdown"
    && Boolean(cell.text?.trim())
    && String(cell.phase ?? "").trim().toLowerCase() !== "commentary"
  ));
  const firstAnswerCell = answerCells[0];
  if (firstAnswerCell) {
    const cached = answerCoverageCache.get(firstAnswerCell);
    if (
      cached
      && cached.projectedAnswer === projectedAnswer
      && cached.answerCells.length === answerCells.length
      && cached.answerCells.every((cell, index) => cell === answerCells[index])
    ) {
      return cached.result;
    }
  }
  const nativeAnswer = answerCells
    .map((cell) => String(cell.text ?? "").trim())
    .filter(Boolean)
    .join("\n\n");
  const result = Boolean(nativeAnswer) && (
    !projectedAnswer
    || nativeAnswer === projectedAnswer
    || nativeAnswer.includes(projectedAnswer)
    || projectedAnswer.includes(nativeAnswer)
  );
  if (firstAnswerCell) {
    answerCoverageCache.set(firstAnswerCell, { answerCells, projectedAnswer, result });
  }
  return result;
}

/**
 * Raw transcript cells come from `codexTranscriptFromTurnItems`, which is
 * recomputed per item and cached by item reference. The enclosing surface still
 * changes whenever any sibling item revises, so the per-item projections and
 * per-raw-cell mapping below keep unchanged thoughts/answers reference-stable
 * across streaming frames. WeakMaps bound the cache lifetime to live items.
 */
type CachedNativeTurnItem = {
  projection: CodexTranscriptProjection;
  cells: CodexTranscriptProjection["cells"];
  hasLifecycleHints: boolean;
  finalAnswer: string;
};

const nativeTurnItemCache = new WeakMap<SessionTurnItem, CachedNativeTurnItem>();

function cachedNativeTurnItem(item: SessionTurnItem): CachedNativeTurnItem {
  const cached = nativeTurnItemCache.get(item);
  if (cached) {
    return cached;
  }
  const projection = codexTranscriptFromTurnItems([item]);
  const entry: CachedNativeTurnItem = {
    projection,
    cells: projection.cells ?? [],
    hasLifecycleHints: hasNativeLifecycleProjection(projection),
    finalAnswer: finalAnswerTextFromTurnItems([item]),
  };
  nativeTurnItemCache.set(item, entry);
  return entry;
}

function nativeTurnItemsProjection(items: readonly SessionTurnItem[]): {
  transcript: CodexTranscriptProjection;
  hasLifecycleHints: boolean;
  projectedAnswer: string;
} {
  const cells: CodexTranscriptProjection["cells"] = [];
  const toolCalls: CodexTranscriptProjection["toolCalls"] = [];
  const terminalOperations: CodexTranscriptProjection["terminalOperations"] = [];
  const terminalSessions: CodexTranscriptProjection["terminalSessions"] = [];
  const modelObservations: CodexTranscriptProjection["modelObservations"] = [];
  const rolloutEvents: NonNullable<CodexTranscriptProjection["rolloutEvents"]> = [];
  const finalAnswers: string[] = [];
  let hasLifecycleHints = false;
  for (const item of items) {
    const entry = cachedNativeTurnItem(item);
    if (entry.cells.length > 0) {
      cells.push(...entry.cells);
    }
    if (entry.projection.toolCalls?.length) {
      toolCalls.push(...entry.projection.toolCalls);
    }
    if (entry.projection.terminalOperations?.length) {
      terminalOperations.push(...entry.projection.terminalOperations);
    }
    if (entry.projection.terminalSessions?.length) {
      terminalSessions.push(...entry.projection.terminalSessions);
    }
    if (entry.projection.modelObservations?.length) {
      modelObservations.push(...entry.projection.modelObservations);
    }
    if (entry.projection.rolloutEvents?.length) {
      rolloutEvents.push(...entry.projection.rolloutEvents);
    }
    hasLifecycleHints ||= entry.hasLifecycleHints;
    if (entry.finalAnswer) {
      finalAnswers.push(entry.finalAnswer);
    }
  }
  return {
    transcript: {
      version: 1,
      source: "native",
      messageId: items[0]?.itemId || "turn-items",
      cells,
      toolCalls,
      terminalOperations,
      terminalSessions,
      modelObservations,
      ...(rolloutEvents.length > 0 ? { rolloutEvents } : {}),
    },
    hasLifecycleHints: hasLifecycleHints || rolloutEvents.length > 0,
    projectedAnswer: finalAnswers.join("\n\n"),
  };
}

const EMPTY_NATIVE_LIFECYCLE_MODEL: CodexToolLifecycleModel = normalizeNativeToolLifecycleModel({});
const EMPTY_NATIVE_ROLLOUT_EVENTS: NonNullable<CodexTranscriptProjection["rolloutEvents"]> = [];
const EMPTY_NORMALIZED_ROLLOUT_EVENTS: CodexRolloutTraceEvent[] = [];

type NativeCellMapContext = {
  lifecycleModel: CodexToolLifecycleModel;
  rolloutEvents: NonNullable<CodexTranscriptProjection["rolloutEvents"]>;
  messageId: string;
};

type NativeRawCell = CodexTranscriptProjection["cells"][number];

const nativeCellMapCache = new WeakMap<
  NativeRawCell,
  {
    lifecycleModel: CodexToolLifecycleModel;
    rolloutEvents: NonNullable<CodexTranscriptProjection["rolloutEvents"]>;
    resolvedMessageId: string;
    mapped: CodexTranscriptCell | null;
  }
>();

function mapNativeTranscriptCell(
  cell: NativeRawCell,
  context: NativeCellMapContext,
): CodexTranscriptCell | null {
  const resolvedMessageId = cell.messageId || context.messageId;
  const cached = nativeCellMapCache.get(cell);
  if (
    cached
    && cached.lifecycleModel === context.lifecycleModel
    && cached.rolloutEvents === context.rolloutEvents
    && cached.resolvedMessageId === resolvedMessageId
  ) {
    return cached.mapped;
  }
  const legacyMarkdown = "markdown" in cell && typeof cell.markdown === "string" ? cell.markdown : "";
  const operationIds = [...(cell.operationIds ?? [])];
  const rolloutSource = cell.rolloutTraceEvents?.length
    ? cell.rolloutTraceEvents
    : operationIds.length > 0
      ? context.rolloutEvents.filter((event) => operationIds.includes(event.operationId))
      : context.rolloutEvents;
  const cellRolloutEvents: CodexRolloutTraceEvent[] = rolloutSource.length > 0
    ? normalizeNativeRolloutEvents(rolloutSource)
    : EMPTY_NORMALIZED_ROLLOUT_EVENTS;
  const cellLifecycleModel = cell.toolLifecycleModel
    ? normalizeNativeToolLifecycleModel(cell.toolLifecycleModel)
    : context.lifecycleModel;
  const commandSource = nativeCellCommandSource(operationIds, cellLifecycleModel);
  const isToolCell = cell.kind === "tool_call" || nativeCellHasToolCall(operationIds, cellLifecycleModel);
  const rawTitle = String(cell.title ?? "").trim();
  const title = isToolCell
    ? conversationToolSemanticLabel({
        toolName: rawTitle,
        summary: cell.summary,
        commandSource: cell.toolArguments ?? commandSource,
      })
    : cell.title;
  const mapped: CodexTranscriptCell = {
    id: cell.id,
    kind: cell.kind as CodexTranscriptCellKind,
    messageId: resolvedMessageId,
    status: cell.status as CodexTranscriptCellStatus,
    tone: cell.tone as CodexTranscriptCellTone,
    title,
    text: cell.text || legacyMarkdown,
    summary: cell.summary,
    failureCount: nativeCellFailureCount(cell),
    channel: cell.channel,
    phase: cell.phase,
    terminal: cell.terminal,
    provisional: cell.provisional,
    diagnosticSummary: isToolCell && rawTitle && title !== rawTitle
      ? { ...(cell.diagnosticSummary ?? {}), rawToolName: rawTitle }
      : cell.diagnosticSummary,
    operationIds,
    rolloutTraceEvents: cellRolloutEvents,
    toolLifecycleModel: cellLifecycleModel,
    toolArguments: cell.toolArguments,
    sourceItemId: cell.sourceItemId,
    originType: cell.originType,
    // Reasoning only: settled thinking seconds from the canonical item
    // stamps; undefined (renders nothing) when the stamps are absent.
    settledDurationSeconds: cell.kind === "reasoning_summary"
      ? settledThoughtDurationSeconds(cell.createdAt, cell.updatedAt) ?? undefined
      : undefined,
  };
  const displayable = shouldDisplayTranscriptCell(mapped) ? mapped : null;
  nativeCellMapCache.set(cell, {
    lifecycleModel: context.lifecycleModel,
    rolloutEvents: context.rolloutEvents,
    resolvedMessageId,
    mapped: displayable,
  });
  return displayable;
}

const EMPTY_PROJECTED_TRANSCRIPT_CELLS: CodexTranscriptCell[] = [];

const codexTranscriptSurfaceCache = new WeakMap<
  ConversationMessage,
  { projectedCells: CodexTranscriptCell[]; surface: CodexTranscriptSurface }
>();

export function resolveCodexTranscriptSurface(
  message: ConversationMessage,
  projectedCells: CodexTranscriptCell[] = EMPTY_PROJECTED_TRANSCRIPT_CELLS,
): CodexTranscriptSurface {
  if (message.role === "assistant" && hasUsableNativeCodexTranscript(message)) {
    const cached = codexTranscriptSurfaceCache.get(message);
    if (cached && cached.projectedCells === projectedCells) {
      return cached.surface;
    }
    const projection = nativeTurnItemsProjection(message.turnItems);
    const cells = codexNativeTranscriptToCells(projection.transcript, {
      turnStreaming: message.status === "running",
    });
    const hasAssistantMarkdown = cells.some((cell) => cell.kind === "assistant_markdown" && Boolean(cell.text?.trim()));
    const projectedAnswer = projection.projectedAnswer;
    const nativeCoversProjectedAnswer = nativeAssistantMarkdownCoversProjectedAnswer(cells, projectedAnswer);
    // Only suppress the outer process rail when process is actually rendered as cells.
    // Lifecycle metadata alone must not hide feedback/timeline tools (would drop the process UI).
    const hasNativeProcessProjection = hasNativeProcessCells(cells);
    const hasLifecycleHints = projection.hasLifecycleHints;
    const suppressProjectedError = cells.some((cell) => (
      cell.kind === "error_notice"
      || (cell.terminal === true && cell.status === "failed")
    ));
    // Only hide the projected response when native cells already own the final answer.
    // Short orphan fragments (e.g. "存。") must not suppress a long committed content body.
    const suppressProjectedResponse = suppressProjectedError
      || (hasAssistantMarkdown && nativeCoversProjectedAnswer);
    const surface: CodexTranscriptSurface = {
      mode: "native",
      source: "turnItems",
      cells,
      hasAssistantMarkdown,
      // Codex order: process cells then final inside the surface. Outer processNode is
      // only for fallback timelines when cells do not already carry process rows.
      suppressProjectedProcess: hasNativeProcessProjection,
      suppressProjectedResponse,
      suppressProjectedTurnStatus: suppressProjectedError
        || suppressProjectedResponse || hasNativeProcessProjection || hasLifecycleHints,
      suppressProjectedError,
    };
    codexTranscriptSurfaceCache.set(message, { projectedCells, surface });
    return surface;
  }
  return {
    mode: "empty",
    source: "none",
    cells: [],
    hasAssistantMarkdown: false,
    suppressProjectedProcess: false,
    suppressProjectedResponse: false,
    suppressProjectedTurnStatus: false,
    suppressProjectedError: false,
    projectionGap: {
      reason: nativeTranscriptProjectionGapReason(message),
      projectedCellCount: projectedCells.length,
    },
  };
}

export function codexNativeTranscriptToCells(
  transcript: CodexTranscriptProjection,
  options?: { turnStreaming?: boolean },
): CodexTranscriptCell[] {
  const lifecycleModel = hasNativeLifecycleProjection(transcript)
    ? normalizeNativeToolLifecycleModel(transcript)
    : EMPTY_NATIVE_LIFECYCLE_MODEL;
  const rolloutEvents = transcript.rolloutEvents?.length
    ? transcript.rolloutEvents
    : EMPTY_NATIVE_ROLLOUT_EVENTS;
  const context: NativeCellMapContext = {
    lifecycleModel,
    rolloutEvents,
    messageId: transcript.messageId,
  };
  const mappedCells: CodexTranscriptCell[] = [];
  for (const cell of transcript.cells ?? []) {
    const mapped = mapNativeTranscriptCell(cell, context);
    if (mapped) {
      mappedCells.push(mapped);
    }
  }
  return settleCodexTranscriptActiveStatuses(
    normalizeCodexTranscriptToolFailures(mappedCells),
    { turnStreaming: options?.turnStreaming },
  );
}

function nativeCellFailureCount(cell: CodexTranscriptProjection["cells"][number]) {
  const failureCount = Number((cell as typeof cell & { failureCount?: number }).failureCount);
  return Number.isFinite(failureCount) && failureCount > 0 ? failureCount : undefined;
}

function nativeCellHasToolCall(operationIds: string[], model: CodexToolLifecycleModel) {
  return model.toolCalls.some((toolCall) => (
    operationIds.includes(toolCall.rawOperationId)
    || operationIds.includes(toolCall.toolCallId)
  ));
}

function nativeCellCommandSource(operationIds: string[], model: CodexToolLifecycleModel) {
  const toolCallIds = new Set(
    model.toolCalls
      .filter((toolCall) => (
        operationIds.includes(toolCall.rawOperationId)
        || operationIds.includes(toolCall.toolCallId)
      ))
      .map((toolCall) => toolCall.toolCallId),
  );
  return model.terminalOperations
    .filter((operation) => (
      operationIds.includes(operation.rawOperationId)
      || operationIds.includes(operation.operationId)
      || toolCallIds.has(operation.toolCallId)
    ))
    .map((operation) => operation.request);
}

/**
 * Whether native transcript cells already own the process rail
 * (tools, reasoning, commentary, errors, status, stream tail…).
 * Exported for display-plan dual-paint guards and tests.
 */
export function hasNativeProcessCells(cells: readonly CodexTranscriptCell[]) {
  // Process trail includes tools/reasoning/status AND commentary intermediate text.
  // Treating all assistant_markdown as "not process" left commentary-only turns with
  // suppressProjectedProcess=false, so feedback "thought" + native commentary both painted.
  return cells.some((cell) => {
    if (cell.kind === "user") {
      return false;
    }
    if (cell.kind === "assistant_markdown") {
      const phase = String(cell.phase || "").trim().toLowerCase();
      const channel = String(cell.channel || "").trim().toLowerCase();
      return phase === "commentary" || phase === "interim" || channel === "commentary";
    }
    // tool_call, reasoning_summary, error_notice, status, stream_tail, …
    return true;
  });
}

function hasNativeLifecycleProjection(transcript: CodexTranscriptProjection) {
  return Boolean(
    (transcript.toolCalls?.length ?? 0) > 0
    || (transcript.terminalOperations?.length ?? 0) > 0
    || (transcript.terminalSessions?.length ?? 0) > 0
    || (transcript.modelObservations?.length ?? 0) > 0
    || (transcript.rolloutEvents?.length ?? 0) > 0,
  );
}

function normalizeNativeRolloutEvents(events: NonNullable<CodexTranscriptProjection["rolloutEvents"]>): CodexRolloutTraceEvent[] {
  return events
    .map((event): CodexRolloutTraceEvent | null => {
      const kind = normalizeRolloutEventKind(event.kind);
      if (!kind) {
        return null;
      }
      return {
        ...event,
        kind,
        status: normalizeRolloutStatus(event.status),
        runtimeKind: normalizeRolloutRuntimeKind(event.runtimeKind),
        modelObservationSource: event.modelObservationSource === "DirectToolCall" ? "DirectToolCall" : undefined,
      };
    })
    .filter((event): event is CodexRolloutTraceEvent => event !== null);
}

function normalizeRolloutEventKind(kind: string | undefined): CodexRolloutTraceEventKind | null {
  if (
    kind === "ToolCallStarted"
    || kind === "RuntimeStarted"
    || kind === "RuntimeEnded"
    || kind === "ToolCallEnded"
  ) {
    return kind;
  }
  return null;
}

function normalizeRolloutStatus(status: string | undefined): CodexRolloutTraceStatus {
  return normalizeLifecycleStatus(status);
}

function normalizeRolloutRuntimeKind(runtimeKind: string | undefined): CodexRolloutTraceRuntimeKind {
  if (runtimeKind === "terminal" || runtimeKind === "status") {
    return runtimeKind;
  }
  return "tool";
}

function normalizeNativeToolLifecycleModel(model: NativeToolLifecycleModelInput): CodexToolLifecycleModel {
  return {
    toolCalls: (model.toolCalls ?? []).map(normalizeNativeToolCall),
    terminalOperations: (model.terminalOperations ?? []).map(normalizeNativeTerminalOperation),
    terminalSessions: (model.terminalSessions ?? []).map(normalizeNativeTerminalSession),
    modelObservations: (model.modelObservations ?? []).map(normalizeNativeModelObservation).filter(
      (observation): observation is CodexTerminalModelObservation => observation !== null,
    ),
  };
}

function normalizeNativeToolCall(toolCall: NonNullable<CodexTranscriptProjection["toolCalls"]>[number]): CodexToolCall {
  return {
    ...toolCall,
    status: normalizeLifecycleStatus(toolCall.status),
    runtimeKind: toolCall.runtimeKind === "terminal" ? "terminal" : "tool",
  };
}

function normalizeNativeTerminalOperation(
  operation: NonNullable<CodexTranscriptProjection["terminalOperations"]>[number],
): CodexTerminalOperation {
  return {
    ...operation,
    kind: operation.kind === "WriteStdin" ? "WriteStdin" : "ExecCommand",
    status: normalizeLifecycleStatus(operation.status),
  };
}

function normalizeNativeTerminalSession(
  session: NonNullable<CodexTranscriptProjection["terminalSessions"]>[number],
): CodexTerminalSession {
  return {
    ...session,
    status: normalizeLifecycleStatus(session.status),
  };
}

function normalizeNativeModelObservation(
  observation: NonNullable<CodexTranscriptProjection["modelObservations"]>[number],
): CodexTerminalModelObservation | null {
  if (observation.source !== "DirectToolCall") {
    return null;
  }
  return {
    ...observation,
    source: "DirectToolCall",
  };
}

function normalizeLifecycleStatus(status: string | undefined): CodexToolLifecycleStatus {
  return normalizeCodexToolLifecycleStatus(status);
}

function nativeTranscriptProjectionGapReason(message: ConversationMessage): CodexTranscriptProjectionGapReason {
  if (message.role !== "assistant" || message.turnItems.length === 0) {
    return "native_missing";
  }
  return "native_empty";
}
