/**
 * Conversation composer primary-action pure resolution (claim: composer action state).
 * Pure: no React / DOM.
 */
export type ComposerActionMode = "send" | "stop" | "continue" | string;

export function resolveComposerActionMode(composerActionMode?: ComposerActionMode | null) {
  return composerActionMode ?? "send";
}

export function resolveComposerActionDisabled(input: {
  actionMode: ComposerActionMode;
  composerActionDisabled?: boolean;
  composerDisabled: boolean;
  composerValue: string;
  hasAttachments: boolean;
  hasReferences: boolean;
  hasContinueHandler?: boolean;
}) {
  if (input.actionMode === "continue") {
    return input.composerDisabled
      || input.composerActionDisabled === true
      || !input.hasContinueHandler;
  }
  if (input.composerActionDisabled !== undefined) {
    return input.composerActionDisabled;
  }
  if (input.actionMode === "stop") {
    return input.composerDisabled;
  }
  return input.composerDisabled
    || (!input.composerValue.trim() && !input.hasAttachments && !input.hasReferences);
}

export function resolveComposerActionLabels(input: {
  actionMode: ComposerActionMode;
  stopLabel?: string;
  continueLabel?: string;
  submitLabel?: string;
  stopPendingLabel?: string;
  continuePendingLabel?: string;
  submitPendingLabel?: string;
  fallbackStop: string;
  fallbackSend: string;
  fallbackStopPending: string;
  fallbackSendPending: string;
  /** The stop request RPC is in flight (callers pass their stopping state). */
  stopPendingActive?: boolean;
  /** A submit awaiting acknowledgement, including the first optimistic turn. */
  submitPendingActive?: boolean;
}) {
  const isStop = input.actionMode === "stop";
  const isContinue = input.actionMode === "continue";
  // Optimistic execution ownership can appear before submit acknowledgement.
  // Only a stop source means stopping; a submit source always means sending.
  const submitting = input.submitPendingActive === true && input.stopPendingActive !== true;
  return {
    actionLabel: isStop
      ? (input.stopLabel ?? input.fallbackStop)
      : isContinue
        ? (input.continueLabel ?? "Continue task")
        : (input.submitLabel ?? input.fallbackSend),
    pendingLabel: input.stopPendingActive
      ? (input.stopPendingLabel ?? input.fallbackStopPending)
      : submitting
      ? (input.submitPendingLabel ?? input.fallbackSendPending)
      : isStop
      ? (input.stopPendingLabel ?? input.fallbackStopPending)
      : isContinue
        ? (input.continuePendingLabel ?? "Continuing…")
        : (input.submitPendingLabel ?? input.fallbackSendPending),
  };
}

export type ComposerPrimaryAction = "send" | "stop" | "continue" | "steer" | "queue";

/** One primary control; execution ownership and draft delivery stay distinct. */
export function resolveComposerPrimaryAction(input: {
  actionMode: ComposerActionMode;
  composerValue: string;
  hasAttachments: boolean;
  hasReferences: boolean;
  inputLocked?: boolean;
}): ComposerPrimaryAction {
  const hasDraft = Boolean(input.composerValue.trim()) || input.hasAttachments || input.hasReferences;
  if (input.actionMode === "stop") {
    // A locked composer cannot queue or steer a draft; keep stop as the only
    // primary action even when an old draft remains visible.
    if (!hasDraft || input.inputLocked) return "stop";
    // ZCode parity (default "queue" interaction behavior): the round primary
    // button queues the draft while a turn runs. Immediate steering stays on
    // Ctrl/Cmd+Enter and the queued row's steer action, never the primary.
    return "queue";
  }
  return input.actionMode === "continue" && !hasDraft ? "continue" : "send";
}

export function resolveComposerEditMode(input: {
  modeNotice?: string | null;
  modeTargetPreview?: string | null;
  turnErrorMessage?: string | null;
  compactPreview: (value: string, maxLength?: number) => string;
  failureNotice: string;
}) {
  const editModeActive = Boolean(input.modeNotice);
  return {
    editModeActive,
    targetPreview: editModeActive ? input.compactPreview(input.modeTargetPreview ?? "", 96) : "",
    failureNote: editModeActive && input.turnErrorMessage ? input.failureNotice : "",
  };
}

export function resolveComposerPrimaryActionFlags(input: {
  actionMode: ComposerActionMode;
  editModeActive: boolean;
}) {
  const primaryActionIsEditSubmit = input.actionMode === "send" && input.editModeActive;
  return {
    primaryActionIsEditSubmit,
    runningGuidanceActionsEnabled: input.actionMode === "stop",
  };
}

export type ComposerEnterDelivery = "none" | "send" | "continue" | "queue" | "steer";

/**
 * Composer Enter delivery (claim: composer action state). ZCode parity with
 * the default "queue" interaction behavior: while a turn runs, bare Enter
 * queues the draft and Ctrl/⌘+Enter steers it into the running turn. When the
 * steer channel cannot carry the payload (no handler, or attachments/
 * references riding the draft) the modifier falls back to queueing instead of
 * dropping the message. Idle Enter sends or continues according to the
 * selected action mode. Shift (newline), alt, and IME composition stay
 * guarded. Pure: no React / DOM.
 */
export function resolveComposerEnterDelivery(input: {
  key: string;
  shiftKey: boolean;
  ctrlKey: boolean;
  metaKey: boolean;
  altKey: boolean;
  isComposing: boolean;
  actionMode: ComposerActionMode;
  canDeliverImmediately: boolean;
}): ComposerEnterDelivery {
  if (input.isComposing || input.key !== "Enter" || input.shiftKey || input.altKey) {
    return "none";
  }
  if (input.actionMode === "stop") {
    return (input.ctrlKey || input.metaKey) && input.canDeliverImmediately ? "steer" : "queue";
  }
  if (input.actionMode === "continue") {
    return "continue";
  }
  return "send";
}

/**
 * Fallback Esc→stop yield decision (claim: composer action state). The composer
 * keydown handler consumes Escape for ghost dismiss, slash suggestions, and
 * reference typeahead first; only when none of those surfaces claims the key
 * and the event is still pristine may Escape stop the running turn. IME
 * composition also yields: Escape cancels the composing text, it never stops.
 * Pure: no React / DOM.
 */
export function shouldStopComposerOnEscape(input: {
  key: string;
  defaultPrevented: boolean;
  composing: boolean;
  actionMode: ComposerActionMode;
  hasStopHandler: boolean;
  ghostVisible?: boolean;
  slashSuggestionsOpen?: boolean;
  referenceTypeaheadOpen?: boolean;
}) {
  if (input.key !== "Escape" || input.defaultPrevented || input.composing) {
    return false;
  }
  if (input.actionMode !== "stop" || !input.hasStopHandler) {
    return false;
  }
  return !input.ghostVisible && !input.slashSuggestionsOpen && !input.referenceTypeaheadOpen;
}

export function resolveComposerGuidanceUi(input: {
  runningGuidanceActionsEnabled: boolean;
  composerValue: string;
  composerDisabled: boolean;
  safeGuidancePending: boolean;
  interruptGuidancePending: boolean;
  queueCount?: number;
  hasAttachments?: boolean;
  hasReferences?: boolean;
}) {
  const queueCount = input.queueCount ?? 0;
  const guidanceDraftReady = Boolean(input.composerValue.trim());
  const showQueuePrimary = input.runningGuidanceActionsEnabled && (
    guidanceDraftReady || input.hasAttachments || input.hasReferences || queueCount > 0
  );
  const guidanceActionDisabled =
    !showQueuePrimary
    || input.composerDisabled
    || input.safeGuidancePending
    || input.interruptGuidancePending;
  return {
    guidanceDraftReady,
    guidanceActionDisabled,
    showSafeGuidanceAction: showQueuePrimary,
    showQueuePrimary,
    queuePrimaryIsImmediate: input.runningGuidanceActionsEnabled && !guidanceDraftReady && queueCount > 0,
  };
}
