import { describe, expect, it } from "vitest";

import type { LauncherAssistantModelChoice } from "../../api/launcherAssistant";
import {
  launcherAssistantErrorPresentation,
  launcherAssistantErrorText,
  launcherAssistantMenuPlacement,
  launcherAssistantModelChoiceUsable,
  launcherAssistantModelSetupState,
} from "./launcherAssistantModel";

const READY: LauncherAssistantModelChoice = {
  modelId: "relay/ready",
  label: "Ready",
  providerLabel: "Relay",
  isDefault: false,
  providerEnabled: true,
  providerHealthy: true,
  missingApiKey: false,
  availability: "pinned",
};

describe("Launcher assistant onboarding helpers", () => {
  it("separates an unbound assistant from a bound model that cannot serve", () => {
    expect(launcherAssistantModelSetupState("", [READY])).toBe("unbound");
    expect(launcherAssistantModelSetupState("  ", undefined)).toBe("unbound");
    expect(launcherAssistantModelSetupState("relay/ready", undefined)).toBe("unknown");
    expect(launcherAssistantModelSetupState("relay/missing", [READY])).toBe("no-usable-model");
    expect(launcherAssistantModelSetupState("relay/ready", [READY])).toBe("ready");

    for (const unusable of [
      { ...READY, providerEnabled: undefined },
      { ...READY, providerEnabled: false },
      { ...READY, missingApiKey: true },
      { ...READY, providerHealthy: false },
      { ...READY, availability: "unavailable" },
      { ...READY, availability: "stale" },
    ]) {
      expect(launcherAssistantModelChoiceUsable(unusable)).toBe(false);
      expect(launcherAssistantModelSetupState(unusable.modelId, [unusable])).toBe("no-usable-model");
    }
  });

  it("keeps the assistant context menu inside every viewport edge", () => {
    expect(launcherAssistantMenuPlacement({
      x: 1000, y: 700, menuWidth: 188, menuHeight: 220, viewportWidth: 360, viewportHeight: 280,
    })).toEqual({ left: 164, top: 52 });
    expect(launcherAssistantMenuPlacement({
      x: -10, y: -20, menuWidth: 188, menuHeight: 220, viewportWidth: 360, viewportHeight: 280,
    })).toEqual({ left: 8, top: 8 });
    expect(launcherAssistantMenuPlacement({
      x: 50, y: 60, menuWidth: 0, menuHeight: 0, viewportWidth: 0, viewportHeight: 0,
    })).toEqual({ left: 8, top: 8 });
    // A menu wider than its viewport still starts at the safe margin and relies
    // on the caller's max-width clamp rather than producing a negative offset.
    expect(launcherAssistantMenuPlacement({
      x: 100, y: 100, menuWidth: 500, menuHeight: 500, viewportWidth: 320, viewportHeight: 240,
    })).toEqual({ left: 8, top: 8 });
  });

  it("turns host codes and transport failures into user-facing bilingual copy", () => {
    const cases: Array<[unknown, string, string]> = [
      [new Error("Error invoking remote method 'assistant:invoke': Error: ASSISTANT_QUIESCING"), "助理正忙，当前消息未进入对话，请稍后重试。", "The assistant is busy and the message did not enter the conversation. Try again shortly."],
      [new Error("ASSISTANT_LIFECYCLE_CLOSING"), "上次退出仍在收尾，请稍后重试。", "The previous exit is still finishing. Try again shortly."],
      [new Error("backend unreachable"), "无法连接工作台后端。", "The workbench backend could not be reached."],
      [new Error("host restarting"), "个人助理正在重新启动，请稍后重试。", "The assistant is restarting. Try again shortly."],
      [new Error("detail read failed"), "暂时无法读取对话详情。", "The conversation details could not be read."],
      [new Error("lost acknowledgement"), "未收到送达确认，请核对当前消息后重试。", "Delivery was not acknowledged. Check the message and try again."],
    ];
    for (const [error, zh, en] of cases) {
      expect(launcherAssistantErrorText(error, "zh")).toBe(zh);
      expect(launcherAssistantErrorText(error, "en")).toBe(en);
      expect(launcherAssistantErrorText(error, "zh")).not.toMatch(/ASSISTANT_|backend unreachable|host restarting|detail read failed|lost acknowledgement/);
      expect(launcherAssistantErrorText(error, "en")).not.toMatch(/ASSISTANT_|backend unreachable|host restarting|detail read failed|lost acknowledgement/);
    }
  });

  it("keeps internal diagnostics for logic without displaying unknown assistant codes", () => {
    const presentation = launcherAssistantErrorPresentation(new Error("ASSISTANT_FUTURE_FAILURE"), "zh");
    expect(presentation.diagnostic).toBe("ASSISTANT_FUTURE_FAILURE");
    expect(presentation.message).toBe("个人助理暂时无法完成此操作，请稍后重试。");
    expect(launcherAssistantErrorText(new Error("ASSISTANT_FUTURE_FAILURE"), "en"))
      .toBe("The assistant could not complete this action. Try again shortly.");
  });
});

it("offers a retry when the native launcher failed to mount", () => {
  expect(launcherAssistantErrorText(new Error("ASSISTANT_LAUNCHER_UNAVAILABLE"), "zh")).toContain("重试");
});
