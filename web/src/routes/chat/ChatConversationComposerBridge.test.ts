import { describe, expect, it } from "vitest";

import {
  buildComposerImageInputGuidance,
  buildConversationComposerBridgeState,
  mapChatComposerImageAttachments,
  type ChatConversationComposerBridgeInput,
  type ChatConversationComposerBridgeLabels,
} from "./ChatConversationComposerBridge";
import { dictionary } from "../../i18n/dictionary";
import bridgeSource from "./ChatConversationComposerBridge.tsx?raw";

const labels: ChatConversationComposerBridgeLabels = {
  editMessageModeNotice: "editing",
  editMessagePlaceholder: "edit message",
  loadingSession: "loading",
  messageInputPlaceholder: "message",
  saveAndRerunMessage: "save and rerun",
  sessionBusyQueuePlaceholder: "input queues and sends after this turn",
  sessionBusyQueuedPlaceholder: "append; empty Enter steers now",
};

describe("ChatConversationComposerBridge", () => {
  it("keeps a read-only session draft visible without allowing input or submission", () => {
    const state = buildConversationComposerBridgeState({
      ...emptyStateInput(),
      readOnly: true,
      value: "preserved draft",
    });
    expect(state.value).toBe("preserved draft");
    expect(state.readOnly).toBe(true);
    expect(state.disabled).toBe(true);
    expect(state.actionDisabled).toBe(true);
    expect(state.attachmentInputDisabled).toBe(true);
    expect(state.editUserMessageDisabled).toBe(true);
  });

  it("keeps send disabled until text, image attachments, or references exist", () => {
    const emptyState = buildConversationComposerBridgeState({
      imageAttachments: [],
      imageInputUnsupported: false,
      interruptGuidancePending: false,
      labels,
      references: [],
      safeGuidancePending: false,
      sessionBusy: false,
      sessionId: "session-1",
      sessionStopping: false,
      stopPending: false,
      submitPending: false,
      value: "  ",
    });
    expect(emptyState.actionMode).toBe("send");
    expect(emptyState.disabled).toBe(false);
    expect(emptyState.actionDisabled).toBe(true);
    // Structural lock stays false: the island live draft decides emptiness.
    expect(emptyState.actionDisabledByState).toBe(false);
    expect(emptyState.placeholder).toBe("message");

    const attachmentState = buildConversationComposerBridgeState({
      ...emptyStateInput(),
      imageAttachments: [{
        id: "image-1",
        filename: "diagram.png",
        previewUrl: "blob:image",
        sizeBytes: 42,
        contentType: "image/png",
      }],
    });
    expect(attachmentState.actionDisabled).toBe(false);
    expect(attachmentState.attachments).toEqual([{
      id: "image-1",
      filename: "diagram.png",
      previewUrl: "blob:image",
      sizeBytes: 42,
      contentType: "image/png",
    }]);
  });

  it("offers continue only for an empty, idle, editable composer", () => {
    const state = buildConversationComposerBridgeState({
      ...emptyStateInput(),
      continueAvailable: true,
    });

    expect(state.actionMode).toBe("continue");
    expect(state.actionDisabled).toBe(false);
    expect(state.disabled).toBe(false);
  });

  it.each([
    ["text", { value: "continue this draft" }],
    ["image attachment", { imageAttachments: [{
      id: "image-continue-fallback",
      filename: "diagram.png",
      previewUrl: "blob:image",
      sizeBytes: 42,
      contentType: "image/png",
    }] }],
    ["reference", { references: [{
      referenceId: "reference-continue-fallback",
      kind: "session" as const,
      sessionId: "other-session",
      title: "Other session",
    }] }],
  ] as const)("keeps send mode when %s content exists", (_kind, content) => {
    const state = buildConversationComposerBridgeState({
      ...emptyStateInput(),
      continueAvailable: true,
      ...content,
    });

    expect(state.actionMode).toBe("send");
    expect(state.actionDisabled).toBe(false);
  });

  it.each([
    ["queued follow-up", { followupQueue: [{ id: "queue-1", text: "later" }] }],
    ["message editing", { editTargetMessageId: "message-1" }],
    ["read-only session", { readOnly: true }],
  ] as const)("does not enable continue for %s", (_state, override) => {
    const input: ChatConversationComposerBridgeInput = {
      ...emptyStateInput(),
      continueAvailable: true,
      ...override,
    };
    const state = buildConversationComposerBridgeState(input);

    expect(state.actionDisabled).toBe(true);
    if (_state !== "read-only session") {
      expect(state.actionMode).toBe("send");
    }
  });

  it.each([
    { name: "busy", state: { sessionBusy: true }, pending: false, actionDisabled: false },
    { name: "submit pending", state: { submitPending: true }, pending: true, actionDisabled: true },
    { name: "stopping", state: { sessionStopping: true }, pending: true, actionDisabled: true },
    { name: "stop RPC pending without a detail snapshot", state: { stopPending: true }, pending: true, actionDisabled: true },
    { name: "busy with pending submit", state: { sessionBusy: true, submitPending: true }, pending: true, actionDisabled: true },
    { name: "busy while stop is pending", state: { sessionBusy: true, stopPending: true }, pending: true, actionDisabled: true },
    { name: "busy with submit pending and stopping", state: { sessionBusy: true, submitPending: true, sessionStopping: true }, pending: true, actionDisabled: true },
  ])("prioritizes stop over continue when $name", ({ state: overrides, pending, actionDisabled }) => {
    const state = buildConversationComposerBridgeState({
      ...emptyStateInput(),
      ...overrides,
      continueAvailable: true,
    });

    expect(state.actionMode).toBe("stop");
    expect(state.pending).toBe(pending);
    expect(state.actionDisabled).toBe(actionDisabled);
  });

  it("switches active-send controls into stop mode while preserving route-owned stop pending state", () => {
    const state = buildConversationComposerBridgeState({
      ...emptyStateInput(),
      sessionBusy: true,
      stopPending: true,
      value: "hello",
    });

    expect(state.actionMode).toBe("stop");
    expect(state.pending).toBe(true);
    expect(state.actionDisabled).toBe(true);
    expect(state.placeholder).toBe(labels.messageInputPlaceholder);
  });

  it("flips the busy placeholder to the append hint once queue items exist", () => {
    const state = buildConversationComposerBridgeState({
      ...emptyStateInput(),
      sessionBusy: true,
      followupQueue: [{ id: "queue-1", text: "queued" }],
      value: "",
    });
    expect(state.placeholder).toBe(labels.sessionBusyQueuedPlaceholder);

    const stoppingState = buildConversationComposerBridgeState({
      ...emptyStateInput(),
      sessionBusy: true,
      sessionStopping: true,
      followupQueue: [{ id: "queue-1", text: "queued" }],
      value: "",
    });
    expect(stoppingState.placeholder).toBe("message");
  });

  it("disables attachments in edit mode but leaves document input available without vision", () => {
    const editingState = buildConversationComposerBridgeState({
      ...emptyStateInput(),
      editTargetMessageId: "message-1",
      editTargetPreview: "Original prompt",
      value: "rewrite",
    });
    expect(editingState.attachmentInputDisabled).toBe(true);
    expect(editingState.modeNotice).toBe("editing");
    expect(editingState.modeTargetPreview).toBe("Original prompt");
    expect(editingState.submitLabel).toBe("save and rerun");
    expect(editingState.placeholder).toBe("edit message");
    expect(editingState.editingMessageId).toBe("message-1");

    const unsupportedState = buildConversationComposerBridgeState({
      ...emptyStateInput(),
      imageInputUnsupported: true,
    });
    expect(unsupportedState.attachmentInputDisabled).toBe(false);
  });

  it("maps route-owned image attachments to the public ConversationView composer DTO", () => {
    const mapped = mapChatComposerImageAttachments([{
      id: "a",
      filename: "a.webp",
      previewUrl: "blob:a",
      sizeBytes: 7,
      contentType: "image/webp",
    }]);

    expect(mapped).toEqual([{
      id: "a",
      filename: "a.webp",
      previewUrl: "blob:a",
      sizeBytes: 7,
      contentType: "image/webp",
    }]);
  });

  it("uses concise dictionary placeholders for direct chat turns", () => {
    expect(dictionary.zh.messageInputPlaceholder).toBe("描述下一步要做什么...");
    expect(dictionary.en.messageInputPlaceholder).toBe("Describe the next step...");
    expect(dictionary.zh.sessionBusyPlaceholder).toBe("输入后排队，当前轮结束后自动发出");
    expect(dictionary.en.sessionBusyPlaceholder).toBe("Type to queue; it sends after this turn");
    expect(dictionary.zh.sessionBusyQueuePlaceholder).toBe("输入将排队，本轮结束后自动发送");
    expect(dictionary.en.sessionBusyQueuePlaceholder).toBe("Input queues and sends automatically when the turn ends");
    expect(dictionary.zh.messageInputPlaceholder).not.toContain("当前会话");
    expect(dictionary.en.messageInputPlaceholder).not.toContain("current session");
  });

  it("disables duplicate submission while the initial acknowledgement is pending", () => {
    const state = buildConversationComposerBridgeState({
      ...emptyStateInput(),
      submitPending: true,
      sessionBusy: false,
      sessionStopping: false,
      value: "",
    });

    expect(state.actionMode).toBe("stop");
    expect(state.disabled).toBe(true);
    expect(state.actionDisabled).toBe(true);
    expect(state.submitPending).toBe(true);
    expect(state.stopPending).toBe(false);
    expect(state.pending).toBe(true);
    expect(state.placeholder).toBe("message");
  });

  it("keeps the stop affordance visible while the server confirms the stop", () => {
    const pendingState = buildConversationComposerBridgeState({
      ...emptyStateInput(),
      sessionBusy: true,
      stopPending: true,
      sessionStopping: false,
      value: "hello",
    });
    expect(pendingState.actionMode).toBe("stop");
    expect(pendingState.pending).toBe(true);
    expect(pendingState.actionDisabled).toBe(true);

    const stoppingState = buildConversationComposerBridgeState({
      ...emptyStateInput(),
      sessionBusy: true,
      stopPending: true,
      sessionStopping: true,
      value: "hello",
    });
    expect(stoppingState.actionMode).toBe("stop");
    expect(stoppingState.pending).toBe(true);
    expect(stoppingState.actionDisabled).toBe(true);
    expect(stoppingState.placeholder).toBe("message");

    const stoppingEmptyState = buildConversationComposerBridgeState({
      ...emptyStateInput(),
      sessionBusy: true,
      sessionStopping: true,
      value: "",
    });
    expect(stoppingEmptyState.actionMode).toBe("stop");
    expect(stoppingEmptyState.pending).toBe(true);
    expect(stoppingEmptyState.actionDisabled).toBe(true);

    const recoveredState = buildConversationComposerBridgeState({
      ...emptyStateInput(),
      sessionBusy: false,
      sessionStopping: false,
      stopPending: false,
      value: "retry after stop failure",
    });
    expect(recoveredState.actionMode).toBe("send");
    expect(recoveredState.pending).toBe(false);
    expect(recoveredState.actionDisabled).toBe(false);
  });

  it("disables the composer while submit is pending during a busy session", () => {
    const state = buildConversationComposerBridgeState({
      ...emptyStateInput(),
      submitPending: true,
      sessionBusy: true,
      value: "queued",
    });

    expect(state.disabled).toBe(true);
    expect(state.actionMode).toBe("stop");
  });

  it("keeps image capability guidance quiet unless the model is explicitly unsupported", () => {
    expect(buildComposerImageInputGuidance({
      attachmentCount: 0,
      queuedUntilTurnEnds: true,
      imageInputSupport: null,
      modelLabel: "model-x",
      lang: "zh",
    })).toBe("");
    expect(buildComposerImageInputGuidance({
      attachmentCount: 1,
      queuedUntilTurnEnds: true,
      imageInputSupport: null,
      modelLabel: "model-x",
      lang: "zh",
    })).toBe("本轮运行中：图片会随发送一起排队，点发送后本轮结束即自动发出。");
    expect(buildComposerImageInputGuidance({
      attachmentCount: 1,
      queuedUntilTurnEnds: true,
      imageInputSupport: true,
      modelLabel: "model-x",
      lang: "en",
    })).toBe("This turn is still running: the image queues when you send; it goes out as soon as the turn ends.");
    expect(buildComposerImageInputGuidance({
      attachmentCount: 1,
      queuedUntilTurnEnds: false,
      imageInputSupport: null,
      modelLabel: "model-x",
      lang: "zh",
    })).toBe("");
    expect(buildComposerImageInputGuidance({
      attachmentCount: 1,
      queuedUntilTurnEnds: false,
      imageInputSupport: true,
      modelLabel: "model-x",
      lang: "en",
    })).toBe("");
    expect(buildComposerImageInputGuidance({
      attachmentCount: 1,
      queuedUntilTurnEnds: false,
      imageInputSupport: false,
      modelLabel: "model-x",
      lang: "zh",
    })).toBe("model-x 明确不支持图像输入，无法发送图片。");
  });

  it("keeps the empty-draft gate out of the bridge action lock", () => {
    expect(bridgeSource).toContain("composerActionDisabled={composer.actionDisabledByState}");
    expect(bridgeSource).not.toContain("composerActionDisabled={composer.actionDisabled}");
  });

  it("marks the primary Chat composer as the Codex variant", () => {
    expect(bridgeSource).toContain('composerVariant="codex"');
  });

  it("keeps structural locks in the bridge action state", () => {
    expect(buildConversationComposerBridgeState({ ...emptyStateInput(), readOnly: true, value: "draft" }).actionDisabledByState).toBe(true);
    expect(buildConversationComposerBridgeState({ ...emptyStateInput(), submitPending: true, value: "draft" }).actionDisabledByState).toBe(true);
    const stopState = buildConversationComposerBridgeState({ ...emptyStateInput(), sessionBusy: true, value: "draft", stopPending: true });
    expect(stopState.actionMode).toBe("stop");
    expect(stopState.actionDisabledByState).toBe(true);
    const readyState = buildConversationComposerBridgeState({ ...emptyStateInput(), value: "draft" });
    expect(readyState.actionDisabled).toBe(false);
    expect(readyState.actionDisabledByState).toBe(false);
  });

  it("forwards the read-only disabled state to retry and version actions with its reason", () => {
    expect(bridgeSource).toContain("regenerateDisabled={composer.disabled || props.regenerateDisabled}");
    expect(bridgeSource).toContain("branchVersionSwitchDisabled={composer.disabled || props.branchVersionSwitchDisabled}");
    expect(bridgeSource).toContain("retryTurnDisabled={composer.disabled || props.retryTurnDisabled}");
    expect(bridgeSource).toContain("readOnlyReason={composer.readOnly ? composer.placeholder : undefined}");
  });

  it("blocks ordinary send and continue in an explicitly unbound model state while keeping the draft", () => {
    const sendState = buildConversationComposerBridgeState({
      ...emptyStateInput(),
      modelSetupBlocked: true,
      value: "保留的草稿",
    });
    expect(sendState.value).toBe("保留的草稿");
    expect(sendState.actionMode).toBe("send");
    expect(sendState.disabled).toBe(false);
    expect(sendState.actionDisabled).toBe(true);
    expect(sendState.actionDisabledByState).toBe(true);
    expect(sendState.attachmentInputDisabled).toBe(false);

    const continueState = buildConversationComposerBridgeState({
      ...emptyStateInput(),
      continueAvailable: true,
      modelSetupBlocked: true,
    });
    expect(continueState.actionMode).toBe("continue");
    expect(continueState.disabled).toBe(false);
    expect(continueState.actionDisabled).toBe(true);
    expect(continueState.actionDisabledByState).toBe(true);
  });

  it("keeps the structural stop state available while an unbound session is busy", () => {
    const busyEmptyState = buildConversationComposerBridgeState({
      ...emptyStateInput(),
      modelSetupBlocked: true,
      sessionBusy: true,
      value: "",
    });
    expect(busyEmptyState.actionMode).toBe("stop");
    expect(busyEmptyState.disabled).toBe(false);
    expect(busyEmptyState.actionDisabled).toBe(false);
    expect(busyEmptyState.actionDisabledByState).toBe(false);

    const busyDraftState = buildConversationComposerBridgeState({
      ...emptyStateInput(),
      modelSetupBlocked: true,
      sessionBusy: true,
      value: "保留草稿",
    });
    expect(busyDraftState.value).toBe("保留草稿");
    expect(busyDraftState.actionMode).toBe("stop");
    expect(busyDraftState.disabled).toBe(false);
    expect(busyDraftState.actionDisabledByState).toBe(false);
  });

  it("keeps normal send semantics when model setup is not explicitly blocked", () => {
    const ready = buildConversationComposerBridgeState({ ...emptyStateInput(), value: "正常发送" });
    expect(ready.disabled).toBe(false);
    expect(ready.actionDisabled).toBe(false);
    expect(ready.actionDisabledByState).toBe(false);
  });

  it("forwards the session workspace root through the props spread", () => {
    // sessionWorkspacePath rides the ConversationViewProps-derived spread into
    // LazyConversationView; listing it as bridge-managed would silently drop
    // the workspace root and keep markdown file links inert.
    expect(bridgeSource).not.toContain('"sessionWorkspacePath"');
    expect(bridgeSource).toContain("<LazyConversationView");
    expect(bridgeSource).toContain("{...props}");
  });
});

function emptyStateInput() {
  return {
    imageAttachments: [],
    imageInputUnsupported: false,
    interruptGuidancePending: false,
    labels,
    references: [],
    safeGuidancePending: false,
    sessionBusy: false,
    sessionId: "session-1",
    sessionStopping: false,
    stopPending: false,
    submitPending: false,
    value: "",
  };
}
