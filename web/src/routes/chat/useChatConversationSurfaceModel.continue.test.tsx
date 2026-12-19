// @vitest-environment happy-dom
import React, { act } from "react";
import { createRoot } from "react-dom/client";
import { describe, expect, it, vi } from "vitest";
import {
  useChatConversationSurfaceModel,
  type ChatConversationSurfaceModelInput,
} from "./useChatConversationSurfaceModel";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

describe("ordinary workbench continuation wiring", () => {
  it.each([
    [false, false, true],
    [true, false, false],
    [false, true, false],
  ])("routes the handler through composerChrome (finance=%s, companion=%s)", async (financeSurface, verifiedCompanionMode, enabled) => {
    const host = document.createElement("div");
    document.body.append(host);
    const root = createRoot(host);
    const continueTurn = vi.fn();
    let handler: (() => void) | undefined;
    let stopPendingLabel: string | undefined;
    function Harness() {
      const model = useChatConversationSurfaceModel({
        activeSessionId: "session-a",
        detail: { id: "session-a", title: "stopped", currentPhase: "ready", messages: [] },
        lang: "zh",
        t: (key: string) => key === "stopPending" ? "终止中" : key,
        loadEarlierSessionMessagesMutation: { isPending: false },
        regenerateMutation: { isPending: false },
        switchHeadMutation: { isPending: false },
        composerFocusRequest: { sessionId: "session-a", signal: "" },
        companionConversationComposer: { attachmentInputDisabled: false },
        handleContinueTurn: continueTurn,
        financeSurface,
        verifiedCompanionMode,
      } as unknown as ChatConversationSurfaceModelInput);
      handler = model?.composerChrome.onContinueTurn;
      stopPendingLabel = model?.composerChrome.stopPendingLabel;
      return <button disabled={!handler} onClick={handler}>Continue</button>;
    }
    try {
      await act(() => root.render(<Harness />));
      expect(handler).toBe(enabled ? continueTurn : undefined);
      expect(stopPendingLabel).toBe("正在停止");
      await act(() => host.querySelector("button")!.click());
      expect(continueTurn).toHaveBeenCalledTimes(enabled ? 1 : 0);
    } finally {
      await act(() => root.unmount());
      host.remove();
    }
  });

  it.each([
    { readOnly: true, disabled: true },
    { readOnly: false, disabled: false },
    { readOnly: false, archiveState: { status: "archived", source: "session_archive" }, disabled: false },
  ])("gates message rewriting actions on detail.readOnly", async ({ disabled, ...detailPatch }) => {
    const host = document.createElement("div");
    document.body.append(host);
    const root = createRoot(host);
    let flags: {
      branchVersionSwitchDisabled: boolean | undefined;
      regenerateDisabled: boolean | undefined;
      retryTurnDisabled: boolean | undefined;
    } = { branchVersionSwitchDisabled: undefined, regenerateDisabled: undefined, retryTurnDisabled: undefined };
    function Harness() {
      const model = useChatConversationSurfaceModel({
        activeSessionId: "session-a",
        detail: { id: "session-a", title: "session", currentPhase: "ready", messages: [], ...detailPatch },
        lang: "zh",
        t: (key: string) => key,
        loadEarlierSessionMessagesMutation: { isPending: false },
        regenerateMutation: { isPending: false },
        switchHeadMutation: { isPending: false },
        composerFocusRequest: { sessionId: "session-a", signal: "" },
        companionConversationComposer: { attachmentInputDisabled: false },
        financeSurface: false,
        verifiedCompanionMode: false,
      } as unknown as ChatConversationSurfaceModelInput);
      flags = {
        branchVersionSwitchDisabled: model?.turnActions.branchVersionSwitchDisabled,
        regenerateDisabled: model?.turnActions.regenerateDisabled,
        retryTurnDisabled: model?.turnActions.retryTurnDisabled,
      };
      return null;
    }
    try {
      await act(() => root.render(<Harness />));
      expect(flags).toEqual({
        branchVersionSwitchDisabled: disabled,
        regenerateDisabled: disabled,
        retryTurnDisabled: disabled,
      });
    } finally {
      await act(() => root.unmount());
      host.remove();
    }
  });
});
