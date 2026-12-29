import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it, vi } from "vitest";

import { ChatNextStateSignalSummary, ConversationMessage, SessionTurnError } from "../../api/types";
import type { ConfigSummary } from "../../api/types";
import { conversationMessageToAgentMessage } from "../../agent-thread";
import { queryKeys } from "../../api/queryKeys";
import { dictionary } from "../../i18n/dictionary";
import { AgentContextSectionsView } from "./AgentContextSectionsView";
import { buildAgentMessageRenderState } from "./agentMessageRenderState";
import ringStyles from "./ComposerContextRing.styles";
import ringSource from "./ComposerContextRing.tsx?raw";
import styles from "./ConversationView.styles";
import agentMessageRenderStateSource from "./agentMessageRenderState.ts?raw";
import conversationViewStylesModuleSource from "./ConversationView.styles.ts?raw";
import conversationOperationDetailsSource from "./ConversationOperationDetails.tsx?raw";
import conversationStreamingResponseContentSource from "./ConversationStreamingResponseContent.tsx?raw";
import conversationStreamingResponseContentStyles from "./ConversationStreamingResponseContent.styles";
import conversationTurnAvatarContentSource from "./ConversationTurnAvatarContent.tsx?raw";
import navigatorSource from "./ConversationTurnNavigator.tsx?raw";
import navigatorStylesSource from "./ConversationTurnNavigator.styles.ts?raw";
import curationSource from "./useConversationMessageCuration.ts?raw";
import conversationViewSource from "./ConversationView.tsx?raw";
import conversationComposerIslandSource from "./ConversationComposerIsland.tsx?raw";
import conversationOperationGroupsSource from "./conversationOperationGroups.tsx?raw";
import conversationOperationRowsSource from "./conversationOperationRows.tsx?raw";
import conversationReActRowsSource from "./conversationReActRows.tsx?raw";
import conversationResponseBlocksSource from "./conversationResponseBlocks.tsx?raw";
import conversationCodexSurfaceSource from "./conversationCodexSurface.tsx?raw";
import conversationTimelineItemsSource from "./conversationTimelineItems.tsx?raw";
import conversationTimelineRowsSource from "./conversationTimelineRows.tsx?raw";
import conversationComposerSource from "./useConversationComposer.tsx?raw";
import conversationTimelineFollowSource from "./useConversationTimelineFollow.ts?raw";
import conversationProcessExpansionSource from "./useConversationProcessExpansion.ts?raw";
import conversationTurnNavSource from "./useConversationTurnNav.ts?raw";
import conversationTurnNavigationSource from "./conversationTurnNavigation.ts?raw";
import conversationInlineMarkdownSource from "./conversationInlineMarkdown.tsx?raw";
import conversationViewTypesSource from "./conversationViewTypes.ts?raw";
import useConversationSelectionQuoteSource from "./useConversationSelectionQuote.tsx?raw";
import chatConversationSurfaceModelSource from "../../routes/chat/useChatConversationSurfaceModel.tsx?raw";
import { ConversationView } from "./ConversationView";
import { createConversationCodexSurface, type ConversationCodexSurfaceDeps } from "./conversationCodexSurface";
import type { ConversationProcessDisplayMode } from "./conversationViewTypes";
import { shouldShowNextStateSignalInConversation } from "./conversationNextStateSignal";
import { isAgentInboxMessage } from "./conversationMessagePredicates";

describe("composer leading control contract", () => {
  it("announces composer errors without moving focus", () => {
    const html = renderConversation([], { showComposer: true, composerError: "Attachment limit reached" });
    expect(html).toMatch(/<p[^>]*role="alert"[^>]*>Attachment limit reached<\/p>/);
  });
  it("lets Chat replace the legacy image button without changing other routes", () => {
    expect(conversationComposerIslandSource).toContain("useConversationComposer(");
    expect(conversationComposerSource).toContain("composerLeadingControl ?? (");
    expect(conversationComposerSource).toContain("attachmentInputRef.current?.click()");
  });

  it("keeps the native attachment input hidden independently of field layout", () => {
    expect(styles.hiddenAttachmentInput).toContain("hidden");
    expect(styles.hiddenAttachmentInput).not.toContain("grid");
    const html = renderConversation([]);
    const fileInput = html.match(/<input[^>]*type="file"[^>]*>/)?.[0] ?? "";
    expect(fileInput).toContain("hiddenAttachmentInput");
    expect(fileInput).toContain(" hidden");
    expect(fileInput).not.toContain(" grid");
  });
});

// Server-rendered integration tests must exercise the loaded Markdown renderer.
// Production keeps it lazy so the initial ConversationView chunk stays small.
vi.mock("./LazyConversationMarkdownRenderer", async () => {
  const { ConversationMarkdownRenderer } = await import("./ConversationMarkdownRenderer");
  return { LazyConversationMarkdownRenderer: ConversationMarkdownRenderer };
});

const conversationViewStylesSource = [
  conversationViewStylesModuleSource,
  ...Object.keys(styles).map((key) => `.${key}`),
  ...Object.values(styles),
].join("\n");

function semanticArticleClassCount(html: string, className: string) {
  const escaped = className.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  return html.match(new RegExp(`<article class="[^"]*(?:\\s|^)${escaped}(?:\\s|")`, "g"))?.length ?? 0;
}

function renderConversation(
  messages: ConversationMessage[],
  options: {
    editingMessageId?: string;
    editUserMessageDisabled?: boolean;
    composerValue?: string;
    density?: "default" | "compact";
    composerVariant?: "compact" | "codex";
    nextStateSignals?: ChatNextStateSignalSummary[];
    userAvatarPreset?: string;
    userAvatarImageUrl?: string;
    userDisplayName?: string;
    assistantDisplayName?: string;
    assistantAvatarImageUrl?: string;
    assistantAvatarFallback?: string;
    resolveTurnAvatar?: (message: ConversationMessage) => { imageUrl?: string; fallback: string } | undefined;
    composerAttachments?: Array<{
      id: string;
      filename: string;
      previewUrl: string;
      sizeBytes: number;
      contentType: string;
      uploadStatus?: "pending" | "uploading" | "uploaded" | "failed";
      artifactId?: string;
    }>;
    onRemoveComposerAttachment?: (id: string) => void;
    onRetryComposerAttachment?: (id: string) => void;
    onRetryComposerAttachmentUploads?: () => void;
    composerReferences?: Array<{
      referenceId: string;
      kind: string;
      sessionId: string;
      title?: string;
      agentDisplayName?: string;
    }>;
    composerDisabled?: boolean;
    composerPlaceholder?: string;
    composerActionMode?: "send" | "stop";
    composerActionDisabled?: boolean;
    composerPending?: boolean;
    submitLabel?: string;
    stopPendingLabel?: string;
    composerInterruptGuidancePending?: boolean;
    interruptGuidanceLabel?: string;
    interruptGuidancePendingLabel?: string;
    composerStopPending?: boolean;
    composerSubmitPending?: boolean;
    composerError?: string;
    composerGuidance?: string;
    followupQueue?: Array<{ id: string; text: string }>;
    composerModeNotice?: string;
    composerModeTargetPreview?: string;
    cancelComposerModeLabel?: string;
    turnError?: SessionTurnError | null;
    onOpenComposerContextDetail?: () => void;
    onSafeGuidance?: () => void;
    onInterruptGuidance?: () => void;
    onCancelComposerMode?: () => void;
    showMentalSnapshots?: boolean;
    showComposer?: boolean;
    processDisplayMode?: ConversationProcessDisplayMode;
    useDefaultProcessDisplayMode?: boolean;
    activeTurnMessage?: ConversationMessage;
    phase?: string;
    sessionWorkspacePath?: string;
    onSwitchMessageVersion?: (message: ConversationMessage, targetNodeId: string) => void;
    onForkSessionFromNode?: (
      message: ConversationMessage,
      scope: "visible_path" | "with_branches",
    ) => Promise<void> | void;
    onRegenerateAssistantMessage?: (message: ConversationMessage) => void;
    regenerateDisabled?: boolean;
    regeneratePending?: boolean;
    onRetryTurn?: () => void;
    retryTurnDisabled?: boolean;
    readOnlyReason?: string;
    slashCommandSuggestions?: Array<{
      directoryName: string;
      name?: string;
      command: string;
      description?: string;
      aliases?: string[];
    }>;
    slashSkillsCatalogState?: "ready" | "loading" | "error";
    configSummary?: {
      modelLabels: Record<string, string>;
    };
  } = {},
) {
  const queryClient = new QueryClient({
    defaultOptions: {
      queries: {
        retry: false,
      },
    },
  });
  queryClient.setQueryData(["i18n", "dictionary-domains", "core,chat"], dictionary);
  if (options.configSummary) {
    queryClient.setQueryData(queryKeys.configPublic(), {
      modelLabels: options.configSummary.modelLabels,
    } as unknown as ConfigSummary);
  }
  const processDisplayProps = options.useDefaultProcessDisplayMode
    ? {}
    : { processDisplayMode: options.processDisplayMode ?? ("trace" as ConversationProcessDisplayMode) };
  return renderToStaticMarkup(
    <QueryClientProvider client={queryClient}>
      <ConversationView
        sessionId="session-1"
        title="Session"
        phase={options.phase ?? "ready"}
        composerVariant={options.composerVariant}
        messages={messages}
        activeTurnMessage={options.activeTurnMessage}
        sessionWorkspacePath={options.sessionWorkspacePath}
        density={options.density}
        showHeader={false}
        showSessionOverview={false}
        showMentalSnapshots={options.showMentalSnapshots}
        showComposer={options.showComposer}
        {...processDisplayProps}
        composerValue={options.composerValue ?? ""}
        composerPlaceholder={options.composerPlaceholder ?? "Type"}
        readOnlyReason={options.readOnlyReason}
        composerDisabled={options.composerDisabled ?? false}
        composerActionMode={options.composerActionMode}
        composerActionDisabled={options.composerActionDisabled}
        composerPending={options.composerPending ?? false}
        submitLabel={options.submitLabel}
        stopPendingLabel={options.stopPendingLabel}
        composerInterruptGuidancePending={options.composerInterruptGuidancePending}
        interruptGuidanceLabel={options.interruptGuidanceLabel}
        interruptGuidancePendingLabel={options.interruptGuidancePendingLabel}
        composerStopPending={options.composerStopPending}
        composerSubmitPending={options.composerSubmitPending}
        composerError={options.composerError}
        composerGuidance={options.composerGuidance}
        followupQueue={options.followupQueue}
        composerModeNotice={options.composerModeNotice}
        composerModeTargetPreview={options.composerModeTargetPreview}
        cancelComposerModeLabel={options.cancelComposerModeLabel}
        turnError={options.turnError}
        onOpenComposerContextDetail={options.onOpenComposerContextDetail}
        composerAttachments={options.composerAttachments}
        onRemoveComposerAttachment={options.onRemoveComposerAttachment}
        onRetryComposerAttachment={options.onRetryComposerAttachment}
        onRetryComposerAttachmentUploads={options.onRetryComposerAttachmentUploads}
        composerReferences={options.composerReferences}
        slashCommandSuggestions={options.slashCommandSuggestions}
        slashSkillsCatalogState={options.slashSkillsCatalogState}
        nextStateSignals={options.nextStateSignals}
        userAvatarPreset={options.userAvatarPreset}
        userAvatarImageUrl={options.userAvatarImageUrl}
        userDisplayName={options.userDisplayName}
        assistantDisplayName={options.assistantDisplayName}
        assistantAvatarImageUrl={options.assistantAvatarImageUrl}
        assistantAvatarFallback={options.assistantAvatarFallback}
        resolveTurnAvatar={options.resolveTurnAvatar}
        editingMessageId={options.editingMessageId}
        editUserMessageDisabled={options.editUserMessageDisabled}
        editUserMessageLabel="Edit and resend"
        defaultFileContext="workspace"
        onComposerChange={() => undefined}
        onSubmit={() => undefined}
        onSafeGuidance={options.onSafeGuidance}
        onInterruptGuidance={options.onInterruptGuidance}
        onCancelComposerMode={options.onCancelComposerMode}
        onEditUserMessage={() => undefined}
        onSwitchMessageVersion={options.onSwitchMessageVersion}
        onForkSessionFromNode={options.onForkSessionFromNode}
        onRegenerateAssistantMessage={options.onRegenerateAssistantMessage}
        regenerateDisabled={options.regenerateDisabled}
        regeneratePending={options.regeneratePending}
        onRetryTurn={options.onRetryTurn}
        retryTurnDisabled={options.retryTurnDisabled}
      />
    </QueryClientProvider>,
  );
}

describe("ConversationView VUI control contract", () => {
  it("routes conversation controls through VUI primitives", () => {
    expect(conversationViewSource).toContain('from "../vui"');
    expect(conversationViewSource).toContain("<VButton");
    expect(conversationComposerSource).toContain('from "../vui"');
    expect(conversationComposerSource).toContain("<VNativeInput");
    expect(conversationComposerSource).toContain("<VNativeTextarea");
    expect(conversationViewSource).not.toMatch(/<button\b/);
    expect(conversationViewSource).not.toMatch(/<input\b/);
    expect(conversationViewSource).not.toMatch(/<select\b/);
    expect(conversationViewSource).not.toMatch(/<textarea\b/);
    expect(conversationComposerSource).not.toMatch(/<button\b/);
    expect(conversationComposerSource).not.toMatch(/<input\b/);
    expect(conversationComposerSource).not.toMatch(/<select\b/);
    expect(conversationComposerSource).not.toMatch(/<textarea\b/);
    expect(conversationComposerSource).toContain("resolveComposerPrimaryAction");
    expect(conversationComposerSource).toContain("ConversationFollowupQueueBar");
  });

  it("reports answer and selection copy failures through the shared clipboard helper and VToast", () => {
    expect(conversationViewSource).toContain("useVToast");
    expect(conversationViewSource).toContain("copyTextToClipboard");
    expect(conversationViewSource).not.toContain("async function copyTextToClipboard");
    expect(conversationViewSource).toContain('toast(t("copyFailed"), { tone: "danger" })');
    expect(useConversationSelectionQuoteSource).toContain("useVToast");
    expect(useConversationSelectionQuoteSource).toContain("复制失败");
    expect(useConversationSelectionQuoteSource).toContain("copyText(selectedText)");
  });
});

describe("ConversationView active-turn responding stage (defect 7b)", () => {
  function statusTurnItem(code: string, sequence: number) {
    return {
      id: `active-item-${code}`,
      itemId: `active-item-${code}`,
      sessionId: "session-1",
      turnId: "turn-current",
      version: 3,
      revision: 1,
      sequence,
      type: "status",
      code,
      title: code,
      status: "running",
    };
  }

  it("keeps the responding stage observable while the answer streams", () => {
    const activeTurnLayerMessage = {
      id: "session-1-message-active-turn-current",
      role: "assistant",
      timestamp: "2026-05-22T00:02:00Z",
      turnId: "turn-current",
      status: "running",
      turnItems: [
        statusTurnItem("thinking", 1),
        statusTurnItem("responding", 2),
        {
          id: "active-item-answer",
          itemId: "active-item-answer",
          sessionId: "session-1",
          turnId: "turn-current",
          version: 3,
          revision: 1,
          sequence: 3,
          type: "agent_message",
          phase: "final_answer",
          text: "## 流式中的回答",
          status: "running",
          terminal: false,
        },
      ],
      metadata: {
        kind: "session_active_turn_layer",
        processStage: "assistant_response",
      },
    } as unknown as ConversationMessage;
    const html = renderConversation([], { activeTurnMessage: activeTurnLayerMessage });
    expect(html).toContain('data-active-turn-stage="responding"');
    expect(html).not.toMatch(/>思考中<|>工作中/);
    expect(html).toContain("流式中的回答");
    const commentary = { ...activeTurnLayerMessage, turnItems: activeTurnLayerMessage.turnItems?.map((item) => (
      item.type === "agent_message" ? { ...item, phase: "commentary" } : item
    )) } as ConversationMessage;
    const progressHtml = renderConversation([], { activeTurnMessage: commentary });
    expect(progressHtml).toMatch(/data-codex-process-work-status="true"><span data-codex-process-stage-label="true">生成回答<\/span>/);
    expect(progressHtml).not.toContain('data-codex-process-live-activity="true"');
    expect(progressHtml).toContain("流式中的回答");
    expect(progressHtml).toContain('data-codex-process-work-expanded="true"');
  });
});

describe("ConversationView stop feedback", () => {
  it.each([
    ["running", false], ["running", true], ["pending", true],
  ] as const)("shows one visible stop status for %s turn with work trail: %s", (status, hasWork) => {
    const message = {
      id: "session-1-message-active-turn-current",
      role: "assistant",
      timestamp: new Date(Date.now() - 65_000).toISOString(),
      turnId: "turn-current",
      status,
      turnItems: hasWork ? [{
        id: "work-commentary", itemId: "work-commentary", sessionId: "session-1",
        turnId: "turn-current", version: 3, type: "agent_message", status: "running",
        channel: "commentary", phase: "commentary", text: "正在查找相关文件。", revision: 1, sequence: 1,
      }] : [],
      metadata: { kind: "session_active_turn_layer", processStage: "thinking" },
    } as unknown as ConversationMessage;
    const html = renderConversation([], { activeTurnMessage: message, phase: "stopping", showComposer: false });
    expect(html.match(/>正在停止</g)).toHaveLength(1);
    expect(html).not.toContain("1 分 5 秒");
    expect(html).not.toContain(">思考中<");
    expect(html.includes('data-codex-process-work-status="true"')).toBe(hasWork);
  });
  it("shows a visible stopping label while the stop action is pending", () => {
    const html = renderConversation([], {
      showComposer: true,
      composerActionMode: "stop",
      composerPending: true,
      stopPendingLabel: "正在停止…",
    });
    expect(html).toContain('data-testid="composer-pending-feedback"');
    expect(html).toContain("正在停止…");
  });

  it("never reports queueing while the first submit awaits acknowledgement", () => {
    const html = renderConversation([], {
      showComposer: true,
      composerActionMode: "stop",
      composerPending: true,
      composerSubmitPending: true,
    });
    expect(html).toContain('data-testid="composer-pending-feedback"');
    expect(html).toContain("发送中");
    expect(html).not.toContain("正在排队");
    expect(html).not.toContain("终止中");
  });
});

describe("ConversationView timeline row extraction", () => {
  it("renders each timeline row from the extracted module", () => {
    expect(conversationViewSource).toContain('from "./conversationTimelineRows"');
    expect(conversationViewSource).toContain("createConversationTimelineRows({");
    expect(conversationViewSource).not.toContain("function renderTimelineRow");
    expect(conversationTimelineRowsSource).toContain("function renderTimelineRow");
    expect(conversationTimelineRowsSource).toContain("function ConversationUserInlineEditor");
  });
});

describe("ConversationView Codex-like transcript adapter integration", () => {
  it("builds codex transcript cells from the AgentMessage projection before rendering turns", () => {
    expect(conversationViewSource).toContain('from "./codexTranscriptCells"');
    expect(conversationViewSource).toContain("buildCodexTranscriptCells(");
    expect(conversationViewSource).toContain("agentCodexSurfacesByMessageId");
    expect(conversationTimelineRowsSource).toContain("data-codex-transcript-cell-count");
  });

  it("feeds the file deliveries panel disk-truth metadata for the rewind entry", () => {
    expect(conversationCodexSurfaceSource).toContain("conversationChangedFilesFromMetadata(message.metadata)");
    expect(conversationCodexSurfaceSource).toContain("changedFiles={conversationChangedFilesFromMetadata(message.metadata)}");
    expect(conversationCodexSurfaceSource).toContain("sessionId={sessionId}");
    expect(conversationCodexSurfaceSource).toContain('turnId={message.role === "assistant" ? message.turnId : undefined}');
  });
});

describe("ConversationView failed-turn error presentation", () => {
  const iterationStopNotice = "本轮已达执行上限，上下文已压缩，发送“继续”可接着处理。";
  const iterationStopFields = {
    reasonCode: "iteration_limit_reached",
    reasonSummary: "本轮迭代次数已达上限，压缩完成后主动收束",
    reasonDetail: "本轮已迭代 57 次；上下文压缩已成功完成（223016 → 156052 tokens）。",
    providerErrorMessage: "本轮迭代次数已达上限，压缩完成后主动收束",
    errorType: "runtime_error",
    traceId: "1cc13d294d03",
  };
  function expectIterationStopNotice(html: string) {
    expect(html.split(iterationStopNotice)).toHaveLength(2);
    expect(html).not.toContain("请求错误");
    expect(html).not.toContain("运行时错误");
    expect(html).not.toContain("网页工作台这一轮执行失败");
    expect(html).not.toContain("上游:");
    expect(html).toContain("156052 tokens");
    expect(html).toContain("1cc13d294d03");
    expect(html).toContain("<details");
    expect(html).not.toMatch(/<details[^>]*\sopen(?:=|\s|>)/);
  }

  it("renders an iteration-limit current banner as one resumable notice", () => {
    const html = renderConversation([{ id: "stop-user", role: "user", content: "继续分析", timestamp: "2026-10-23T05:26:28Z" }], {
      turnError: { ...iterationStopFields, message: "网页工作台这一轮执行失败。", recoverable: true, timestamp: "2026-10-23T05:35:53Z", turnId: "turn-1" },
    });
    expectIterationStopNotice(html);
  });

  it("renders an existing persisted iteration stop without the old runtime-error chip", () => {
    expectIterationStopNotice(renderConversation([failedTurnMessageFixture(iterationStopFields)]));
  });

  it("keeps the canonical iteration-stop cell unfinished while presenting a concise notice", () => {
    const surface = createConversationCodexSurface({
      lang: "zh",
      renderResponseText: (text: string) => <span>{text}</span>,
    } as ConversationCodexSurfaceDeps);
    const html = renderToStaticMarkup(surface.renderCodexTranscriptCell(failedTurnMessageFixture(iterationStopFields), {
      id: "iteration-stop-cell",
      messageId: "assistant-error-1",
      kind: "error_notice",
      status: "failed",
      tone: "error",
      title: "请求错误",
      summary: "网页工作台这一轮执行失败。",
      diagnosticSummary: iterationStopFields,
      terminal: true,
    }));
    expectIterationStopNotice(html);
    expect(html).toContain('data-codex-transcript-cell-status="failed"');
  });

  function failedTurnMessageFixture(metadata: Record<string, unknown>) {
    return {
      id: "assistant-error-1",
      role: "assistant",
      content: "网页工作台这一轮执行失败，本轮没有正常完成；完整错误已写入运行日志，可以稍后重试或先检查配置。",
      timestamp: "2026-05-22T00:01:00Z",
      turnId: "turn-1",
      status: "failed",
      turnItems: [
        {
          id: "assistant-error-1-item-status",
          itemId: "assistant-error-1-item-status",
          sessionId: "session-1",
          turnId: "turn-1",
          version: 3,
          revision: 1,
          sequence: 1,
          type: "status",
          code: "turn_attempt",
          title: "turn_attempt",
          text: "本轮未产出回答。",
          status: "completed",
          terminal: true,
        },
      ],
      metadata: { kind: "turn_error", ...metadata },
    } as unknown as ConversationMessage;
  }

  it("renders a human errorType chip instead of the raw code", () => {
    const html = renderConversation([
      failedTurnMessageFixture({ errorType: "provider_protocol_error" }),
    ]);
    expect(html).toContain("上游协议错误");
    expect(html).not.toContain(">provider_protocol_error<");
  });

  it("keeps the raw errorType reachable through the chip tooltip", () => {
    const html = renderConversation([
      failedTurnMessageFixture({ errorType: "provider_protocol_error" }),
    ]);
    expect(html).toContain('title="provider_protocol_error"');
  });

  it("offers the compress-context recovery action for budget-family failed turns", () => {
    const html = renderConversation([
      failedTurnMessageFixture({ errorType: "runtime_error", failureDisposition: "budget_or_context" }),
    ], { onOpenComposerContextDetail: () => undefined });
    expect(html).toContain("压缩上下文");
  });

  it("hides the compress-context action for non-budget failures", () => {
    const html = renderConversation([
      failedTurnMessageFixture({ errorType: "provider_protocol_error" }),
    ], { onOpenComposerContextDetail: () => undefined });
    expect(html).not.toContain("压缩上下文");
  });

  it("localizes the current-turn banner errorType chip too", () => {
    const html = renderConversation([
      {
        id: "message-user-1",
        role: "user",
        content: "帮我跑一次构建",
        timestamp: "2026-05-22T00:00:00Z",
      },
    ], {
      turnError: {
        message: "模型服务上游暂时失败，本轮没有完成。",
        errorType: "provider_upstream_error",
        recoverable: true,
        timestamp: "2026-05-22T00:01:00Z",
        turnId: "turn-1",
      } as SessionTurnError,
    });
    expect(html).toContain("上游服务暂不可用");
    expect(html).toContain('title="provider_upstream_error"');
  });
});

describe("ConversationView session recovery presentation", () => {
  function recoveryResumedFixture(metadata: Record<string, unknown>) {
    return {
      id: "assistant-resumed",
      role: "assistant",
      content: "已从重启中恢复，继续执行",
      timestamp: "2026-09-25T08:00:00Z",
      turnId: "turn-recovered",
      turnItems: [
        {
          id: "assistant-resumed-item",
          itemId: "assistant-resumed-item",
          sessionId: "session-1",
          turnId: "turn-recovered",
          version: 3,
          revision: 1,
          sequence: 1,
          type: "agent_message",
          phase: "final_answer",
          text: "已从重启中恢复，继续执行",
          status: "completed",
          terminal: true,
        },
      ],
      metadata: { kind: "session_recovery_resumed", ...metadata },
    } as unknown as ConversationMessage;
  }

  it("renders an in-stream recovery status row with attempt and turn meta", () => {
    const html = renderConversation([
      recoveryResumedFixture({ attempt: 2, turnLabel: "重构导出脚本" }),
    ]);
    expect(semanticArticleClassCount(html, "cliAgentLifecycleTurn")).toBe(1);
    expect(html).toContain("已从重启中恢复，继续执行");
    expect(html).toContain("重构导出脚本");
    expect(html).toContain("自动重试 2");
  });

  it("hides interrupted partials once recovery supersedes them", () => {
    const html = renderConversation([
      {
        id: "assistant-partial",
        role: "assistant",
        content: "half-streamed answer before the restart",
        timestamp: "2026-09-25T07:59:00Z",
        turnId: "turn-recovered",
        metadata: { interrupted: true, recoverySuperseded: true },
      } as unknown as ConversationMessage,
      recoveryResumedFixture({ turnLabel: "重构导出脚本" }),
    ]);
    expect(html).not.toContain("half-streamed answer before the restart");
    expect(html).toContain("已从重启中恢复，继续执行");
  });
});

describe("ConversationView compact active-turn status rails", () => {
  it("does not force-OR compact placeholder over process/feedback gates", () => {
    expect(conversationTimelineRowsSource).not.toContain("Force Thinking/waiting when in-flight with no visible paint");
    expect(conversationTimelineRowsSource).not.toMatch(
      /assistantTurnIsInFlight\(message\)\s*&&\s*!displayPlan\.shouldRenderCodexSurface/,
    );
    expect(conversationTimelineRowsSource).toContain("inFlight: assistantTurnIsInFlight(message)");
  });

  it("suppresses turnStatusNode when compact active-turn placeholder is shown", () => {
    expect(conversationTimelineRowsSource).toContain("showCompactActiveTurnPlaceholder");
    expect(conversationTimelineRowsSource).toContain(
      "!showCompactActiveTurnPlaceholder\n              && !displayPlan.suppressProjectedTurnStatus",
    );
  });
});

describe("ConversationView edit resend affordance", () => {
  it("does not force-collapse thinking sections when streaming settles", () => {
    expect(conversationViewSource).not.toContain("previousStreamingRef");
    expect(conversationViewSource).not.toContain("thought: false,\n          mental: false,\n          tools: false");
  });

  it("freezes first-seen expansion defaults so SSE status changes do not fight the UI", () => {
    expect(conversationViewSource).toContain("useConversationProcessExpansion({");
    expect(conversationProcessExpansionSource).toContain("defaultExpansionRef");
    expect(conversationProcessExpansionSource).toContain("messageDefaults[section] === undefined");
    expect(conversationProcessExpansionSource).toContain("return messageDefaults[section]");
  });
  it("does not reintroduce a fixed-rate typewriter buffer for live assistant deltas", () => {
    expect(conversationViewSource).not.toContain("STREAMING_REVEAL_INTERVAL_MS");
    expect(conversationViewSource).not.toContain("STREAMING_REVEAL_FAST_FORWARD_BACKLOG_CHARS");
    expect(conversationViewSource).not.toContain("setTimeout(pump");
    expect(conversationViewSource).not.toContain("advanceStreamingRevealText");
    expect(conversationViewSource).not.toContain("setInterval");
  });

  it("keeps answer and process toggles as borderless text controls", () => {
    expect(styles.responseToggle).toContain("border-0");
    expect(styles.responseToggle).toContain("bg-transparent");
    expect(styles.responseToggle).toContain("p-0");
    expect(styles.answerOnlyProcessToggle).toContain("border-0");
    expect(styles.answerOnlyProcessToggle).toContain("bg-transparent");
    expect(styles.answerOnlyProcessToggle).toContain("p-0");
  });

  it("keeps VUI button slot wrappers transparent for process and answer text controls", () => {
    expect(styles.answerOnlyProcessToggle).toContain("[&_[data-slot=vui-button-content]]:contents");
    expect(styles.answerOnlyProcessToggle).toContain("[&_[data-slot=vui-button-label]]:inline-grid");
    expect(styles.answerOnlyProcessToggle).toContain("grid-cols-[14px_auto_auto_minmax(0,1fr)_14px]");
    expect(styles.answerOnlyProcessToggle).toContain("max-w-full");
    expect(styles.answerOnlyProcessStatic).toContain("grid-cols-[14px_auto_auto]");
    expect(styles.responseToggle).toContain("!grid");
    expect(styles.responseToggle).toContain("!w-full");
    expect(styles.responseToggle).toContain("!justify-start");
    expect(styles.responseToggle).toContain("!text-left");
    expect(styles.responseToggle).toContain("[&_[data-slot=vui-button-content]]:contents");
    expect(styles.responseToggle).toContain("[&_[data-slot=vui-button-label]]:contents");
  });

  it("lays out static request status icon and text on one row", () => {
    expect(styles.answerOnlyProcessStatic).toContain(" grid-cols-[14px_auto_auto]");
    expect(styles.answerOnlyProcessStatic).toContain(" items-center");
    expect(styles.answerOnlyProcessStatic).toContain(" gap-1.5");
    expect(styles.answerOnlyProcessStatic).not.toContain("[&_[data-slot=vui-button-label]]");
  });

  it("keeps the latest compact process prompt on one visual line", () => {
    expect(styles.answerOnlyProcessTitle).toContain("truncate");
    expect(styles.answerOnlyProcessTitle).toContain("whitespace-nowrap");
    expect(styles.answerOnlyProcessMeta).toContain("truncate");
    expect(styles.answerOnlyProcessMeta).toContain("whitespace-nowrap");
    expect(styles.answerOnlyProcessPreview).toContain("truncate");
    expect(styles.answerOnlyProcessPreview).toContain("whitespace-nowrap");
    expect(styles.answerOnlyProcessPreview).not.toContain("whitespace-normal");
    expect(styles.answerOnlyProcessPreview).not.toContain("[overflow-wrap:anywhere]");
  });

it("anchors the back-to-bottom control to the timeline area corner as a floating icon button", () => {
    expect(styles.timelineArea).toContain("relative");
    expect(styles.timelineArea).toContain("flex-1");
    expect(styles.timelineArea).toContain("min-h-0");
    const timelineAreaSource = conversationViewSource.slice(
      conversationViewSource.indexOf('<div ref={timelineAreaRef}'),
      conversationViewSource.indexOf("{toolApproval && !toolApprovalConsumedRef.current"),
    );
    expect(timelineAreaSource).toContain("styles.backToBottomButton");
    expect(timelineAreaSource).toContain("<ArrowDown size={16} />");
    // Icon-only control: the visible label moved to title/aria-label so the
    // button stays a corner circle instead of a pill riding on the last line.
    expect(timelineAreaSource).not.toContain('<span>{t("backToBottom")}</span>');
    expect(styles.backToBottomButton).toContain("absolute");
    expect(styles.backToBottomButton).toContain("bottom-3");
    expect(styles.backToBottomButton).toContain("right-3");
    expect(styles.backToBottomButton).not.toContain("--vui-control-height-md");
    expect(styles.backToBottomButton).not.toContain("left-1/2");
    expect(styles.backToBottomButton).not.toContain("-translate-x-1/2");
    expect(styles.backToBottomButton).toContain("z-20");
    expect(styles.backToBottomButton).toContain("!inline-flex");
    expect(styles.backToBottomButton).toContain("rounded-full");
    expect(styles.backToBottomButton).toContain("size-8");
    expect(styles.backToBottomButton).toContain("backdrop-blur-[10px]");
    expect(styles.backToBottomButton).toContain("[&_[data-slot=vui-button-content]]:!inline-flex");
    expect(styles.backToBottomButton).not.toContain("[&_[data-slot=vui-button-label]]:!inline-flex");
    expect(styles.backToBottomButton).not.toContain("!w-full");
  });
  it("keeps conversation timeline previews wrapped and button slots flat", () => {
    expect(styles.timeline).toContain("overflow-y-auto");
    expect(styles.timeline).toContain("overflow-x-hidden");
    expect(styles.timeline).not.toContain("overflow-auto");
    // Scroll chaining must stop at the transcript: without overscroll containment
    // a wheel past the last message scrolls the page shell instead.
    expect(styles.timeline).toContain("overscroll-contain");
    expect(styles.timelineWithAvatarGutters).toContain("overscroll-contain");
    expect(styles.timelineCellHeader).toContain("!items-start");
    expect(styles.timelineCellHeader).not.toContain("!items-center");
    expect(styles.timelineCellHeader).toContain("!grid");
    expect(styles.timelineCellHeader).toContain("!w-full");
    expect(styles.timelineCellHeader).toContain("grid-cols-[20px_minmax(0,1fr)]");
    expect(styles.timelineCellHeader).not.toContain("grid-cols-[20px_minmax(0,1fr)_24px]");
    expect(styles.timelineCellHeader).not.toContain("_max-content_");
    expect(styles.timelineCellHeader).toContain("gap-x-2");
    expect(styles.timelineCellHeader).toContain("border-0");
    expect(styles.timelineCellHeader).toContain("bg-transparent");
    expect(styles.timelineCellHeader).toContain("p-0");
    expect(styles.timelineCellHeader).toContain("justify-start");
    expect(styles.timelineCellHeader).toContain("text-left");
    expect(styles.timelineCellHeader).toContain("shadow-none");
    expect(styles.timelineCellHeader).toContain("hover:!bg-transparent");
    expect(styles.timelineCellHeader).toContain("[&_[data-slot=vui-button-content]]:contents");
    expect(styles.timelineCellHeader).toContain("[&_[data-slot=vui-button-label]]:contents");
    expect(styles.timelineCellPreview).toContain("whitespace-normal");
    expect(styles.timelineCellPreview).toContain("[overflow-wrap:anywhere]");
    expect(styles.timelineCellPreview).toContain("line-clamp-2");
    expect(styles.timelineCellPreview).toContain("text-vui-sm");
    expect(styles.timelineCellPreview).not.toContain("text-vui-xs");
    // Codex-aligned tool chrome keeps titles muted/small; pills own the primary action label.
    expect(styles.timelineCellTitle).toContain("text-vui-xs");
    expect(styles.timelineCellTitle).toContain("font-normal");
    expect(styles.operationItem).not.toContain("860px");
    expect(styles.operationItem).toContain("w-[min(100%,72ch)]");
    expect(styles.operationItem).toContain("!rounded-none");
    expect(styles.operationItem).toContain("!border-0");
    expect(styles.operationItem).not.toContain("border-b ");
    expect(styles.operationItem).toContain("!bg-transparent");
    expect(styles.operationItem).toContain("!text-[var(--fg-secondary)]");
    expect(styles.operationItem).toContain("!p-0");
    expect(styles.operationItem).toContain("pb-1");
    expect(styles.operationStatus).toContain("justify-self-start");
  });

  it("top-aligns process disclosure rows while answer toggles keep centered labels", () => {
    expect(styles.timelineCellHeader).toContain("!items-start");
    expect(styles.answerOnlyProcessToggle).toContain("[&_[data-slot=vui-button-label]]:items-center");
    expect(styles.responseToggle).toContain("!items-center");
  });

  it("keeps timeline status meta aligned to the top of multi-line operation rows", () => {
    expect(styles.timelineCellHeader).toContain("!items-start");
    expect(styles.timelineCellTitleRow).toContain("inline-flex");
    expect(styles.timelineCellTitleRow).toContain("items-baseline");
    expect(styles.timelineCellTitleRow).toContain("gap-2");
    expect(styles.timelineCellMeta).toContain("inline-flex");
    expect(styles.timelineCellMeta).toContain("align-baseline");
    expect(styles.timelineCellMeta).toContain("whitespace-nowrap");
    expect(styles.timelineCellMeta).not.toContain("justify-self-end");
    expect(styles.timelineCellMeta).not.toContain("text-right");
    expect(styles.timelineCellMeta).not.toContain("max-w-[min(30ch,34vw)]");
    expect(styles.timelineCellMeta).toContain("text-[var(--fg-tertiary)]");
    expect(styles.timelineCellDetailButton).toContain("self-start");
  });
  it("keeps expanded process details out of nested card chrome", () => {
    expect(styles.answerOnlyProcessGroup).toContain("w-full");
    expect(styles.answerOnlyProcessGroup).toContain("max-w-full");
    expect(styles.answerOnlyProcessGroup).toContain("bg-transparent");
    expect(styles.answerOnlyProcessGroup).toContain("shadow-none");
    expect(styles.answerOnlyProcessGroup).not.toContain("rounded-[var(--radius-control)]");
    expect(styles.answerOnlyProcessGroup).not.toContain("bg-[color-mix(in_srgb,var(--surface-panel)_58%,transparent)]");
  });

  it("keeps the session summary as a single-layer metrics grid", () => {
    const summaryGridTokens = styles.summaryGrid.split(/\s+/);
    const summaryCardTokens = styles.summaryCard.split(/\s+/);
    const summaryLabelTokens = styles.summaryLabel.split(/\s+/);
    const summaryValueTokens = styles.summaryValue.split(/\s+/);

    expect(styles.summaryGrid).toContain("grid-cols-[repeat(auto-fit,minmax(min(100%,9rem),1fr))]");
    expect(summaryGridTokens).not.toContain("border");
    expect(styles.summaryGrid).not.toContain("bg-[var(--vui-surface-glass)]");
    expect(styles.summaryGrid).not.toContain("shadow-[var(--vui-shadow-hairline)]");
    expect(summaryGridTokens).not.toContain("p-2");
    expect(styles.summaryCard).toContain("rounded-[var(--radius-panel)]");
    expect(styles.summaryCard).toContain("border border-[color-mix(in_srgb,var(--vui-border-strong)_68%,transparent)]");
    expect(styles.summaryCard).toContain("bg-[var(--vui-surface-raised)]");
    expect(styles.summaryCard).not.toContain("white)");
    expect(styles.summaryCard).toContain("shadow-none");
    expect(summaryCardTokens).toEqual(expect.arrayContaining(["flex", "flex-col", "gap-1"]));
    expect(summaryLabelTokens).not.toContain("border");
    expect(summaryLabelTokens).not.toContain("p-2");
    expect(styles.summaryValue).toContain("whitespace-normal");
    expect(styles.summaryValue).toContain("break-words");
    expect(styles.summaryValue).toContain("[overflow-wrap:anywhere]");
    expect(summaryValueTokens).not.toContain("border");
    expect(summaryValueTokens).not.toContain("p-2");
  });

  it("renders live process previews as inline log text instead of white nested cards", () => {
    const inlinePreviewRules = [
      styles.answerOnlyProcessPreview,
      styles.operationItemWrap,
      styles.operationSummaryPreview,
      styles.operationSummaryText,
      styles.timelineCellPreview,
    ];

    for (const className of inlinePreviewRules) {
      expect(className).toContain("bg-transparent");
      expect(className).toContain("border-0");
      expect(className).toContain("shadow-none");
      expect(className).not.toContain("bg-[var(--vui-surface-glass)]");
      expect(className).not.toMatch(/bg-vui-surface-row|bg-\[var\(--vui-surface-row\)\]/);
      expect(className).not.toContain("shadow-[var(--vui-shadow-hairline)]");
    }

    expect(styles.answerOnlyProcessGroup_running).toContain("text-[var(--fg-secondary)]");
    expect(styles.answerOnlyProcessGroup_running).not.toContain("text-[var(--state-success)]");
    expect(styles.timelineCellPreview).toContain("line-clamp-2");
    expect(styles.operationSummaryText).toContain("line-clamp-1");
  });

  it("uses readable contrast for compact conversation metadata and toggles", () => {
    const readableRules = [
      ".turnMeta",
      ".turnMetaActions",
      ".turnIconButton",
      ".operationSummaryPreview",
      ".operationSummaryCount",
      ".answerOnlyProcessToggle",
      ".answerOnlyProcessTitle",
      ".answerOnlyProcessMeta",
      ".answerOnlyProcessPreview",
      ".timelineCellHeader",
      ".timelineCellPreview",
      ".timelineCellMeta",
      ".responseToggle",
    ];

    for (const selector of readableRules) {
      const key = selector.slice(1);
      expect(styles[key]).toBeTypeOf("string");
    }

    expect(styles.responseToggle).toContain("text-[var(--fg-secondary)]");
    expect(styles.answerOnlyProcessToggle).toContain("text-[var(--fg-secondary)]");
  });

  it("keeps message turn skeletons structural instead of nested row cards", () => {
    for (const skeletonClass of [
      styles.assistantTurn,
      styles.agentInboxTurn,
      styles.groupTranscriptTurn,
      styles.userTurn,
      styles.assistantTurnContinuation,
      styles.turnContent,
      styles.turnMeta,
      styles.turnMetaIdentity,
      styles.turnMetaActions,
      styles.turnSpeaker,
      styles.turnAvatar,
      styles.turnAvatarImage,
    ]) {
      expect(skeletonClass).not.toMatch(/bg-vui-surface-row|bg-\[var\(--vui-surface-row\)\]/);
      expect(skeletonClass).not.toContain("border border-[var(--vui-border-subtle)]");
      expect(skeletonClass).not.toMatch(/(?:^|\s)p-2(?:\s|$)/);
    }

    expect(styles.timeline).toContain("pl-[clamp(1rem,3vw,3rem)]");
    // The floating back-to-bottom control sits in the timeline's bottom-right
    // corner, so the right edge keeps a reserved corridor wider than the
    // control itself; text must never end up underneath it.
    expect(styles.timeline).toContain("@min-[864px]/conversation:pl-14");
    expect(styles.timeline).toContain("pr-[clamp(3rem,3vw,3.5rem)]");
    expect(styles.timeline).not.toContain("px-[clamp(1rem,3vw,3rem)]");
    expect(styles.timeline).not.toContain("px-3");    expect(styles.surfaceCompact).not.toContain("[&_.timeline]:px-3");
    expect(styles.assistantTurn).toContain("w-full max-w-[760px]");
    expect(styles.assistantTurn).toContain("justify-self-center");
    expect(styles.assistantTurn).toContain("grid-cols-[2rem_minmax(0,1fr)]");
    expect(styles.assistantTurn).not.toContain("[&_.turnAvatar]:hidden");
    expect(styles.assistantTurn).not.toContain("[&_.turnMeta]:hidden");
    expect(styles.agentInboxTurn).toContain("w-full max-w-[760px]");
    expect(styles.agentInboxTurn).toContain("justify-self-center");
    expect(styles.groupTranscriptTurn).toContain("w-full max-w-[760px]");
    expect(styles.groupTranscriptTurn).toContain("justify-self-center");
    expect(styles.userTurn).toContain("w-full max-w-[760px]");
    expect(styles.userTurn).toContain("justify-self-center");
    expect(styles.userTurn).toContain("grid-cols-[minmax(0,1fr)_2rem]");
    expect(styles.userTurn).not.toContain("[&_.turnAvatar]:hidden");
    expect(styles.userTurn).not.toContain("[&_.turnSpeaker]:hidden");
    expect(styles.userTurn).toContain("[&_.turnContent]:w-fit");
    expect(styles.userTurn).toContain("[&_.turnContent]:max-w-[min(76%,640px)]");
    expect(styles.userTurn).toContain("max-[719px]:[&_.turnContent]:max-w-[min(88%,36rem)]");
    expect(styles.assistantTurnContinuation).toContain("[&_.turnContent]:w-full");
    expect(styles.assistantTurnContinuation).not.toContain("[&_.turnAvatar]:hidden");
    expect(styles.assistantTurnContinuation).not.toContain("[&_.turnMeta]:hidden");
    expect(conversationTimelineRowsSource).toContain("compactHeader={false}");
    expect(conversationTimelineRowsSource).not.toContain("compactTurnHeader\n                    ? null");
    expect(styles.turnContent).toContain("gap-2");
    expect(styles.turnMeta).toContain("inline-flex");
    expect(styles.turnSpeaker).toContain("truncate");
    expect(styles.turnAvatarImage).toContain("object-cover");
    expect(styles.responseSegment_answer).toContain("[&_.responseSegmentHeader]:hidden");
  });

  it("restores chat message affordances inside semantic message bodies", () => {
    expect(styles.userMessageBody).toContain("justify-self-end");
    expect(styles.userMessageBody).toContain("w-fit");
    expect(styles.userMessageBody).toContain("max-w-full");
    expect(styles.userMessageBody).toContain("rounded-[12px]");
    expect(styles.userMessageBody).toContain("border-[var(--border-hairline)]");
    expect(styles.userMessageBody).toContain("bg-[color-mix(in_srgb,var(--vui-surface-rail)_48%,var(--vui-surface-chat))]");
    expect(styles.userMessageBody).toContain("px-4");
    expect(styles.userMessageBody).toContain("py-3");
    expect(styles.userMessageBody).toContain("shadow-[var(--vui-sheen)]");
    expect(styles.userMessageBody).toContain("text-left");


    expect(styles.answerOnlyProcessGroup).toContain("w-full");
    expect(styles.answerOnlyProcessGroup).toContain("max-w-full");
    expect(styles.answerOnlyProcessGroup).toContain("bg-transparent");
    expect(styles.answerOnlyProcessGroup).toContain("shadow-none");
    expect(styles.answerOnlyProcessGroup).toContain("p-0");
  });

  it("keeps visible message shell styles as named Tailwind slices", () => {
    expect(conversationViewStylesModuleSource).toContain("const conversationViewScope");
    expect(conversationViewStylesModuleSource).toContain("const readableMessageText");
    expect(conversationViewStylesModuleSource).toContain("const answerOnlyProcessShell");
    expect(conversationViewStylesModuleSource).toContain("const userMessageBubble");
    expect(conversationViewStylesModuleSource).not.toContain("assistantResponseSection");
    expect(conversationViewStylesModuleSource).not.toContain("assistantResponseBody");
    expect(conversationViewStylesModuleSource).toContain("answerOnlyProcessGroup: answerOnlyProcessShell");
    expect(conversationViewStylesModuleSource).toContain("userMessageBody: userMessageBubble");
  });

  it("keeps composer and send controls as named Tailwind slices", () => {
    expect(conversationViewStylesModuleSource).toContain("const conversationComposerShell");
    expect(conversationViewStylesModuleSource).toContain("const composerFieldShell");
    expect(conversationViewStylesModuleSource).toContain("const composerFieldDragActiveShell");
    expect(conversationViewStylesModuleSource).toContain("const composerRoundActionButton");
    expect(conversationViewStylesModuleSource).toContain("const composerPrimaryActionButton");
    expect(conversationViewStylesModuleSource).toContain("const composerSendActionButton");
    expect(conversationViewStylesModuleSource).toContain("composer: conversationComposerShell");
    expect(conversationViewStylesModuleSource).toContain("composerField: composerFieldShell");
    expect(conversationViewStylesModuleSource).toContain("composerFieldDragActive: composerFieldDragActiveShell");
    expect(styles.composer).toContain("grid-cols-[minmax(0,1fr)_auto]");
    expect(styles.composerActionStack).toContain("flex");
    expect(styles.composerActionStack).toContain("items-center");
    expect(styles.composerActionStack).not.toContain("grid-cols-1");
    expect(styles.composerActionStack).toContain("gap-1");
    expect(conversationViewStylesModuleSource).toContain("composerRoundButton: composerRoundActionButton");
    expect(conversationViewStylesModuleSource).toContain("composerRoundButtonPrimary: composerPrimaryActionButton");
    expect(conversationViewStylesModuleSource).toContain("sendButton: composerSendActionButton");
    expect(styles.attachButton).toContain("focus-visible:ring-[color-mix(in_srgb,var(--accent-cool)_var(--vui-alpha-line),transparent)]");
    expect(styles.attachButton).toContain("active:bg-[color-mix(in_srgb,var(--vui-surface-workspace)_18%,var(--vui-control-muted-hover))]");
    expect(styles.attachButton).toContain("disabled:hover:bg-[color-mix(in_srgb,var(--vui-control-muted)_62%,transparent)]");
    expect(styles.composerRoundButton).toContain("border-[color-mix(in_srgb,var(--border-soft)_70%,transparent)]");
    expect(styles.composerRoundButton).toContain("hover:bg-[color-mix(in_srgb,var(--vui-surface-workspace)_14%,var(--vui-control-muted-hover))]");
    expect(styles.composerRoundButton).toContain("active:border-[color-mix(in_srgb,var(--accent-cool)_var(--vui-alpha-tint),var(--vui-border-subtle))]");
    expect(styles.composerRoundButtonPrimary).toContain("!bg-[var(--fg-primary)]");
    expect(styles.composerRoundButtonPrimary).toContain("!text-[var(--vui-surface-workspace)]");
    expect(styles.sendButton).toContain("focus-visible:ring-[color-mix(in_srgb,var(--accent-cool)_38%,transparent)]");
    expect(styles.stopButton).toContain("!bg-[var(--fg-primary)]");
    expect(styles.stopButton).toContain("!text-[var(--vui-surface-workspace)]");
    expect(styles.composerAttachmentTray).toContain("flex flex-wrap");
    expect(styles.composerAttachmentTray).toContain("gap-2");
    expect(styles.composerAttachmentChip).toContain("overflow-hidden");
    expect(styles.composerAttachmentChip).toContain("rounded-xl");
    expect(styles.composerAttachmentPreview).toContain("!h-14");
    expect(styles.composerAttachmentPreview).toContain("!rounded-vui-soft");
    expect(styles.composerAttachmentThumb).toContain("size-full");
    expect(styles.composerAttachmentThumb).toContain("object-cover");
    expect(styles.composerAttachmentName).toContain("truncate");
    expect(styles.composerAttachmentMeta).toContain("tabular-nums");
    expect(styles.composerAttachmentRemoveButton).toContain("!w-6");
    expect(styles.composerFieldCodex).toContain("[@media(max-height:520px)]:min-h-[84px]");
    expect(styles.composerFieldCodex).toContain("[@media(max-height:520px)]:[&_textarea]:!min-h-[44px]");
    expect(styles.composerFieldCodex).toContain("!flex !flex-col");
    expect(styles.composerFieldCodex).toContain("[&_textarea]:!min-h-[40px]");
    expect(styles.composerFieldCodex).not.toContain("grid-rows-");
    expect(styles.inputCodex).toContain("![background:transparent]");
    expect(styles.inputCodex).toContain("!shadow-none");
    expect(styles.inputCodex).not.toContain("!bg-transparent");
    expect(styles.input).toContain("![background:transparent]");
    expect(styles.input).toContain("!shadow-none");

    const composerActionStackSource = conversationComposerSource.slice(
      conversationComposerSource.indexOf("const composerActions = "),
      conversationComposerSource.indexOf("\n\n  const composerSurface", conversationComposerSource.indexOf("const composerActions = ")),
    );
    expect(composerActionStackSource).not.toContain("className={styles.attachButton}");
    expect(composerActionStackSource).toContain("className={primaryActionClassName}");
    expect(conversationComposerSource).toContain('composerVariant === "codex" ? styles.composerToolbarCodex : styles.composerToolbar');
    expect(conversationComposerSource).toContain("className={styles.attachButton}");
    expect(conversationComposerSource).toContain("<ConversationTurnModelControl {...turnModelControl} />");
    expect(conversationComposerSource).toContain("<ConversationInferenceControl {...llmControl} />");
    expect(conversationComposerSource).toContain("<ConversationComposerMetrics");
    // Ring internals are owned by ComposerContextRing.test.tsx; keep only the
    // regressions that would silently slip back in at this call site.
    expect(ringSource).toContain('role="progressbar"');
    expect(ringSource).toContain("data-composer-context-composition");
    expect(ringSource).toContain("isIconOnly");
    expect(ringSource).not.toContain("ContourArcs");
    expect(ringSource).not.toContain("var(--vui-border-subtle) 90%");
    expect(ringStyles.trigger).toContain("!rounded-md");
    expect(ringStyles.trigger).toContain("tabular-nums");
    expect(ringStyles.ring).toContain("size-5");
    expect(ringStyles.ring).not.toContain("overflow-hidden");
    expect(ringStyles.ring.split(/\s+/)).not.toContain("ring");
    expect(conversationViewSource).toContain("composerContextRing");
    expect(conversationComposerSource).toContain('composerVariant === "codex" ? composerActions : null');
    expect(conversationComposerSource).toContain('composerVariant === "compact" ? composerActions : null');
    expect(styles.composerToolbar).toContain("items-center");
    expect(styles.composerToolbarEnd).toContain("max-w-full");
    expect(styles.composerToolbarEnd).not.toContain("max-w-[min(200px");
    expect(conversationComposerSource).toContain('data-testid="composer-primary-action"');
    expect(conversationComposerSource).toContain("styles.composerRoundButtonPrimary");
    expect(conversationComposerSource).toContain("resolveComposerPrimaryAction");

  });
  it("keeps inline edit chrome compact after the composer edit bar removal", () => {
    // The composer bottom edit bar is gone: no orphaned keys may linger.
    for (const orphan of [
      "composerEditModeBar",
      "composerEditModeCancel",
      "composerEditModeCopy",
      "composerEditModeIcon",
      "composerEditModeLabel",
      "composerEditModeDescription",
      "composerEditModePreview",
      "composerEditModeWarning",
      "composerModeNotice",
      "composerModeNoticeIcon",
    ]) {
      expect(conversationViewSource).not.toContain(`styles.${orphan}`);
      expect(Object.keys(styles)).not.toContain(orphan);
    }
    // The row editor owns the edit surface now: accent-tinted shell, capped
    // self-sizing input, and a labeled rerun submit that stays a pill.
    expect(styles.turnInlineEditor).toContain("accent-cool");
    // The editor is the user bubble, so it carries the bubble radius rather
    // than a control radius that read as a detached form.
    expect(styles.turnInlineEditor).toContain("rounded-[12px]");
    expect(styles.turnInlineEditorInput).toContain("max-h-64");
    expect(styles.turnInlineEditorInput).toContain("resize-none");
    expect(styles.turnInlineEditorInput).toContain("overflow-y-auto");
    expect(styles.turnInlineEditorActions).toContain("justify-end");
    expect(styles.turnInlineEditorChipRow).toContain("flex-wrap");
    expect(styles.turnEditBadge).toContain("rounded-full");
    expect(styles.turnEditing).toContain("userMessageBody");
    expect(styles.turnEditing).not.toContain("vuiOpaqueRowClass");
    expect(styles.turnEditing).not.toMatch(/\bp-2\b/);
  });

  it("uses shared readable scale tokens for dense conversation text", () => {
    expect(conversationViewStylesSource).toContain("text-vui-xs");
    expect(conversationViewStylesSource).toContain("text-vui-sm");
    expect(conversationViewStylesSource).toContain("text-vui-md");
    expect(conversationViewStylesSource).toContain("text-vui-chat");
    expect(conversationViewStylesSource).not.toMatch(/font-size:\s*0\.(?:6\d|7[0-7])rem/);
  });
  it("caches response segmentation while delegating markdown rendering to the shared renderer", () => {
    expect(conversationViewSource).toContain("useConversationProcessExpansion({");
    expect(conversationProcessExpansionSource).toContain("const responseSegmentCacheRef = useRef<Map<string, ResponseSegment[]>>(new Map())");
    expect(conversationProcessExpansionSource).toContain("function getCachedResponseSegments(content: string)");
    expect(conversationProcessExpansionSource).toContain('from "./conversationResponseSegmentCache"');
    expect(conversationProcessExpansionSource).toContain("return getCachedResponseSegmentsFromCache(");
    expect(conversationViewSource).not.toContain("trimOldestCacheEntries(");
    expect(conversationProcessExpansionSource).not.toContain("trimOldestCacheEntries(");
    expect(conversationViewSource).not.toContain("markdownBlockCacheRef");
    expect(conversationViewSource).not.toContain("MARKDOWN_PARSE_CACHE_LIMIT");
    expect(conversationViewSource).not.toContain("function getCachedMarkdownBlocks(content: string)");
    expect(conversationViewSource).not.toContain("parseConversationMarkdownBlocks");
    // Answer bodies keep the shared lazy markdown renderer; only group-transcript
    // chat lines delegate to the pure inline renderer.
    expect(conversationResponseBlocksSource).toContain("<LazyConversationMarkdownRenderer");
    expect(conversationTimelineRowsSource).toContain(
      "renderConversationInlineMarkdown(assistantFinalAnswerText(message), groupTranscriptInlineClassNames)",
    );
    expect(conversationTimelineRowsSource).toContain('from "./conversationInlineMarkdown"');
    expect(conversationViewSource).not.toContain('from "./ConversationMarkdownRenderer"');
    expect(conversationTimelineRowsSource).toContain("const responseSegments = showResponseBlock && !isStreamingStatusPlaceholder && !isResponseStreaming");
    expect(conversationTimelineRowsSource).not.toContain("responseExpanded && !isResponseStreaming");
    expect(conversationTimelineRowsSource).toContain("? getCachedResponseSegments(responseText)");
    expect(conversationProcessExpansionSource).toContain("const prewarmMessages = timelineMessages");
    expect(conversationProcessExpansionSource).toContain("window.setTimeout(prewarmNext, 48)");
  });

  it("renders the codex assistant cell through one component type across streaming and settled", () => {
    // Settle must not swap renderer component types: the transcript cell
    // keeps ConversationStreamingResponseContent mounted and the streaming
    // decision travels as the isStreaming prop instead.
    expect(conversationResponseBlocksSource).toContain("function renderAssistantTranscriptResponseText(");
    expect(conversationResponseBlocksSource).toContain("isStreaming={isStreaming}");
    expect(conversationCodexSurfaceSource).toContain(
      "renderAssistantTranscriptResponseText(\n            text,\n            assistantTurnIsStreaming(message),",
    );
    expect(conversationViewSource).not.toContain("renderStreamingResponseText");
    expect(conversationViewSource).not.toMatch(
      /assistantTurnIsStreaming\(message\)\s*\?\s*render\w+ResponseText/,
    );
  });

  it("threads the session workspace root into every markdown render path", () => {
    // The route prefers the absolute workspaceRoot (backend resolves the
    // relative workspacePath against PROJECT_ROOT) and falls back to the raw
    // workspacePath; without a root the markdown link classifier keeps
    // workspace-file hrefs inert (legacy anchor).
    expect(conversationViewSource).toContain("sessionWorkspacePath,");
    expect(chatConversationSurfaceModelSource).toContain(
      "sessionWorkspacePath: detail.workspaceRoot || detail.workspacePath,",
    );
    // Segment bodies, the assistant transcript cell, and the settled file-reference
    // chip row each forward the root and the chrome language together.
    expect(conversationResponseBlocksSource.match(/workspaceRoot=\{sessionWorkspacePath\}/g)?.length).toBe(3);
    expect(
      conversationResponseBlocksSource.match(/workspaceRoot=\{sessionWorkspacePath\}\n        language=\{lang\}/g)?.length,
    ).toBe(3);
    // Prop lives on the shared view contract so the composer bridge passes it
    // through its ConversationViewProps-derived spread.
    expect(conversationViewTypesSource).toContain("sessionWorkspacePath?: string");
    // The streaming transcript content threads the root into its stable
    // markdown subtree (settled answers render through the same renderer).
    expect(conversationStreamingResponseContentSource).toContain("workspaceRoot={workspaceRoot}");
    expect(conversationStreamingResponseContentSource).toContain("language={language}");
    expect(conversationResponseBlocksSource).toContain("onOpenRailFile={onOpenRailFile}");
    expect(conversationStreamingResponseContentSource).toContain("onOpenRailFile={onOpenRailFile}");
    expect(chatConversationSurfaceModelSource).toContain("onOpenRailFile: ordinaryChangeRail ? openOrdinaryRailFile : undefined");
  });

  it("keeps tool detail expansion work off collapsed renders", () => {
    expect(conversationViewSource).toContain('from "./conversationTimelineItems"');
    expect(conversationTimelineItemsSource).toContain('from "./ConversationOperationDetails"');
    expect(conversationViewSource).not.toContain("function DeferredOperationDetails");
    expect(conversationViewSource).not.toContain("useDeferredValue");
    expect(conversationOperationDetailsSource).toContain("export function DeferredOperationDetails");
    expect(conversationOperationDetailsSource).toContain("const deferredExpanded = useDeferredValue(expanded)");
    expect(conversationOperationDetailsSource).toContain("const detailRows = deferredExpanded ? buildDetailRows(operation) : []");
    expect(conversationTimelineItemsSource).toContain("const canExpandDetails = hasOperationDetails(operation)");
    expect(conversationTimelineItemsSource).toContain("<DeferredOperationDetails");
    expect(conversationViewSource).not.toContain("OPERATION_DETAILS_CLASS_NAMES");
    expect(conversationViewSource).not.toContain("classNames={OPERATION_DETAILS_CLASS_NAMES}");
    expect(conversationOperationDetailsSource).toContain('import styles from "./ConversationOperationDetails.styles"');
    expect(conversationOperationDetailsSource).toContain("classNames = styles");
    expect(conversationTimelineItemsSource).toContain("buildOperationDetailRows(detailOperation, operationDetailLabels)");
    expect(conversationViewSource).not.toContain("function operationDetailRows(");
    expect(conversationViewSource).not.toContain("function readableOperationResult(");
    expect(conversationViewSource).not.toContain("function structuredResultSummary(");
    expect(conversationViewSource).not.toContain("function naturalRecordText(");
    expect(conversationViewSource).not.toContain("const detailRows = detailsExpanded ? operationDetailRows(operation) : []");
  });

  it("keeps extracted conversation child views owning their local style defaults", () => {
    expect(conversationStreamingResponseContentSource).toContain('import styles from "./ConversationStreamingResponseContent.styles"');
    expect(conversationStreamingResponseContentSource).toContain("classNames = styles");
    expect(conversationTurnAvatarContentSource).toContain('import styles from "./ConversationTurnAvatarContent.styles"');
    expect(conversationTurnAvatarContentSource).toContain("imageClassName = styles.turnAvatarImage");
    expect(conversationInlineMarkdownSource).toContain('import styles from "./conversationInlineMarkdown.styles"');
    expect(conversationInlineMarkdownSource).toContain("classNames: ConversationInlineMarkdownClassNames = styles");
    expect(conversationViewSource).not.toContain("classNames={{");
    expect(conversationViewSource).not.toContain("imageClassName={styles.turnAvatarImage}");
  });

  it("centralizes compact process signals in AgentMessage render state", () => {
    expect(agentMessageRenderStateSource).toContain("function compactJsonSignal(value: unknown)");
    expect(agentMessageRenderStateSource).toContain("function compactTextSignal(value: unknown)");
    expect(agentMessageRenderStateSource).toContain("compactJsonSignal(part.arguments ?? {})");
    expect(agentMessageRenderStateSource).toContain("compactTextSignal(part.resultPreview ?? \"\")");
    expect(conversationViewSource).not.toContain("JSON.stringify(toolCall.arguments ?? {})");
    expect(conversationViewSource).not.toContain("function lightweightJsonSignal(value: unknown)");
    expect(conversationViewSource).not.toContain("function lightweightTextSignal(value: unknown)");
  });

  it("keeps active-turn projection and history expansion anchors outside the render hot path", () => {
    expect(conversationViewSource).toContain("./useAgentMessageTimelineProjection");
    expect(conversationViewSource).not.toContain("./useConversationTimelineProjection");
    expect(conversationViewSource).toContain("projectAgentMessageTimelineMessages");
    expect(conversationViewSource).toContain("const activeAgentMessageTimelineProjection = useMemo");
    expect(conversationViewSource).toContain("activeAgentMessageTimelineProjection.messages");
    expect(conversationViewSource).toContain("activeAgentMessageTimelineProjection.agentMessages");
    expect(conversationViewSource).toContain("activeAgentMessageTimelineProjection.streamingMessages");
    expect(conversationViewSource).toContain("activeAgentMessageTimelineProjection.rowIdentities");
    expect(conversationViewSource).toContain("captureTimelineRowKeyAnchor");
    expect(conversationTimelineFollowSource).toContain("restoreTimelineRowKeyAnchor");
    expect(conversationViewSource).not.toContain("projectConversationTimelineMessages");
    expect(conversationViewSource).not.toContain("const activeTimelineProjection = useMemo");
    expect(conversationViewSource).not.toContain("buildConversationTimelineRowIdentities(activeTimelineMessages)");
  });  it("keeps AgentThread projection behind a focused hook", () => {
    expect(conversationViewSource).toContain("useAgentThread");
    expect(conversationViewSource).toContain("const activeAgentMessages = activeAgentMessageTimelineProjection.agentMessages");
    expect(conversationViewSource).toContain("const agentThread = useAgentThread(sessionId, activeAgentMessages)");
    expect(conversationViewSource).not.toContain("useAgentThreadProjection");
    expect(conversationViewSource).not.toContain("function useAgentThreadForTimelineMessages");
    expect(conversationViewSource).not.toContain("agentMessageCacheRef");
    expect(conversationViewSource).not.toContain("conversationMessagesToAgentThread(");
  });

  it("binds AgentMessages to conversation turns by id instead of timeline index", () => {
    expect(conversationViewSource).toContain("agentMessagesByMessageId");
    expect(conversationViewSource).not.toContain("agentThread.messages[index]");
  });

  it("keeps AgentMessage render-state collection behind a focused helper", () => {
    expect(conversationViewSource).toContain("buildAgentMessageRenderState");
    expect(conversationViewSource).toContain("const agentRenderState = buildAgentMessageRenderState(agentMessage)");
    expect(conversationViewSource).not.toContain("function contentSectionIdsForChannel");
    expect(conversationViewSource).not.toContain("function processSectionIdsForSections");
  });

  it("does not recreate AgentMessage section state from legacy ConversationMessage helpers", () => {
    expect(conversationViewSource).not.toContain("function conversationMessageAgentSectionState");
    expect(conversationViewSource).not.toContain("conversationMessageHasAgentResponseBlock");
    expect(conversationViewSource).not.toContain("conversationMessageToAgentMessage(message)");
  });

  it("coalesces streaming auto-scroll frames without dispatching bottom state on every token", () => {
    expect(conversationViewSource).toContain("streamingScrollFrameRef");
    expect(conversationViewSource).toContain("function scrollTimelineToBottom");
    expect(conversationViewSource).toContain("timelineFollowApiRef.current?.scrollTimelineToBottom");
    expect(conversationTimelineFollowSource).toContain("function scrollTimelineToBottom");
    expect(conversationTimelineFollowSource).toContain("if (!wasAtBottom) {");
    expect(conversationViewSource).toContain("onStreamingFramePaint({");
    expect(conversationViewSource).toContain("paintedAtMs: conversationPerformanceNowMs()");
    expect(conversationViewSource).not.toContain("const frameId = window.requestAnimationFrame");
  });

  it("restores per-session timeline scroll memory on thread revisit (C6)", () => {
    expect(conversationViewSource).toContain("useConversationTimelineFollow({");
    expect(conversationTimelineFollowSource).toContain("peekSessionTimelineScroll");
    expect(conversationTimelineFollowSource).toContain("restoreSessionTimelineScroll");
    expect(conversationTimelineFollowSource).toContain("rememberSessionTimelineScroll");
    expect(conversationTimelineFollowSource).toContain("initializedSessionRef.current !== sessionId");
  });

  it("does not re-measure the whole timeline when the conversation switches (ZCode parity)", () => {
    // The index fallback key is namespaced by session (asserted below), so two
    // conversations can never share one item-size cache entry and a switch has
    // nothing to clear. A synchronous `timelineVirtualizer.measure()` here only
    // forced a full reflow before the first paint: measured on the running app
    // it blocked the main thread for 1.5-1.8s and stretched a first visit to
    // 2.6s of blank transcript. Mounted rows are corrected by measureElement.
    expect(conversationViewSource).not.toContain("timelineVirtualizer.measure();");
    expect(conversationViewSource).toContain("measureElement: measureConversationVirtualRow");
  });

  it("keeps react-virtual measurement and streaming paint free of per-render thrash", () => {
    // react-virtual owns row measurement: stable keys feed its item-size cache,
    // and row refs delegate to measureElement (rAF-batched ResizeObserver).
    expect(conversationViewSource).toContain("useVirtualizer({");
    expect(conversationViewSource).toContain("getItemKey: (index) =>");
    // The index fallback is namespaced by session, so a row without a stable
    // key yet cannot inherit the previous transcript measured height.
    expect(conversationViewSource).toContain(
      "timelineHistoryRowKeys[index] ?? `timeline-row-${sessionId}-${index}`",
    );
    expect(conversationViewSource).toContain("measureTimelineVirtualRow");
    expect(conversationViewSource).toContain("useAnimationFrameWithResizeObserver: true");
    expect(conversationViewSource).toContain("measureElement: measureConversationVirtualRow");
    // Virtual history and its live tail share the approved responsive rhythm.
    expect(conversationViewSource).toContain('TIMELINE_NARROW_VIEWPORT_QUERY = "(max-width: 719px)"');
    expect(conversationViewSource).toContain("TIMELINE_VIRTUAL_ROW_GAP_PX = 28");
    expect(conversationViewSource).toContain("TIMELINE_VIRTUAL_SCROLL_MARGIN_PX = 28");
    expect(conversationViewSource).toContain("TIMELINE_NARROW_ROW_GAP_PX = 20");
    expect(conversationViewSource).toContain("TIMELINE_NARROW_SCROLL_MARGIN_PX = 22");
    expect(conversationViewSource).toContain("gap: narrowTimelineViewport ? TIMELINE_NARROW_ROW_GAP_PX : TIMELINE_VIRTUAL_ROW_GAP_PX");
    expect(conversationViewSource).toContain("scrollMargin: narrowTimelineViewport ? TIMELINE_NARROW_SCROLL_MARGIN_PX : TIMELINE_VIRTUAL_SCROLL_MARGIN_PX");
    expect(conversationViewSource).toContain("virtualStartPx: virtualItem.start - timelineVirtualizer.options.scrollMargin");
    expect(conversationViewSource).toContain("geometryReflow: true");
    expect(conversationTimelineFollowSource).toContain("!pending.geometryReflow && activeTimelineMessages.length === pending.startLength");
    expect(styles.timelineContent).toContain("gap-7 max-[719px]:gap-5");
    expect(styles.timeline).toContain("pt-7");
    expect(styles.timeline).toContain("max-[719px]:py-[22px]");
    expect(conversationViewSource).not.toContain("timelineRowResizeObserversRef");
    expect(conversationViewSource).not.toContain("scheduleTimelineHeightVersionBump");
    expect(conversationViewSource).toContain("streamingPaintMetricsRef");
    // ChatGPT/Claude: send always re-pins stick-to-bottom even after user scrolled up.
    expect(conversationViewSource).toContain("scrollTimelineToBottom");
    expect(conversationComposerSource).toContain("const pinFollowLatestForSubmit = useCallback(");
    expect(conversationComposerSource).toContain("const handleSendAndFollowLatest = useCallback(");
    expect(conversationComposerSource).toContain("handleSendAndFollowLatest()");
    expect(conversationViewSource).toContain("handleSendAndFollowLatest,");
    expect(conversationTimelineRowsSource).toContain("ref={rowPlan.virtualStartPx === null ? undefined : measureTimelineVirtualRow}");
    expect(conversationViewSource).toContain("timelineContentRef");
    expect(conversationViewSource).toContain("styles.timelineContent");
    // Content-host ResizeObserver still re-pins only while following latest.
    const contentRoBlock = conversationTimelineFollowSource.slice(
      conversationTimelineFollowSource.indexOf("// Stick-to-bottom: re-pin when timeline viewport or content height changes"),
      conversationTimelineFollowSource.indexOf("}, [sessionId, activeTimelineMessages.length > 0]);"),
    );
    expect(contentRoBlock).toContain("shouldStickTimelineToBottomOnContentResize");
    expect(contentRoBlock).toContain("scheduleTimelineScrollToBottom()");
    expect(conversationViewSource).toContain("pinnedLatestUserMessageIdRef");
    expect(conversationTimelineFollowSource).toContain("latestUserChanged");
    // Paint effect must not depend on Map/array identities that change every render.
    const paintBlock = conversationViewSource.slice(
      conversationViewSource.indexOf("if (!streamingTimelineScrollSignal || !onStreamingFramePaint)"),
      conversationViewSource.indexOf("readingViewportAnchorRef.current", conversationViewSource.indexOf("if (!streamingTimelineScrollSignal || !onStreamingFramePaint)")),
    );
    expect(paintBlock).toContain("streamingTimelineScrollSignal");
    expect(paintBlock).not.toContain("agentRenderStatesByMessageId");
    expect(paintBlock).not.toContain("streamingTimelineMessages");
  });

  it("virtualizes the whole history and renders the running turn as an independent live tail", () => {
    // No client message window: every local message is renderable.
    expect(conversationViewSource).toContain("const visibleMessageCount = displayMessages.length;");
    expect(conversationViewSource).not.toContain("INITIAL_VISIBLE_MESSAGE_COUNT");
    expect(conversationViewSource).not.toContain("nextVisibleMessageLimit");
    // Trailing in-flight rows leave the virtual window as the live-tail block.
    expect(conversationViewSource).toContain("const timelineLiveTailStartIndex = useMemo");
    expect(conversationViewSource).toContain("conversationLiveTailStartIndex(activeTimelineMessages)");
    expect(conversationViewSource).toContain("timelineLiveTailMessages.length");
    expect(conversationViewSource).toContain('data-conversation-virtual-host="1"');
    // Follow/anchor semantics keep the production contracts.
    expect(conversationTimelineFollowSource).toContain("resolveTimelineFollowState({");
    expect(conversationViewSource).toContain("captureTimelineRowKeyAnchor(timelineRef.current)");
    expect(conversationTimelineFollowSource).toContain("restoreTimelineRowKeyAnchor(timeline, pending.anchor)");
  });it("colors operation rows from each operation status instead of the operation kind", () => {
    expect(conversationOperationRowsSource).toContain("function operationStatusToneClassName(operation: AgentMessageOperation)");
    expect(conversationOperationRowsSource).toContain("operationStatusTone(operation)");
    expect(conversationOperationGroupsSource).toContain("const statusTone = operationStatusToneClassName(operation);");
    expect(conversationOperationGroupsSource).toContain("styles[`operationItem_${statusTone}`]");
    expect(conversationOperationGroupsSource).toContain("styles[`operationIcon_${statusTone}`]");
    expect(conversationOperationGroupsSource).toContain("styles[`operationText_${statusTone}`]");
    expect(conversationTimelineItemsSource).toContain("styles.timelineCellBody");
    expect(conversationTimelineItemsSource).toContain("styles.timelineCellTitle");
    expect(styles.operationItem_success).toContain("!text-[var(--fg-secondary)]");
    expect(styles.operationItem_success).not.toContain("state-success");
    expect(styles.operationItem_failed).toContain("!text-[var(--state-error)]");
    expect(styles.operationItem_warning).toContain("!text-[var(--state-warning)]");
    expect(styles.operationText_success).toContain("!text-[var(--fg-secondary)]");
    expect(styles.operationText_success).not.toContain("state-success");
    expect(styles.operationText_failed).toContain("!text-[var(--state-error)]");
    expect(styles.operationText_warning).toContain("!text-[var(--state-warning)]");
  });

  it("normalizes incomplete live timeline fields at the render boundary", () => {
    expect(conversationOperationRowsSource).toContain('const status = String(operation.status ?? "").trim().toLowerCase();');
    expect(conversationTimelineItemsSource).toContain('const rawTimelineTitle = String(item.title ?? "").trim();');
    expect(conversationTimelineItemsSource).toContain('const itemSummary = String(item.summary ?? "").trim();');
  });

  it("keeps successful child tool rows neutral inside a failed process group", () => {
    expect(conversationReActRowsSource).toContain("const statusTone = operationStatusToneClassName(operation);");
    expect(conversationReActRowsSource).toContain("styles[`operationText_${statusTone}`]");
    expect(conversationReActRowsSource).toContain("styles[`operationStatus_${statusTone}`]");
    expect(styles.reActToolName).toContain("text-[var(--fg-primary)]");
    expect(styles.operationText_success).toContain("!text-[var(--fg-secondary)]");
    expect(styles.operationStatus_success).toContain("!text-[var(--fg-tertiary)]");
    expect(styles.operationStatus_success).not.toContain("state-success");
  });
  it("does not let top-edge history loading rewrite cached response expansion defaults", () => {
    expect(conversationTimelineFollowSource).toContain("function revealEarlierTimelineMessages()");
    expect(conversationTimelineFollowSource).toContain("preserveCurrentExpansionDefaults();");
    expect(conversationViewSource).toContain("preserveCurrentExpansionDefaults,");
    expect(conversationProcessExpansionSource).toContain("function preserveCurrentExpansionDefaults()");
    expect(conversationViewSource).toContain("resetSessionExpansion();");
    expect(conversationTimelineRowsSource).toContain("const responseExpanded = getExpansionState(message.id, \"response\", defaultResponseExpanded)");
    expect(conversationViewSource).not.toContain("defaultExpansionRef.current = {};\n    responseSegmentCacheRef.current.clear();\n    markdownBlockCacheRef.current.clear();\n    setSectionExpansion({});\n  }, [sessionId, visibleMessageLimit]");
    expect(conversationProcessExpansionSource).not.toContain("}, [sessionId, visibleMessageLimit]");
  });

  it("freezes process and timeline expansion defaults before top-edge history loading", () => {
    expect(conversationProcessExpansionSource).toContain('from "./conversationExpansionDefaults"');
    expect(conversationProcessExpansionSource).toContain("preserveConversationExpansionDefaults({");
    expect(conversationProcessExpansionSource).toContain("timelineItemsByMessageId: agentTimelineItemsByMessageId");
    expect(conversationProcessExpansionSource).toContain("operationGroupsByMessageId: agentOperationGroupsByMessageId");
    expect(conversationViewSource).not.toMatch(/function preserveCurrentExpansionDefaults\(\)[\s\S]*?setDefault\(\"response\"[\s\S]*?}\n  }/);
    expect(conversationProcessExpansionSource).not.toMatch(/function preserveCurrentExpansionDefaults\(\)[\s\S]*?setDefault\(\"response\"[\s\S]*?}\n  }/);
  });

  it("keeps active streaming scroll signals on a small streaming-only tail", () => {
    expect(conversationViewSource).toContain("projectAgentMessageTimelineMessages({ timelineMessages, activeTurnMessage, companionMode })");
    expect(conversationViewSource).toContain("const streamingTimelineMessages = activeAgentMessageTimelineProjection.streamingMessages");
    expect(conversationViewSource).toContain("buildStreamingTimelineScrollSignal(streamingTimelineMessages, agentRenderStatesByMessageId, {");
    expect(conversationViewSource).toContain("includeMentalSignals: showMentalSnapshots");
    expect(conversationViewSource).not.toContain("activeTimelineMessages.filter((message) => message.streaming)");
    expect(conversationViewSource).not.toContain("activeTimelineSignalMessages");
  });

  it("derives process scroll and latest tool summaries from AgentMessage render state", () => {
    expect(conversationViewSource).toContain("from \"./conversationTimelineScrollSignals\"");
    expect(conversationViewSource).toContain("buildTimelineScrollSignal(timelineMessages, agentRenderStatesByMessageId, {");
    expect(conversationViewSource).toContain("buildStreamingTimelineScrollSignal(streamingTimelineMessages, agentRenderStatesByMessageId, {");
    expect(conversationViewSource).toContain("renderState.toolCalls");
    expect(conversationViewSource).not.toContain("renderState.processSignal");
    expect(conversationViewSource).not.toContain("renderState.processSignalWithoutMental");
    expect(conversationViewSource).not.toContain("timelineSignalMessages");
    expect(conversationViewSource).not.toContain("mentalSnapshot: undefined");
    expect(conversationViewSource).not.toContain("message.thought?.length");
    expect(conversationViewSource).not.toContain("const mentalSnapshot = message.mentalSnapshot");
    expect(conversationViewSource).not.toContain("const toolSignal = (message.toolCalls ?? [])");
    expect(conversationViewSource).not.toContain(".find((message) => !isTurnErrorMessage(message) && (message.toolCalls?.length ?? 0) > 0)?.toolCalls");
  });

  it("auto-loads earlier messages from top-edge or pinned timeline state instead of a manual gate", () => {
    expect(conversationTimelineFollowSource).toContain("function revealEarlierTimelineMessages()");
    expect(conversationTimelineFollowSource).toContain("shouldLoadEarlierConversationMessages({");
    expect(conversationViewSource).toContain("const hiddenHistorySignalCount = hiddenRenderedMessageCount + (hasEarlierMessages ? 1 : 0)");
    expect(conversationTimelineFollowSource).toContain("hiddenMessageCount: hiddenHistorySignalCount");
    expect(conversationTimelineFollowSource).toContain("onLoadEarlierMessages()");
    expect(conversationTimelineFollowSource).toContain("scrollHeight: timeline.scrollHeight");
    expect(conversationTimelineFollowSource).toContain("clientHeight: timeline.clientHeight");
    expect(conversationTimelineFollowSource).toContain("handleScroll");
    expect(conversationTimelineFollowSource).toContain("revealEarlierTimelineMessages()");
    expect(conversationViewSource).toContain("captureTimelineRowKeyAnchor(timelineRef.current)");
    expect(conversationTimelineFollowSource).toContain("restoreTimelineRowKeyAnchor(timeline, pending.anchor)");
    expect(conversationViewSource).not.toContain("function showEarlierMessages()");
    expect(conversationViewSource).not.toContain("onClick={showEarlierMessages}");
    expect(conversationViewSource).not.toContain("setAllMessagesVisible(true)");
  });

  it("coalesces canonical and streaming timeline scroll requests into one frame", () => {
    expect(conversationTimelineFollowSource).toContain("function scheduleTimelineScrollToBottom()");
    expect(conversationTimelineFollowSource).toContain("scheduleTimelineScrollToBottom();");
    expect(conversationViewSource).not.toContain(
      "if (autoScrollToLatest && followLatestRef.current) {\n      scrollTimelineToBottom(timeline);",
    );
  });

  it("can render the opt-in compact workbench density", () => {
    const html = renderConversation([], { density: "compact" });

    expect(html).toContain("surfaceCompact");
  });

  it("keeps execution tool-call content borderless", () => {
    expect(styles.executionTraceGroup).toContain("border-0");
    expect(styles.reActOperationSummary).toContain("border-0");
    expect(styles.reActOperationSummary).toContain("inline-grid");
    expect(styles.reActOperationSummary).toContain("w-fit");
    expect(styles.reActOperationSummary).not.toContain("minmax(0,1fr)");
    expect(styles.reActResultItem).toContain("border-0");
    expect(styles.reActResultItem).toContain("bg-transparent");
    expect(styles.reActOperationGroup).toContain("border-l-0");
    expect(styles.reActThoughtText).toContain("border-l-0");
    expect(styles.reActThoughtText).toContain("bg-transparent");
    expect(styles.operationDetails).toContain("border-0");
    expect(styles.operationDetailRow).toContain("bg-transparent");
    expect(styles.operationDetailRow).not.toContain("rounded-[var(--radius-control)]");
    expect(styles.operationDetailValue).not.toContain("border-l");
    expect(styles.operationDetailValue).toContain("bg-transparent");
    expect(styles.operationDetailValue).toContain("font-mono");
    expect(styles.operationItem).toContain("w-[min(100%,72ch)]");
    expect(styles.operationItem).toContain("grid-cols-[22px_minmax(0,1fr)_auto_auto_16px]");
    expect(styles.timelineThoughtText).toContain("border-0");
    expect(styles.timelineThoughtText).toContain("bg-transparent");
    expect(styles.reActResultToggle).toContain("border-0");
  });

  it("keeps ReAct tool rows as line items instead of nested white cards", () => {
    const lineItemStyles = [
      styles.reActToolList,
      styles.reActToolItem,
      styles.reActToolLine,
      styles.reActToolSummary,
      styles.reActToolStatus,
      styles.reActToolDetailToggle,
    ].join(" ");

    expect(styles.reActToolLine).toContain("grid-cols-[minmax(9rem,auto)_minmax(0,1fr)_auto_auto]");
    expect(styles.reActToolList).toContain("gap-0");
    expect(styles.reActToolItem).toContain("border-0");
    expect(styles.reActToolItem).toContain("bg-transparent");
    expect(styles.reActToolLine).toContain("border-0");
    expect(styles.reActToolLine).toContain("bg-transparent");
    expect(styles.reActToolSummary).toContain("border-0");
    expect(styles.reActToolSummary).toContain("bg-transparent");
    expect(styles.reActToolStatus).toContain("border-0");
    expect(styles.reActToolStatus).toContain("bg-transparent");
    expect(styles.reActToolDetailToggle).toContain("border-0");
    expect(styles.reActToolDetailToggle).toContain("bg-transparent");
    expect(lineItemStyles).not.toContain("bg-[var(--vui-surface-glass)]");
    expect(lineItemStyles).not.toMatch(/bg-vui-surface-row|bg-\[var\(--vui-surface-row\)\]/);
    expect(lineItemStyles).not.toContain("shadow-[var(--vui-shadow-hairline)]");
  });

  it("keeps streamed execution rows readable without forcing a wide reading measure", () => {
    expect(conversationViewStylesSource).not.toMatch(/font-size:\s*0\.(?:[0-6]\d?|7(?:0|1)?)rem/);
    expect(styles.operationItem).not.toContain("w-fit");
    expect(styles.operationItem).not.toContain("max-content");
    expect(styles.operationItemTool).not.toContain("max-content");
    expect(styles.operationText).toContain("max-w-full");
    expect(styles.messageBody).toContain("whitespace-pre-wrap");
    expect(styles.messageBody).toContain("[overflow-wrap:anywhere]");
    expect(styles.messageBody).toContain("max-w-full");
    expect(styles.markdownBody).toContain("max-w-full");
    expect(styles.responseSegment_answer).toContain("[&_.markdownBody]:max-w-[min(100%,128ch)]");
    expect(styles.assistantTurn).toContain("[&_.turnContent]:w-full");
    expect(styles.agentInboxTurn).toContain("[&_.turnContent]:w-full");
    expect(styles.groupTranscriptTurn).toContain("[&_.turnContent]:w-full");
    expect(styles.timelineAssistantTextCell).toContain("max-w-[760px]");
    expect(styles.codexTranscriptSurface).toContain("w-full");
    expect(styles.codexTranscriptSurface).toContain("max-w-full");
    expect(styles.codexTranscriptCellSummary).toContain("max-w-full");
    expect(styles.messageBody).not.toContain("max-w-[min(100%,128ch)]");
  });

  it("keeps off-screen code blocks cheap with content-visibility", () => {
    // zai-org/ZCode code-block treatment (Apache-2.0): skip off-screen
    // code-block paint while keeping a stable intrinsic size so virtualized
    // row measurement does not thrash.
    expect(styles.responseSegmentPre).toContain("[content-visibility:auto]");
    expect(styles.responseSegmentPre).toContain("[contain-intrinsic-size:auto_200px]");
    expect(conversationStreamingResponseContentStyles.responseSegmentPre).toContain(
      "[content-visibility:auto]",
    );
    expect(conversationStreamingResponseContentStyles.responseSegmentPre).toContain(
      "[contain-intrinsic-size:auto_200px]",
    );
  });

  it("spaces each virtual row by its own text instead of a shared 120px slot", () => {
    expect(styles.timelineVirtualRow).not.toContain("content-visibility");
    expect(styles.timelineVirtualRow).not.toContain("contain-intrinsic-size");
    const longText = "会话正文 ".repeat(80);
    const html = renderConversation([
      {
        id: "message-user-a",
        role: "user",
        content: longText,
        timestamp: "2026-05-22T00:00:00Z",
      },
      {
        id: "message-user-b",
        role: "user",
        content: longText,
        timestamp: "2026-05-22T00:01:00Z",
      },
    ]);
    const rows = html.match(/data-conversation-virtual-row="[^"]+"/g) ?? [];
    expect(rows).toHaveLength(2);
    expect(html).toContain(styles.timelineVirtualRow);
    expect(html).not.toContain("contain-intrinsic-size:auto_120px");
  });

  it("reveals per-message action buttons on hover while keeping them reachable", () => {
    // zai-org/ZCode ConversationRowView treatment (Apache-2.0): opacity
    // transition + group-hover reveal, focus-within for keyboard reachability,
    // and always-visible on touch (hover:none) with reduced-motion safety.
    for (const hoverClass of [styles.turnHoverActions, styles.turnErrorActionsHover]) {
      expect(hoverClass).toContain("opacity-0");
      expect(hoverClass).toContain("group-hover:opacity-100");
      expect(hoverClass).toContain("focus-within:opacity-100");
      expect(hoverClass).toContain("[@media(hover:none)]:opacity-100");
      expect(hoverClass).toContain("transition-opacity");
      expect(hoverClass).toContain("motion-reduce:transition-none");
    }
    // The hover reveal needs a group anchor on the row container.
    expect(conversationTimelineRowsSource).toContain('// Hover-reveal anchor: per-message action buttons fade in only');
    const turnClassNameStart = conversationTimelineRowsSource.indexOf("const turnClassName = [");
    const turnClassNameBlock = conversationTimelineRowsSource.slice(
      turnClassNameStart,
      conversationTimelineRowsSource.indexOf('].filter(Boolean).join(" ");', turnClassNameStart),
    );
    expect(turnClassNameBlock).toContain('"group",');
    expect(turnClassNameBlock.indexOf("// Hover-reveal anchor")).toBeGreaterThan(-1);
    // The meta action buttons (version switch, copy, fork, regenerate, edit)
    // stay in the DOM inside one hover-reveal container; the timestamp stays
    // outside it.
    const metaActionsBlock = conversationTimelineRowsSource.slice(
      conversationTimelineRowsSource.indexOf("metaActions={"),
      conversationTimelineRowsSource.indexOf("}</span>\n                  </>\n                }"),
    );
    expect(metaActionsBlock).toContain('data-conversation-hover-actions="1"');
    expect(metaActionsBlock).toContain('aria-label={t("copyAnswer")}');
    expect(metaActionsBlock).toContain('aria-label={t("addToDataset")}');
    expect(metaActionsBlock).toContain('aria-label={t("excludeFromDataset")}');
    expect(metaActionsBlock).toContain('aria-label={t("forkSessionFromMessage")}');
    expect(metaActionsBlock).toContain('aria-label={regeneratePending ? t("regeneratePending") : t("regenerateAnswer")}');
    expect(metaActionsBlock).toContain('aria-label={editUserMessageLabel ?? t("editMessage")}');
    expect(metaActionsBlock).toContain('aria-label={t("switchBranchVersionPrevious")}');
    // Curation buttons share the copy gate and mark the decided side active.
    expect(metaActionsBlock).toContain("messageCurationDecision === \"include\"");
    expect(metaActionsBlock).toContain("messageCurationDecision === \"exclude\"");
    expect(metaActionsBlock).toContain("styles.turnIconButtonActive");
    // Editing keeps the (active) edit affordance visible without hover.
    expect(metaActionsBlock).toContain("isEditingMessage ? styles.turnHoverActionsVisible : styles.turnHoverActions");
    // The failed-turn retry uses the hover-reveal variant too.
    expect(conversationTimelineRowsSource).toContain("className={styles.turnErrorActionsHover}");
  });

  it("keeps message actions in the DOM inside the hover container when rendered", () => {
    const html = renderConversation([
      {
        id: "message-assistant-1",
        role: "assistant",
        content: "答案正文",
        timestamp: "2026-05-22T00:01:00Z",
        turnId: "turn-1",
        status: "completed",
        nodeId: "node-assistant-1",
        turnItems: [
          {
            id: "message-assistant-1-item-answer",
            itemId: "message-assistant-1-item-answer",
            sessionId: "session-1",
            turnId: "turn-1",
            version: 3,
            revision: 1,
            sequence: 1,
            type: "agent_message",
            phase: "final_answer",
            text: "答案正文",
            status: "completed",
            terminal: true,
          },
        ],
      },
    ] as unknown as ConversationMessage[]);
    expect(html).toContain('data-conversation-hover-actions="1"');
    expect(html).toContain("lucide-copy");
    // Settled assistant answers carry the SFT curation pair next to copy.
    expect(html).toContain("lucide-list-plus");
    expect(html).toContain("lucide-circle-minus");
  });

  it("surfaces curation results as a persistent dismissible notice under the turn", () => {
    expect(conversationTimelineRowsSource).toContain("data-conversation-curation-feedback");
    expect(conversationTimelineRowsSource).toContain("dismissCurationFeedback(message.id)");
    // The 3-second auto-dismiss (and its hover-only title delivery) is gone:
    // excerpt summaries and conflict guidance must outlive a hover.
    expect(conversationViewSource).not.toContain("curationFeedbackTimerRef");
    expect(conversationViewSource).toContain("dismissCurationFeedback");
    expect(curationSource).toContain("result.summary");
    expect(curationSource).not.toContain("curationFeedbackTimerRef");
  });

  it("shows the measured token usage on settled turns and stays quiet without wire facts", () => {
    const answerItem = {
      id: "message-assistant-usage-item-answer",
      itemId: "message-assistant-usage-item-answer",
      sessionId: "session-1",
      turnId: "turn-1",
      version: 3,
      revision: 1,
      sequence: 1,
      type: "agent_message",
      phase: "final_answer",
      text: "答案正文",
      status: "completed",
      terminal: true,
    };
    const withUsage = renderConversation([
      {
        id: "message-assistant-usage",
        role: "assistant",
        content: "答案正文",
        timestamp: "2026-05-22T00:01:00Z",
        turnId: "turn-1",
        status: "completed",
        turnItems: [answerItem],
        usageStats: {
          inputTokens: 12_400,
          completionTokens: 860,
          totalTokens: 13_260,
          cachedInputTokens: 8_000,
          elapsedMs: 4_200,
          tokensPerSecond: 204.8,
        },
      },
    ] as unknown as ConversationMessage[]);
    expect(withUsage).toContain('data-conversation-turn-usage="1"');
    expect(withUsage).toContain("tokens");
    expect(withUsage).toContain("输入");
    expect(withUsage).toContain("输出");
    expect(withUsage).toContain("缓存");
    expect(withUsage).toContain("205 tok/s");

    const withoutUsage = renderConversation([
      {
        id: "message-assistant-no-usage",
        role: "assistant",
        content: "答案正文",
        timestamp: "2026-05-22T00:01:00Z",
        turnId: "turn-1",
        status: "completed",
        turnItems: [answerItem],
      },
    ] as unknown as ConversationMessage[]);
    expect(withoutUsage).not.toContain('data-conversation-turn-usage="1"');
  });
  it("renders composer session reference chips", () => {
    const html = renderConversation([], {
      composerReferences: [
        {
          referenceId: "session:ref-1",
          kind: "session",
          sessionId: "ref-1",
          title: "顾云舒上下文",
          agentDisplayName: "顾云舒",
        },
      ],
    });

    expect(html).toContain("顾云舒上下文");
    expect(html).toContain("顾云舒");
    expect(html).toContain('aria-label="待发送引用"');
    expect(html).toContain('role="list"');
    expect(html).toContain('role="listitem"');
  });

  it("connects slash command suggestions to the composer textarea", () => {
    const html = renderConversation([], {
      composerValue: "/",
      slashCommandSuggestions: [
        {
          directoryName: "ccdawn-brt",
          name: "BRT",
          command: "/brt",
          description: "Intent routing",
        },
      ],
    });

    expect(html).toContain('role="listbox"');
    expect(html).toContain('id="conversation-session-1-slash-suggestions"');
    expect(html).toContain('aria-controls="conversation-session-1-slash-suggestions"');
    expect(html).toContain('aria-expanded="true"');
    expect(html).toContain('aria-autocomplete="list"');
    expect(html).toContain('id="conversation-session-1-slash-suggestions-option-0"');
    expect(html).toContain('role="option"');
  });

  it("splits the slash panel into labeled Commands/Skills sections and flags catalog health", () => {
    const html = renderConversation([], {
      composerValue: "/",
      onOpenComposerContextDetail: () => undefined,
      slashCommandSuggestions: [
        {
          directoryName: "ccdawn-brt",
          name: "BRT",
          command: "/brt",
          description: "Intent routing",
        },
      ],
    });

    // Two labeled sections; option ids stay flat (0 = commands entry).
    expect(html).toContain('data-slash-section="commands"');
    expect(html).toContain('data-slash-section="skills"');
    expect(html).toContain('aria-label="指令"');
    expect(html).toContain('aria-label="技能"');
    expect(html).toContain('id="conversation-session-1-slash-suggestions-option-0"');
    expect(html).toContain('id="conversation-session-1-slash-suggestions-option-1"');
    // Healthy catalog with skills present: no catalog notice line.
    expect(html).not.toContain('data-slash-catalog-state');

    // Ready + empty catalog: the panel opens only when builtin commands exist,
    // and then the skills section's absence is stated instead of silent.
    const emptyHtml = renderConversation([], {
      composerValue: "/",
      onOpenComposerContextDetail: () => undefined,
      slashCommandSuggestions: [],
      slashSkillsCatalogState: "ready",
    });
    expect(emptyHtml).toContain('data-slash-section="commands"');
    expect(emptyHtml).toContain('data-slash-catalog-state="empty"');
    expect(emptyHtml).toContain("暂无可用技能");

    const loadingHtml = renderConversation([], {
      composerValue: "/",
      slashCommandSuggestions: [],
      slashSkillsCatalogState: "loading",
    });
    expect(loadingHtml).toContain('data-slash-catalog-state="loading"');
    expect(loadingHtml).toContain("技能目录加载中");

    const errorHtml = renderConversation([], {
      composerValue: "/",
      slashCommandSuggestions: [],
      slashSkillsCatalogState: "error",
    });
    expect(errorHtml).toContain('data-slash-catalog-state="error"');
    expect(errorHtml).toContain("技能目录加载失败");
  });

  it("keeps the configured user identity accessible with an external avatar rail", () => {
    const html = renderConversation(
      [
        {
          id: "message-user",
          role: "user",
          content: "Use my profile",
          timestamp: "2026-05-22T00:00:00Z",
        },
      ],
      { userAvatarPreset: "codex", userDisplayName: "Vibe Owner", composerVariant: "codex" },
    );

    expect(html).toContain(">C</div>");
    expect(html).toContain('data-conversation-identity="minimal"');
    expect(html).toContain("Vibe Owner");
    expect(html).toContain('data-conversation-avatar="true"');
    expect(styles.turnAvatar).toContain("ring-[var(--vui-border-strong)]");
    expect(styles.turnAvatar).toContain("text-[var(--fg-primary)]");
  });it("renders agent inbox turns with the resolved source agent avatar", () => {
    const html = renderConversation(
      [
        {
          id: "agent-inbox",
          role: "user",
          content: "[Agent 私信]\n来源 Agent: A011 · 夏予安\n\n消息内容:\n请从组织设计角度回复。",
          timestamp: "2026-05-29T14:13:33Z",
          metadata: {
            kind: "agent_inbox_message",
            sourceAgentCode: "A011",
            sourceAgentName: "夏予安",
          },
        },
      ],
      {
        resolveTurnAvatar: (message) => {
          if (!isAgentInboxMessage(message)) {
            return undefined;
          }
          return {
            imageUrl: "/api/agents/avatar-image/11-white-guardian.png",
            fallback: "11",
          };
        },
      },
    );

    expect(html).toContain('src="/api/agents/avatar-image/11-white-guardian.png"');
    expect(html).toContain("Agent 私信 · A011 · 夏予安");
  });

  it("renders Agent inbox messages as inbound private messages instead of operator turns", () => {
    const html = renderConversation(
      [
        {
          id: "agent-inbox",
          role: "user",
          content: "[Agent 私信]\n来源 Agent: A011 · 夏予安\n\n消息内容:\n请从组织设计角度回复。",
          timestamp: "2026-05-29T14:13:33Z",
          metadata: {
            kind: "agent_inbox_message",
            sourceAgentCode: "A011",
            sourceAgentName: "夏予安",
          },
        },
      ],
      { userAvatarPreset: "codex", userDisplayName: "Vibe Owner" },
    );

    expect(html).toContain("agentInboxTurn");
    expect(html).toContain("Agent 私信 · A011 · 夏予安");
    expect(html).toContain("私信内容");
    expect(html).toContain('aria-expanded="false"');
    expect(html).toContain("请从组织设计角度回复");
    expect(html).not.toContain("Vibe Owner");
    expect(html).not.toContain("aria-label=\"Edit and resend\"");
    expect(html).not.toContain("消息内容:");
  });

  it("renders research organization intent and wake chips on Agent inbox messages", () => {
    const html = renderConversation(
      [
        {
          id: "research-org-inbox",
          role: "user",
          content: "[Agent 私信]\n来源 Agent: A014 · 能力管家\n\n消息内容:\n权限审查已完成。",
          timestamp: "2026-05-30T14:13:33Z",
          metadata: {
            kind: "agent_inbox_message",
            inboxKind: "research_org_report",
            sourceAgentCode: "A014",
            sourceAgentName: "能力管家",
            researchOrgIntent: "status_report",
            researchOrgMessageType: "report",
            researchOrgDeliveryMode: "private",
            wakeStatus: "not_requested",
          },
        },
      ],
      { userAvatarPreset: "codex", userDisplayName: "Vibe Owner" },
    );

    expect(html).toContain("科研组织消息标签");
    expect(html).toContain("intent: status report");
    expect(html).toContain("type: report");
    expect(html).toContain("delivery: private");
    expect(html).toContain("wake: not requested");
    expect(html).toContain("Agent 私信 · A014 · 能力管家");
  });it("keeps command group expansion state scoped to the parent message during history reveal", () => {
    expect(conversationTimelineItemsSource).toContain("renderCommandGroupTimelineItem(message, item, rowIdentity, isActiveTimelineItem)");
    expect(conversationTimelineItemsSource).toContain("const expanded = getExpansionState(message.id, item.id, false)");
    expect(conversationTimelineItemsSource).toContain("onClick={() => toggleSection(message.id, item.id, false)}");
    expect(conversationTimelineItemsSource).not.toContain("const expanded = getExpansionState(item.id, \"details\", false)");
    expect(conversationTimelineItemsSource).not.toContain("onClick={() => toggleSection(item.id, \"details\", false)}");
  });

  it("applies per-operation status tones inside expanded command packages", () => {
    expect(conversationTimelineItemsSource).toContain("item.operations.map((operation) => {");
    expect(conversationTimelineItemsSource).toContain("styles[`operationIcon_${operationStatusToneClassName(operation)}` as keyof typeof styles]");
    expect(conversationTimelineItemsSource).toContain("styles[`operationText_${statusTone}`");
    expect(conversationTimelineItemsSource).toContain("styles[`operationStatus_${statusTone}`");
    expect(styles.operationText_success).toContain("!text-[var(--fg-secondary)]");
    expect(styles.operationText_failed).toContain("!text-[var(--state-error)]");
    expect(styles.operationText_warning).toContain("!text-[var(--state-warning)]");
  });it("preserves configured avatars on legacy conversation surfaces", () => {
    const html = renderConversation(
      [
        {
          id: "message-user",
          role: "user",
          content: "Use my local avatar",
          timestamp: "2026-05-22T00:00:00Z",
        },
      ],
      {
        userAvatarPreset: "codex",
        userAvatarImageUrl: "/api/config/avatar-image/avatar-test.png",
        userDisplayName: "Vibe Owner",
      },
    );

    expect(html).toContain('src="/api/config/avatar-image/avatar-test.png"');
    expect(html).toContain('data-conversation-identity="speaker"');
    expect(html).toContain("Use my local avatar");
    expect(html).not.toContain(">C</div>");
  });
  it("uses one queue control while a running draft is queued", () => {
    const html = renderConversation([], { composerValue: "下一句先写在这里", composerActionMode: "stop", onSafeGuidance: () => undefined, onInterruptGuidance: () => undefined });
    expect(html).toContain('data-composer-action="queue"');
    expect(html.match(/data-testid="composer-primary-action"/g)).toHaveLength(1);
    expect(html).not.toContain('data-testid="composer-interrupt-guidance"');
    expect(html).not.toContain("composerEditSubmitButton");
    expect(html).not.toContain('data-composer-action="stop"');
  });

  it("shows one pending control while interrupt guidance is in flight", () => {
    const html = renderConversation([], { composerValue: "换成先查依赖再动手", composerActionMode: "stop", onInterruptGuidance: () => undefined, composerInterruptGuidancePending: true, interruptGuidancePendingLabel: "正在打断引导" });
    expect(html).toContain("正在打断引导");
    expect(html.match(/data-testid="composer-primary-action"/g)).toHaveLength(1);
    expect(html).toContain('aria-busy="true"');
  });

  it("keeps a running empty composer on stop even when followups are queued", () => {
    const html = renderConversation([], { composerValue: "", composerActionMode: "stop", onSafeGuidance: () => undefined, composerPlaceholder: "输入将排队，本轮结束后自动发送", followupQueue: [{ id: "q-1", text: "先不要改测试，只汇报改了哪些文件。" }] });
    expect(html).toContain("先不要改测试，只汇报改了哪些文件。");
    expect(html).toContain("followupQueueTray");
    expect(html).toContain('data-composer-action="stop"');
    expect(html.match(/data-testid="composer-primary-action"/g)).toHaveLength(1);
    expect(html).toContain("输入将排队，本轮结束后自动发送");
    expect(html).not.toContain("补充消息以引导当前任务");
  });

  it("renders edit controls for every user message on the active path", () => {
    const html = renderConversation([
      {
        id: "message-user-1",
        role: "user",
        content: "First prompt",
        timestamp: "2026-05-22T00:00:00Z",
      },
      {
        id: "message-assistant-1",
        role: "assistant",
        content: "First answer",
        timestamp: "2026-05-22T00:01:00Z",
      },
      {
        id: "message-user-2",
        role: "user",
        content: "Second prompt",
        timestamp: "2026-05-22T00:02:00Z",
      },
    ]);

    expect(html.match(/aria-label="Edit and resend"/g)?.length).toBe(2);
    expect(html).toContain("Second prompt");
    expect(html).toContain("First prompt");
  });

  it("renders message version chevrons for a branch with siblings", () => {
    const html = renderConversation(
      [
        {
          id: "message-user-2",
          role: "user",
          content: "Second prompt",
          timestamp: "2026-05-22T00:02:00Z",
          nodeId: "node-user-2",
          branch: {
            branchId: "branch-b",
            parentNodeId: "node-root",
            siblingCount: 2,
            siblingIndex: 2,
            siblingNodeIds: ["node-user-1", "node-user-2"],
            active: true,
          },
        },
      ],
      { onSwitchMessageVersion: () => undefined },
    );

    expect(html).toContain('aria-label="上一版本"');
    expect(html).toContain('aria-label="下一版本"');
    expect(html).toContain(">2/2</span>");
  });

  it("hides message version chevrons for a single-version message", () => {
    const html = renderConversation(
      [
        {
          id: "message-user-1",
          role: "user",
          content: "Only prompt",
          timestamp: "2026-05-22T00:00:00Z",
          nodeId: "node-user-1",
          branch: {
            branchId: "main",
            parentNodeId: "",
            siblingCount: 1,
            siblingIndex: 1,
            siblingNodeIds: ["node-user-1"],
            active: true,
          },
        },
      ],
      { onSwitchMessageVersion: () => undefined },
    );

    expect(html).not.toContain('aria-label="上一版本"');
  });

  it("renders the fork-session entry for journal-backed messages when the route provides the handler", () => {
    const html = renderConversation(
      [
        {
          id: "message-user-1",
          role: "user",
          content: "First prompt",
          timestamp: "2026-05-22T00:00:00Z",
          nodeId: "node-user-1",
        },
      ],
      { onForkSessionFromNode: () => undefined },
    );

    expect(html).toContain('aria-label="从此轮分叉新会话"');
  });

  it("hides the fork-session entry without a route handler or journal node id", () => {
    const withNodeButNoHandler = renderConversation([
      {
        id: "message-user-1",
        role: "user",
        content: "First prompt",
        timestamp: "2026-05-22T00:00:00Z",
        nodeId: "node-user-1",
      },
    ]);
    expect(withNodeButNoHandler).not.toContain('aria-label="从此轮分叉新会话"');

    const withHandlerButNoNode = renderConversation(
      [
        {
          id: "message-user-1",
          role: "user",
          content: "First prompt",
          timestamp: "2026-05-22T00:00:00Z",
        },
      ],
      { onForkSessionFromNode: () => undefined },
    );
    expect(withHandlerButNoNode).not.toContain('aria-label="从此轮分叉新会话"');
  });

  it.each(["user_guidance", "user_interrupt_guidance"])("renders received %s without an edit control", (kind) => {
    const html = renderConversation([
      {
        id: "message-user-1",
        role: "user",
        content: "First prompt",
        timestamp: "2026-05-22T00:00:00Z",
      },
      {
        id: "message-assistant-1",
        role: "assistant",
        content: "First answer",
        timestamp: "2026-05-22T00:01:00Z",
      },
      {
        id: "message-steer-1",
        role: "user",
        content: "这一轮先不要改代码，只汇报。",
        timestamp: "2026-05-22T00:01:30Z",
        metadata: { kind, source: "steer" },
      },
    ]);

    expect(html).toContain("这一轮先不要改代码，只汇报。");
    expect(html).not.toContain("data-conversation-guidance-status");
    expect(html).toContain("已接收");
    expect(html).not.toContain("已执行");
    expect(html.match(/aria-label="Edit and resend"/g)?.length).toBe(1);
  });

  it.each([
    ["pending", undefined],
    ["drained", 30],
    ["unconfirmed", undefined],
  ])("shows the durable guidance state %s next to the insertion", (state, consumed) => {
    const html = renderConversation([{
      id: "guide-state", role: "user", content: "检查并行操作",
      timestamp: "2026-10-22T05:28:00Z",
      metadata: {
        kind: "user_guidance", turnId: "turn-state", guidanceState: state,
        guidanceSequence: 20, guidanceConsumedSequence: consumed,
      },
    }]);
    expect(html).toContain("检查并行操作");
    expect(html).toContain(state === "pending" ? "等待纳入" : state === "drained" ? "已纳入" : "未确认接收");
    expect(html).not.toContain("已接收");
    expect(html).not.toContain("已执行");
  });

  it("renders completed work around guidance in the same order as the turn items", () => {
    const html = renderConversation([
      {
        id: "ordered-answer", role: "assistant", turnId: "ordered-turn", status: "completed",
        timestamp: "2026-10-22T05:30:00Z",
        ...{ turnState: "completed", turnActiveMs: 90000 },
        turnItems: [
          { version: 3, id: "before", itemId: "before", type: "agent_message", sessionId: "ordered-session", turnId: "ordered-turn", channel: "commentary", text: "ORDER_BEFORE_GUIDE", status: "completed", revision: 1, sequence: 10, terminal: true },
          { version: 3, id: "after", itemId: "after", type: "agent_message", sessionId: "ordered-session", turnId: "ordered-turn", channel: "answer", phase: "final_answer", text: "ORDER_AFTER_GUIDE", status: "completed", revision: 1, sequence: 40, terminal: true },
        ],
      },
      {
        id: "ordered-guide", role: "user", content: "ORDER_GUIDANCE_INPUT",
        timestamp: "2026-10-22T05:28:00Z",
        metadata: { kind: "user_guidance", turnId: "ordered-turn", guidanceEventId: "ordered-guide", guidanceSequence: 20, guidanceConsumedSequence: 30, guidanceState: "drained" },
      },
    ]);
    expect(html.indexOf("ORDER_BEFORE_GUIDE")).toBeGreaterThan(-1);
    expect(html.indexOf("ORDER_BEFORE_GUIDE")).toBeLessThan(html.indexOf("ORDER_GUIDANCE_INPUT"));
    expect(html.indexOf("ORDER_GUIDANCE_INPUT")).toBeLessThan(html.indexOf("ORDER_AFTER_GUIDE"));
    expect(html).toContain("已纳入");
    expect(html.match(/data-codex-process-work-status="true"[^>]*>已工作/g)).toHaveLength(1);
  });

  it("renders user image attachments and composer image chips", () => {
    const userMessage: ConversationMessage = {
      id: "message-user",
      role: "user",
      content: "看看这张图",
      timestamp: "2026-05-22T00:00:00Z",
      attachments: [
        {
          artifactId: "user-image-test.png",
          filename: "sketch.png",
          url: "/api/sessions/session-1/artifacts/user-image-test.png",
          imageUrl: "/api/sessions/session-1/artifacts/user-image-test.png",
          downloadUrl: "/api/sessions/session-1/artifacts/user-image-test.png?download=1",
          contentType: "image/png",
          sizeBytes: 128,
          kind: "user_image",
          status: "ready",
        },
      ],
    };
    const html = renderConversation(
      [userMessage],
      {
        composerAttachments: [
          {
            id: "pending-image",
            filename: "pending.png",
            previewUrl: "blob:pending-image",
            sizeBytes: 256,
            contentType: "image/png",
          },
        ],
        onRemoveComposerAttachment: () => undefined,
      },
    );
    const contextHtml = renderToStaticMarkup(
      <AgentContextSectionsView
        sections={buildAgentMessageRenderState(conversationMessageToAgentMessage(userMessage)).contextSections}
        lang="zh"
      />,
    );

    expect(contextHtml).toContain('src="/api/sessions/session-1/artifacts/user-image-test.png"');
    expect(contextHtml).toContain("sketch.png");
    expect(html).toContain("pending.png");
    expect(html).toContain("blob:pending-image");
    expect(html).toContain("composerAttachmentThumb");
    expect(html).toContain("composerAttachmentName");
    expect(html).toContain("composerAttachmentMeta");
    expect(html).toContain("1 KB");
    expect(html).toContain('aria-label="预览附件 pending.png"');
    expect(html).toContain("composerAttachmentRemoveButton");
    expect(html).toContain('aria-label="待发送附件"');
    expect(html).toContain('role="list"');
    expect(html).toContain('role="listitem"');
    expect(conversationComposerSource).toContain("<X size={13} aria-hidden=\"true\" />");
  });

  it("renders pending document attachments as file badges without image previews", () => {
    const html = renderConversation([], {
      composerAttachments: [
        {
          id: "pending-doc",
          filename: "experiment.csv",
          previewUrl: "blob:pending-doc",
          sizeBytes: 4096,
          contentType: "text/csv",
          kind: "document",
        },
        {
          id: "pending-legacy-doc",
          filename: "notes.md",
          previewUrl: "blob:pending-legacy-doc",
          sizeBytes: 512,
          contentType: "",
        },
      ],
      onRemoveComposerAttachment: () => undefined,
    });
    expect(html).toContain("experiment.csv");
    expect(html).toContain("notes.md");
    expect(html).toContain("composerAttachmentFileBadge");
    expect(html).not.toContain("blob:pending-doc\" alt");
    expect(html).not.toContain("预览附件 notes.md");
    expect(html).toContain("aria-label=\"移除附件\"");
  });

  it("renders knowledge and file reference chips with kind labels", () => {
    const html = renderConversation([], {
      composerReferences: [
        {
          referenceId: "knowledge-base:kb-1",
          kind: "knowledge_base",
          knowledgeBaseId: "kb-1",
          title: "实验知识库",
        },
        {
          referenceId: "file:user-doc-1.csv",
          kind: "file",
          artifactId: "user-doc-1.csv",
          title: "run-01.csv",
        },
      ],
    });
    expect(html).toContain("实验知识库");
    expect(html).toContain("run-01.csv");
    expect(html).toContain("知识库引用");
    expect(html).toContain("文件引用");
    expect(html).toContain('aria-label="待发送引用"');
  });it("renders markdown in user messages with the same safe renderer", () => {
    const html = renderConversation([
      {
        id: "message-user",
        role: "user",
        content: [
          "### 我的目标",
          "",
          "- 修复显示",
          "- 保持安全",
        ].join("\n"),
        timestamp: "2026-05-22T00:00:00Z",
      },
    ]);

    expect(html).toContain("markdownHeading");
    expect(html).toContain(">我的目标</h4>");
    expect(html).toContain("<ul");
    expect(html).not.toContain("### 我的目标");
  });

  it("marks the active edit target and disables edit controls while busy", () => {
    const html = renderConversation(
      [
        {
          id: "message-user",
          role: "user",
          content: "Original prompt",
          timestamp: "2026-05-22T00:00:00Z",
        },
      ],
      {
        editingMessageId: "message-user",
        editUserMessageDisabled: true,
        composerValue: "Original prompt",
      },
    );

    expect(html).toContain('aria-pressed="true"');
    expect(html).toContain("编辑消息");
    // Inline edit: the row body is replaced by the editor, seeded with the
    // original text; pending submit disables the input and the rerun action.
    expect(html).toContain('data-conversation-inline-edit="1"');
    expect(html).toContain("Original prompt");
    expect(html).toContain("disabled");
    expect(html).toContain('data-conversation-inline-edit-input="1"');
  });

  it("swaps the edited row body for an inline editor and retires the composer edit bar", () => {
    const html = renderConversation(
      [
        {
          id: "message-user",
          role: "user",
          content: "继续",
          timestamp: "2026-05-22T00:00:00Z",
        },
      ],
      {
        showComposer: true,
        editingMessageId: "message-user",
        composerModeNotice: "正在编辑最新一条用户消息；发送后会替换这条消息并重跑后续对话。",
        composerModeTargetPreview: "继续",
        cancelComposerModeLabel: "取消编辑",
        composerValue: "继续",
        submitLabel: "保存并重跑",
        onCancelComposerMode: () => undefined,
      },
    );

    // The row carries the editor with the original text plus submit/cancel.
    expect(html).toContain('data-conversation-inline-edit="1"');
    expect(html).toContain("继续");
    expect(html).toContain("取消编辑");
    expect(html).toContain("composerEditSubmitButton");
    expect(html).toMatch(/data-slot="vui-button-label"[^>]*>保存并重跑</);
    // The composer bottom edit bar path is gone; the composer field steps
    // aside while editing instead of hosting a second editor.
    expect(html).not.toContain("composerEditModeBar");
    expect(html).not.toContain("composerEditModeLabel");
    expect(html).not.toContain("composerEditModeCancel");
    expect(html).not.toContain('aria-label="发送消息"');
    expect(html).not.toContain("composerRoundButtonPrimary");
  });

  it("shows original attachments and references as read-only chips inside the inline editor", () => {
    const html = renderConversation(
      [
        {
          id: "message-user",
          role: "user",
          content: "看看这两份材料",
          timestamp: "2026-05-22T00:00:00Z",
          attachments: [
            {
              artifactId: "artifact-1",
              filename: "run-01.csv",
              url: "/files/run-01.csv",
              imageUrl: "",
              downloadUrl: "/files/run-01.csv",
              contentType: "text/csv",
              sizeBytes: 12,
              kind: "user_document",
              status: "ready",
            },
            {
              artifactId: "artifact-2",
              filename: "sketch.png",
              url: "/files/sketch.png",
              imageUrl: "/files/sketch.png",
              downloadUrl: "/files/sketch.png",
              contentType: "image/png",
              sizeBytes: 20,
              kind: "user_image",
              status: "ready",
            },
          ],
          references: [
            {
              referenceId: "session:ref-1",
              kind: "session",
              sessionId: "ref-1",
              title: "顾云舒上下文",
            },
          ],
        },
      ],
      {
        editingMessageId: "message-user",
        composerValue: "看看这两份材料",
      },
    );

    expect(html).toContain('data-inline-edit-attachments="2"');
    expect(html).toContain('data-inline-edit-references="1"');
    expect(html).toContain("run-01.csv");
    expect(html).toContain("sketch.png");
    expect(html).toContain("顾云舒上下文");
    // Read-only: no remove affordance inside the editor chips.
    expect(html).not.toContain("移除");
  });
  it("does not render the mental-model option in the composer", () => {
    const html = renderConversation([]);

    expect(html).not.toContain("下轮启用心智模型");
    expect(html).not.toContain("发送选项");
  });it("renders current turn error provider diagnostics with HTTP status", () => {
    const userMessage: ConversationMessage = {
      id: "message-user",
      role: "user",
      content: "检查这条失败",
      timestamp: "2026-05-22T00:00:00Z",
    };
    const html = renderConversation([userMessage], {
      turnError: {
        message: "模型服务上游暂时失败，本轮没有完成。",
        errorType: "provider_upstream_error",
        reasonCode: "upstream_unavailable",
        reasonSummary: "provider 上游服务不可用或网关失败",
        reasonDetail: "No available accounts: no available accounts",
        httpStatus: 503,
        provider: "anthropic",
        providerHost: "www.atpify.cn",
        providerErrorType: "api_error",
        providerErrorMessage: "No available accounts: no available accounts",
        model: "claude-opus-4-7",
        recoverable: true,
        timestamp: "2026-05-22T00:01:00Z",
        turnId: "turn-1",
      },
    });

    expect(html).toContain("检查这条失败");
    expect(html.match(/turnErrorText/g)?.length).toBe(1);
    expect(html).toContain("诊断详情");
    expect(html).toContain("<details");
    expect(html).toContain("状态码: 503");
    expect(html).toContain("类型: api_error");
    expect(html).toContain("通道: anthropic · www.atpify.cn");
    expect(html).toContain("模型: claude-opus-4-7");
    expect(styles.turnError).toContain("shadow-none");
    expect(styles.turnError).toContain("mx-auto");
    expect(styles.turnError).toContain("w-[min(100%,760px)]");
    expect(styles.turnErrorDiagnosticsBody).toContain("border-t");
    expect(styles.turnErrorText).toContain("[overflow-wrap:anywhere]");
    expect(styles.turnErrorText).not.toContain("border ");
    expect(styles.turnErrorDetail).toContain("[overflow-wrap:anywhere]");
    expect(styles.turnErrorDetail).not.toContain("rounded-[var(--radius-panel)]");
    expect(styles.turnErrorLabel).not.toContain("p-2");
  });
  it("does not render the next-state signal panel when no signals exist", () => {
    const html = renderConversation([]);

    expect(html).not.toContain("最近控制信号");
  });

  it("hides continue signals from the main conversation panel", () => {
    const continueSignal: ChatNextStateSignalSummary = {
      signalId: "chat-signal-continue",
      sessionId: "session-1",
      turnId: "turn-continue",
      source: "user",
      kind: "user_continues",
      polarity: "neutral",
      mode: "directive",
      relatedEventCode: "conversation.user_continue_requested",
      createdAt: "2026-05-25T00:19:12Z",
      summary: "用户请求继续上一轮未完成任务。",
    };

    expect(shouldShowNextStateSignalInConversation(continueSignal, "ready")).toBe(false);
    expect(shouldShowNextStateSignalInConversation(continueSignal, "completed")).toBe(false);
    expect(shouldShowNextStateSignalInConversation(continueSignal, "running")).toBe(false);

    const html = renderConversation([], { nextStateSignals: [continueSignal] });
    expect(html).not.toContain("最近控制信号");
    expect(html).not.toContain("用户请求继续上一轮未完成任务。");
  });

  it("keeps stop and failure signals visible after the turn finishes", () => {
    expect(
      shouldShowNextStateSignalInConversation(
        {
          signalId: "chat-signal-stop",
          sessionId: "session-1",
          turnId: "turn-stop",
          source: "user",
          kind: "user_stops",
          polarity: "negative",
          mode: "directive",
          relatedEventCode: "conversation.user_stop_requested",
          createdAt: "2026-05-25T00:19:12Z",
          summary: "用户请求停止当前对话轮次。",
        },
        "ready",
      ),
    ).toBe(true);
  });it("keeps runtime status content out of the assistant answer block", () => {
    const html = renderConversation([
      {
        id: "message-runtime-status-content",
        role: "assistant",
        content: "状态 正在思考，已收到思考片段... 模型已经开始返回 reasoning，正文可能稍后出现。",
        timestamp: "2026-06-05T09:35:18Z",
        streaming: true,
        feedbackEvents: [
          {
            sequence: 1,
            kind: "status",
            status: "running",
            name: "model_thinking",
            summary: "正在思考，已收到思考片段...",
          },
        ],
      },
    ]);

    expect(html).not.toContain("正在思考中");
    expect(html).not.toContain("正在请求");
    expect(html).not.toContain("执行过程");
    expect(html).not.toContain("模型思考");
    expect(html).not.toContain("工具调用");
    expect(html).not.toContain("1 步");
    expect(html).not.toContain("0/1");
    expect(html).not.toContain("第 1 轮");
    expect(html).not.toContain("reasoning 已开始返回");
    expect(html).not.toContain('title="展开工具详情"');
    expect(html).not.toContain("正在思考，已收到思考片段");
    expect(html).not.toContain("回答</span>");
  });

  it("keeps transient reasoning placeholders out of the assistant answer block", () => {
    const html = renderConversation([
      {
        id: "message-runtime-reasoning-placeholder",
        role: "assistant",
        content: "正在思考，已收到思考片段...\n模型已经开始返回 reasoning，正文可能稍后出现。",
        timestamp: "2026-06-05T09:35:18Z",
        streaming: true,
        streamStage: "model_thinking",
        feedbackEvents: [
          {
            sequence: 1,
            kind: "status",
            status: "running",
            name: "model_thinking",
            summary: "正在思考，已收到思考片段...",
          },
        ],
      },
    ]);

    expect(html).not.toContain("正在思考中");
    expect(html).not.toContain("正在请求");
    expect(html).not.toContain("正在思考，已收到思考片段");
    expect(html).not.toContain("模型已经开始返回 reasoning");
    expect(html).not.toContain("正文可能稍后出现");
    expect(html).not.toContain("回答</span>");
    expect(html).not.toContain("responseSection");
  });  it("hides model-request placeholder instead of rendering a separate answer block", () => {
    const placeholder = "正在请求模型，等待首个响应片段...\n上下文已组装完成，正在进入 LLM 调用。";
    const html = renderConversation(
      [
        {
          id: "message-model-request-preview",
          role: "assistant",
          content: placeholder,
          timestamp: "2026-06-23T18:11:00Z",
          streaming: true,
          feedbackEvents: [
            {
              sequence: 1,
              kind: "status",
              status: "running",
              name: "model_request",
              summary: placeholder,
            },
          ],
        },
      ],
      { useDefaultProcessDisplayMode: true },
    );

    expect(html).not.toContain("正在请求");
    expect(html).not.toContain("生成中");
    expect(html).not.toContain("正在请求模型，等待首个响应片段...");
    expect(html).not.toContain("上下文已组装完成");
    expect(html).not.toContain("answerOnlyProcessPreview");
    expect(html).not.toContain("回答</span>");
    expect(html).not.toContain("responseSection");
  });
  it("hides request-only internal process state without empty expandable details", () => {
    const html = renderConversation(
      [
        {
          id: "message-request-only-static",
          role: "assistant",
          content: "",
          timestamp: "2026-06-29T13:32:00Z",
          streaming: true,
          feedbackEvents: [
            {
              sequence: 1,
              kind: "status",
              status: "running",
              name: "model_request",
              summary: "正在请求模型，等待首个响应片段。",
            },
          ],
        },
      ],
      { useDefaultProcessDisplayMode: true },
    );

    expect(html).not.toContain("正在请求");
    expect(html).not.toContain("生成中");
    expect(html).not.toContain("aria-expanded");
    expect(html).not.toContain('title="展开执行明细"');
    expect(html).not.toContain("answerOnlyProcessGroup");
  });it("hides collapsed answer-only internal process summary before real details exist", () => {
    const placeholder = "正在请求模型，等待首个响应片段...\n上下文已组装完成，正在进入 LLM 调用。";
    const html = renderConversation(
      [
        {
          id: "message-model-request-single-spinner",
          role: "assistant",
          content: placeholder,
          timestamp: "2026-06-23T18:11:00Z",
          streaming: true,
          feedbackEvents: [
            {
              sequence: 1,
              kind: "status",
              status: "running",
              name: "model_request",
              summary: placeholder,
            },
          ],
        },
      ],
      { useDefaultProcessDisplayMode: true },
    );

    expect(html).not.toContain("正在请求");
    expect(html).not.toContain("生成中");
    expect(html).not.toContain("statusSpinner");
  });

  it("does not use an animated spinner for the answer-only process summary icon", () => {
    const start = conversationOperationRowsSource.indexOf("function processSummaryIcon");
    const end = conversationOperationRowsSource.indexOf("function hasOperationDetails", start);
    const processSummaryIconSource = conversationOperationRowsSource.slice(start, end);

    expect(processSummaryIconSource).toContain("function processSummaryIcon");
    expect(end).toBeGreaterThan(start);
    expect(processSummaryIconSource).not.toContain("styles.statusSpinner");
  });it("does not show legacy mental snapshots as active process sections", () => {
    const html = renderConversation([
      {
        id: "message-mental-running",
        role: "assistant",
        content: "",
        timestamp: "2026-05-26T00:01:00Z",
        streaming: true,
        mentalSnapshot: {
          mood: "focused",
          feeling: "tracking state",
          whisper: "",
          summary: "Following the active turn",
          cognitiveState: "productive",
          confidence: 0.7,
          sampleSize: 1,
          interventionCount: 0,
          updatedAt: "2026-05-26T00:01:05Z",
          source: "runtime",
        },
      },
    ]);

    expect(html).not.toContain("心智模型");
    expect(html).not.toContain("Following the active turn");
    expect(html).not.toContain("tracking state");
    expect(html.match(/statusSpinner/g)?.length).toBeUndefined();
  });});

describe("ConversationView historical failed turn retry", () => {
  function historicalTurnMessages() {
    const userMessage: ConversationMessage = {
      id: "message-user-1",
      role: "user",
      content: "帮我跑一次构建",
      timestamp: "2026-05-22T00:00:00Z",
      turnId: "turn-1",
    };
    const failedAssistant: ConversationMessage = {
      id: "message-assistant-1",
      role: "assistant",
      content: "模型服务上游暂时失败，本轮没有完成。",
      timestamp: "2026-05-22T00:01:00Z",
      turnId: "turn-1",
      status: "failed",
      nodeId: "node-assistant-1",
      turnItems: [
        {
          id: "message-assistant-1-item-status",
          itemId: "message-assistant-1-item-status",
          sessionId: "session-1",
          turnId: "turn-1",
          version: 3,
          revision: 1,
          sequence: 1,
          type: "status",
          code: "turn_attempt",
          title: "turn_attempt",
          text: "本轮未产出回答。",
          status: "completed",
          terminal: true,
        },
      ],
      metadata: { kind: "turn_error" },
    } as ConversationMessage;
    return { userMessage, failedAssistant };
  }

  function settledAssistantTurnItem(
    id: string,
    turnId: string,
    text: string,
  ) {
    return {
      id: `${id}-item-answer`,
      itemId: `${id}-item-answer`,
      sessionId: "session-1",
      turnId,
      version: 3,
      revision: 1,
      sequence: 1,
      type: "agent_message",
      phase: "final_answer",
      text,
      status: "completed",
      terminal: true,
    };
  }

  it("shows the retry action inside the historical failed turn error block", () => {
    const { userMessage, failedAssistant } = historicalTurnMessages();
    const html = renderConversation([userMessage, failedAssistant], {
      onRegenerateAssistantMessage: () => undefined,
    });

    expect(html).toContain("运行提示");
    expect(html).toContain("turnErrorNotice");
    expect(html).toContain("turnErrorRetryButton");
    expect(html).toContain("重试此轮");
    expect(html).toContain('aria-label="重试此轮"');
  });

  it("keeps the retry action wired to the regenerate handler with the busy/pending gates", () => {
    expect(conversationTimelineRowsSource).toContain("const canRetryFailedTurnMessage = message.role === \"assistant\"");
    expect(conversationTimelineRowsSource).toContain(
      "onClick={() => onRegenerateAssistantMessage?.(sourceMessage)}",
    );
    expect(conversationTimelineRowsSource).toContain("isDisabled={regenerateDisabled}\n                              isPending={regeneratePending}");
    expect(conversationTimelineRowsSource).not.toContain("isDisabled={regenerateDisabled}\n                              isPending={regeneratePending}\n                              title={t(\"regenerateAnswer\")}");
  });

  it("shows the read-only reason on disabled regenerate and turn retry actions", () => {
    const { userMessage, failedAssistant } = historicalTurnMessages();
    const readOnlyReason = "此会话为只读，无法发送消息";
    const html = renderConversation([userMessage, failedAssistant], {
      onRegenerateAssistantMessage: () => undefined,
      regenerateDisabled: true,
      readOnlyReason,
    });
    expect(html).toContain("turnErrorRetryButton");
    expect(html).toContain(`title="${readOnlyReason}"`);

    const turnErrorHtml = renderConversation([userMessage], {
      turnError: {
        message: "模型服务上游暂时失败，本轮没有完成。",
        errorType: "provider_upstream_error",
        recoverable: true,
        timestamp: "2026-05-22T00:01:00Z",
        turnId: "turn-1",
      },
      onRetryTurn: () => undefined,
      retryTurnDisabled: true,
      readOnlyReason: "所属助手已归档，此会话仅供查看",
    });
    expect(turnErrorHtml).toContain("重试这一轮");
    expect(turnErrorHtml).toContain('title="所属助手已归档，此会话仅供查看"');
  });

  it("does not show the retry action on successful or streaming turns", () => {
    const { userMessage, failedAssistant } = historicalTurnMessages();
    const successAssistant: ConversationMessage = {
      id: "message-assistant-2",
      role: "assistant",
      content: "构建完成。",
      timestamp: "2026-05-22T00:02:00Z",
      turnId: "turn-2",
      status: "completed",
      nodeId: "node-assistant-2",
      turnItems: [settledAssistantTurnItem("message-assistant-2", "turn-2", "构建完成。")],
    };
    const html = renderConversation(
      [userMessage, failedAssistant, successAssistant],
      { onRegenerateAssistantMessage: () => undefined },
    );

    expect(html).toContain("构建完成。");
    expect(html.match(/turnErrorRetryButton/g)?.length).toBe(1);
    expect(html.match(/aria-label="重试此轮"/g)?.length).toBe(1);
  });

  it("hides the retry action when no regenerate handler is available", () => {
    const { userMessage, failedAssistant } = historicalTurnMessages();
    const html = renderConversation([userMessage, failedAssistant]);

    expect(html).toContain("运行提示");
    expect(html).not.toContain("重试此轮");
  });

  it("does not render a retry entry for the success-only transcript", () => {
    const successAssistant: ConversationMessage = {
      id: "message-assistant-2",
      role: "assistant",
      content: "构建完成。",
      timestamp: "2026-05-22T00:02:00Z",
      turnId: "turn-2",
      status: "completed",
      nodeId: "node-assistant-2",
      turnItems: [settledAssistantTurnItem("message-assistant-2", "turn-2", "构建完成。")],
    };
    const html = renderConversation(
      [{
        id: "message-user-2",
        role: "user",
        content: "再跑一次",
        timestamp: "2026-05-22T00:01:30Z",
        turnId: "turn-2",
      }, successAssistant],
      { onRegenerateAssistantMessage: () => undefined },
    );

    expect(html).not.toContain("重试此轮");
  });
});

describe("conversation turn navigator contract", () => {
  it("mounts the minimap rail lazily with the six-turn gate and live-tail-aware navigation", () => {
    // ConversationView wires the navigator to the same row plan the
    // virtualizer renders, and gates the lazy rail on the shared turn count.
    expect(conversationViewSource).toContain('import("./ConversationTurnNavigator")');
    expect(conversationViewSource).toContain("CONVERSATION_TURN_NAV_MIN_TURNS");
    expect(conversationViewSource).toContain("useConversationTurnNav({");
    expect(conversationTurnNavSource).toContain("buildConversationTurnNavDirectory");
    expect(conversationTurnNavSource).toContain("resolveConversationTurnNavCurrentIndex");
    expect(conversationViewSource).toContain("<ConversationTurnNavigator");
    expect(conversationTimelineFollowSource).toContain("scrollToIndex(entry.anchorRowIndex");
    expect(conversationViewSource).toContain("handleTurnNavigate");
    expect(navigatorSource).toContain("CONVERSATION_TURN_NAV_MIN_TURNS");
    expect(navigatorSource).toContain("entries.length < CONVERSATION_TURN_NAV_MIN_TURNS");
    expect(navigatorSource).toContain('data-conversation-turn-navigator="1"');
  });

  it("feeds the rail's hover cards through the markdown-free preview map", () => {
    expect(conversationViewSource).toContain("useConversationTurnNav({");
    expect(conversationTurnNavSource).toContain("timelineTurnNavPreviewTextByRowKey");
    expect(conversationTurnNavSource).toContain("previewTextByRowKey: timelineTurnNavPreviewTextByRowKey");
    expect(conversationTurnNavigationSource).toContain("function turnNavPlainPreviewText");
    // Previews are markdown-free: fences, images, emphasis markers stripped.
    expect(conversationTurnNavigationSource).toContain('.replace(/```[\\s\\S]*?```/g, " ")');
    expect(navigatorSource).toContain("<VHoverCard");
    expect(navigatorStylesSource).toContain("line-clamp-2");
    expect(navigatorStylesSource).toContain("line-clamp-3");
    // The native title tooltip is replaced by the hover card.
    expect(navigatorSource).not.toContain("title={entry.label}");
    expect(navigatorSource).toContain("aria-label={entry.label}");
  });
});

describe("composer attachment upload status contract", () => {
  const chipAttachments = [
    {
      id: "att-ok",
      filename: "ok.png",
      previewUrl: "blob:ok",
      sizeBytes: 12,
      contentType: "image/png",
      uploadStatus: "uploaded" as const,
      artifactId: "artifact-ok",
    },
    {
      id: "att-bad",
      filename: "bad.png",
      previewUrl: "blob:bad",
      sizeBytes: 12,
      contentType: "image/png",
      uploadStatus: "failed" as const,
    },
    {
      id: "att-run",
      filename: "run.png",
      previewUrl: "blob:run",
      sizeBytes: 12,
      contentType: "image/png",
      uploadStatus: "uploading" as const,
    },
  ];

  it("paints only the failed chip with the danger variant plus a per-chip retry action", () => {
    const html = renderConversation([], {
      showComposer: true,
      composerAttachments: chipAttachments,
      onRemoveComposerAttachment: () => undefined,
      onRetryComposerAttachment: () => undefined,
    });
    expect(html.match(/composerAttachmentChipFailed/g)?.length).toBe(1);
    expect(html.match(/composerAttachmentRetryButton/g)?.length).toBe(1);
    expect(html).toContain('aria-label="重试上传: bad.png"');
    // The hint copy appears twice: the chip title and the failed status line.
    expect(html.match(/上传失败，可重试/g)?.length).toBe(2);
  });

  it("shows the uploading spinner only on the uploading chip", () => {
    const html = renderConversation([], {
      showComposer: true,
      composerAttachments: chipAttachments,
    });
    expect(html.match(/composerAttachmentUploadingIcon/g)?.length).toBe(1);
    expect(html).toContain("上传中");
  });

  it("keeps healthy chips on the neutral style without retry affordances", () => {
    const html = renderConversation([], {
      showComposer: true,
      composerAttachments: [chipAttachments[0]],
      onRemoveComposerAttachment: () => undefined,
      onRetryComposerAttachment: () => undefined,
    });
    expect(html).not.toContain("composerAttachmentChipFailed");
    expect(html).not.toContain("composerAttachmentRetryButton");
    expect(html).toContain("composerAttachmentRemoveButton");
  });

  it("adds the retry-all ghost action to the error row only while failed chips exist", () => {
    const htmlWith = renderConversation([], {
      showComposer: true,
      composerError: "图片上传失败",
      composerAttachments: chipAttachments,
      onRetryComposerAttachmentUploads: () => undefined,
    });
    expect(htmlWith).toContain("composerErrorRetryButton");
    expect(htmlWith).toContain("重试上传");
    // role=alert keeps announcing the message itself.
    expect(htmlWith).toMatch(/<p[^>]*role="alert"[^>]*>图片上传失败/);

    const htmlWithoutHandler = renderConversation([], {
      showComposer: true,
      composerError: "图片上传失败",
      composerAttachments: chipAttachments,
    });
    expect(htmlWithoutHandler).not.toContain("composerErrorRetryButton");

    const htmlPlainError = renderConversation([], {
      showComposer: true,
      composerError: "Attachment limit reached",
      composerAttachments: chipAttachments,
    });
    expect(htmlPlainError).not.toContain("composerErrorRetryButton");
    // Unrelated composer errors keep the exact plain <p role="alert"> shape.
    expect(htmlPlainError).toMatch(/<p[^>]*role="alert"[^>]*>Attachment limit reached<\/p>/);
  });

  it("keeps the failed-chip styles on the shared danger tokens", () => {
    expect(styles.composerAttachmentChipFailed).toContain("var(--state-error)");
    expect(styles.composerAttachmentRetryButton).toContain("var(--state-error)");
    expect(styles.composerAttachmentStatusFailed).toContain("var(--state-error)");
    expect(styles.composerAttachmentUploadingIcon).toContain("animate-spin");
    expect(styles.composerErrorRetryButton).toContain("vui-components-conversationview composerErrorRetryButton");
  });

  it("wires the retry entry points through the route surface", () => {
    expect(conversationViewSource).toContain("onRetryComposerAttachmentUploads");
    expect(conversationComposerSource).toContain("onRetryComposerAttachment(attachment.id)");
  });
});

describe("conversation turn envelope dividers", () => {
  function envelopeSettledAssistantTurnItem(id: string, turnId: string, text: string) {
    return {
      id: `${id}-item-answer`,
      itemId: `${id}-item-answer`,
      sessionId: "session-1",
      turnId,
      version: 3 as const,
      revision: 1,
      sequence: 1,
      type: "agent_message" as const,
      phase: "final_answer" as const,
      text,
      status: "completed" as const,
      terminal: true,
    };
  }

  function envelopeUserMessage(id: string, content: string, timestamp: string): ConversationMessage {
    return { id, role: "user", content, timestamp };
  }

  function envelopeSettledAssistant(
    id: string,
    turnId: string,
    text: string,
    timestamp: string,
    modelId?: string,
  ): ConversationMessage {
    return {
      id,
      role: "assistant",
      timestamp,
      turnId,
      status: "completed",
      turnItems: [envelopeSettledAssistantTurnItem(id, turnId, text)],
      ...(modelId ? { metadata: { llmUsage: { llmModelId: modelId } } } : {}),
    } as ConversationMessage;
  }

  it("opens the first model-bearing turn with an initial divider and labels switches after it", () => {
    const html = renderConversation([
      envelopeUserMessage("message-user-1", "第一轮", "2026-09-20T00:00:00Z"),
      envelopeSettledAssistant("message-assistant-1", "turn-1", "第一轮回答。", "2026-09-20T00:01:00Z", "gpt-x"),
      envelopeUserMessage("message-user-2", "第二轮", "2026-09-20T01:00:00Z"),
      envelopeSettledAssistant("message-assistant-2", "turn-2", "第二轮回答。", "2026-09-20T01:01:00Z", "claude-y"),
      envelopeUserMessage("message-user-3", "第三轮同模型", "2026-09-20T02:00:00Z"),
      envelopeSettledAssistant("message-assistant-3", "turn-3", "第三轮回答。", "2026-09-20T02:01:00Z", "claude-y"),
    ], {
      configSummary: {
        modelLabels: {
          "gpt-x": "GPT-X 满血版",
          "claude-y": "Claude-Y",
        },
      },
    });

    expect(html.match(/data-conversation-model-switch-divider="initial"/g)?.length).toBe(1);
    expect(html.match(/data-conversation-model-switch-divider="switch"/g)?.length).toBe(1);
    expect(html).toContain("使用 GPT-X 满血版");
    expect(html).toContain("从 GPT-X 满血版 切换到 Claude-Y");
    // Same-model turns attach nothing.
    expect(html.match(/data-conversation-model-switch-divider/g)?.length).toBe(2);
  });

  it("falls back to the raw model id when config options do not know it", () => {
    const html = renderConversation([
      envelopeUserMessage("message-user-1", "第一轮", "2026-09-20T00:00:00Z"),
      envelopeSettledAssistant("message-assistant-1", "turn-1", "第一轮回答。", "2026-09-20T00:01:00Z", "unknown-model"),
    ]);

    expect(html).toContain('data-conversation-model-switch-divider="initial"');
    expect(html).toContain("使用 unknown-model");
  });

  it("renders the dormant fork-provenance marker from synthetic metadata", () => {
    const html = renderConversation([
      {
        id: "message-user-forked",
        role: "user",
        content: "分叉后的第一条消息",
        timestamp: "2026-09-20T03:00:00Z",
        metadata: { forkedFromSessionId: "session-origin" },
      },
      envelopeSettledAssistant("message-assistant-forked", "turn-forked", "分叉后的回答。", "2026-09-20T03:01:00Z"),
    ]);

    expect(html.match(/data-conversation-fork-marker-divider="true"/g)?.length).toBe(1);
    expect(html).toContain("已从其他会话分叉");
    // The message itself still renders — the marker is provenance chrome.
    expect(html).toContain("分叉后的第一条消息");
    expect(html).toContain("分叉后的回答。");
  });

  it("keeps the fork marker silent for messages without fork metadata", () => {
    const html = renderConversation([
      envelopeUserMessage("message-user-plain", "普通消息", "2026-09-20T04:00:00Z"),
      envelopeSettledAssistant("message-assistant-plain", "turn-plain", "普通回答。", "2026-09-20T04:01:00Z"),
    ]);

    expect(html).not.toContain("data-conversation-fork-marker-divider");
    expect(html).not.toContain("已从其他会话分叉");
  });

  it("keeps envelope divider styles on hairline tokens without hardcoded sizes", () => {
    expect(styles.turnDividerRule).toContain("h-px");
    expect(styles.turnDividerRow).toContain("turnDividerRow");
    expect(styles.turnDividerToneWarning).toContain("var(--state-warning)");
    expect(styles.thoughtDuration).toContain("tabular-nums");
  });

  it("aligns envelope dividers to the 760px transcript column instead of the full timeline", () => {
    // Hairlines span the conversation flow's column (transcriptMeasure), the
    // same measure as timelineAssistantTextCell/turnError — never the
    // full-bleed timeline width.
    expect(styles.turnDividerRow).toContain("mx-auto");
    expect(styles.turnDividerRow).toContain("w-full");
    expect(styles.turnDividerRow).toContain("max-w-[760px]");
  });
});

describe("group transcript rich text", () => {
  const richLine = "看一下 **加粗重点**、`inline_code` 和 [链接文本](https://example.com/docs) 的渲染";

  function settledAssistantTurnItem(id: string, turnId: string, text: string, sequence = 1) {
    return {
      id: `${id}-item-answer`,
      itemId: `${id}-item-answer`,
      sessionId: "session-1",
      turnId,
      version: 3 as const,
      revision: 1,
      sequence,
      type: "agent_message" as const,
      phase: "final_answer" as const,
      text,
      status: "completed" as const,
      terminal: true,
    };
  }

  function groupTranscriptMessage(id: string, text: string): ConversationMessage {
    return {
      id,
      role: "assistant",
      timestamp: "2026-09-20T05:00:00Z",
      turnId: `turn-${id}`,
      status: "completed",
      turnItems: [settledAssistantTurnItem(id, `turn-${id}`, text)],
      metadata: { kind: "group_room_transcript", sourceRoomTitle: "团队群聊" },
    } as ConversationMessage;
  }

  function plainAssistantMessage(id: string, text: string): ConversationMessage {
    return {
      id,
      role: "assistant",
      timestamp: "2026-09-20T05:01:00Z",
      turnId: `turn-${id}`,
      status: "completed",
      turnItems: [settledAssistantTurnItem(id, `turn-${id}`, text)],
    } as ConversationMessage;
  }

  it("renders group transcript lines through the shared inline renderer", () => {
    const html = renderConversation([groupTranscriptMessage("message-group-rich", richLine)]);

    // Inline rich text: bold, inline code, safe link.
    expect(html).toContain("<strong");
    expect(html).toContain("inlineStrong");
    expect(html).toContain("加粗重点");
    expect(html).toContain("<code");
    expect(html).toContain("inlineCode");
    expect(html).toContain("inline_code");
    expect(html).toContain('href="https://example.com/docs"');
    expect(html).toContain("inlineLink");
    expect(html).toContain("链接文本");
    // Inline renderer only: no block markdown wrapper on the group line.
    expect(html).toContain("groupTranscriptBody");
    expect(html).not.toContain("markdownBody");
    // Existing avatar/speaker/timestamp structure stays untouched.
    expect(html).toContain("群聊同步记录 · 团队群聊");
  });

  it("keeps ordinary assistant answers on the full markdown renderer", () => {
    const html = renderConversation([plainAssistantMessage("message-plain-rich", richLine)]);

    expect(html).toContain("markdownBody");
    expect(html).not.toContain("groupTranscriptBody");
    expect(html).not.toContain("群聊同步记录");
  });
});

describe("user slash command echo chip", () => {
  function userMessage(id: string, content: string): ConversationMessage {
    return {
      id,
      role: "user",
      content,
      timestamp: "2026-09-20T05:00:00Z",
    };
  }

  const knownSkill = { directoryName: "ccdawn-brt", name: "BRT", command: "/brt", description: "Intent routing" };

  it("renders a leading slash command as a chip with the skill tone and keeps the argument text", () => {
    const html = renderConversation(
      [userMessage("message-slash-skill", "/brt 帮我梳理意图路由")],
      { slashCommandSuggestions: [knownSkill] },
    );

    expect(html).toContain('data-testid="user-slash-command-chip"');
    expect(html).toContain('data-slash-command-tone="skill"');
    expect(html).toContain("/brt");
    // Argument text stays in the ordinary markdown body after the chip.
    expect(html).toContain("帮我梳理意图路由");
  });

  it("renders unknown slash commands in the neutral tone", () => {
    const html = renderConversation(
      [userMessage("message-slash-unknown", "/totally-unknown 看看这个")],
      { slashCommandSuggestions: [knownSkill] },
    );

    expect(html).toContain('data-testid="user-slash-command-chip"');
    expect(html).toContain('data-slash-command-tone="unknown"');
    expect(html).toContain("/totally-unknown");
    expect(html).toContain("看看这个");
  });

  it("leaves plain user messages and slash-look-alike text untouched", () => {
    const html = renderConversation(
      [
        userMessage("message-plain", "普通消息，不渲染 chip"),
        userMessage("message-path", "/etc/hosts 是绝对路径不是命令"),
      ],
      { slashCommandSuggestions: [knownSkill] },
    );

    expect(html).toContain("普通消息，不渲染 chip");
    expect(html).toContain("/etc/hosts");
    expect(html).not.toContain('data-testid="user-slash-command-chip"');
  });

  it("parses the echo from the text prefix only, never from metadata", () => {
    // Optimistic rows carry no metadata; an alias match still lands the skill tone.
    const html = renderConversation(
      [userMessage("message-slash-alias", "/brt-alias 参数")],
      { slashCommandSuggestions: [{ ...knownSkill, aliases: ["brt-alias"] }] },
    );

    expect(html).toContain('data-slash-command-tone="skill"');
    expect(html).toContain("/brt-alias");
  });
});

describe("assistant file reference chips", () => {
  const REFERENCE_BODY = [
    "产物已生成：",
    "```text",
    "C:\\workspace\\sessions\\abc\\output\\report.html",
    "C:\\workspace\\sessions\\abc\\output\\chart.png",
    "```",
  ].join("\n");

  function assistantMessage(id: string, content: string, status: string): ConversationMessage {
    return {
      id,
      role: "assistant",
      content,
      timestamp: "2026-09-20T05:00:00Z",
      turnId: "turn-1",
      status,
      nodeId: `node-${id}`,
      turnItems: [
        {
          id: `${id}-item-answer`,
          itemId: `${id}-item-answer`,
          sessionId: "session-1",
          turnId: "turn-1",
          version: 3,
          revision: 1,
          sequence: 1,
          type: "agent_message",
          phase: "final_answer",
          text: content,
          status: status === "running" ? "running" : "completed",
          terminal: status !== "running",
        },
      ],
    } as unknown as ConversationMessage;
  }

  it("renders the clickable chip row under a settled assistant answer", () => {
    const html = renderConversation(
      [assistantMessage("message-file-refs", REFERENCE_BODY, "completed")],
      { sessionWorkspacePath: "C:\\workspace\\sessions\\abc" },
    );
    expect(html).toContain('data-conversation-file-references="true"');
    expect((html.match(/data-conversation-file-reference-chip="true"/g) ?? []).length).toBe(2);
    expect(html).toContain("report.html");
    expect(html).toContain("chart.png");
  });

  it("stays chip-free while the assistant turn is streaming", () => {
    const html = renderConversation(
      [assistantMessage("message-file-refs-streaming", REFERENCE_BODY, "running")],
      { sessionWorkspacePath: "C:\\workspace\\sessions\\abc" },
    );
    expect(html).not.toContain('data-conversation-file-references="true"');
    // The body itself still renders; only the chip row waits for settle.
    expect(html).toContain("产物已生成");
  });

  it("renders no chip row when the answer carries no whitelisted references", () => {
    const html = renderConversation(
      [assistantMessage("message-no-refs", "只有普通说明文本。", "completed")],
      { sessionWorkspacePath: "C:\\workspace\\sessions\\abc" },
    );
    expect(html).not.toContain('data-conversation-file-references="true"');
  });
});
