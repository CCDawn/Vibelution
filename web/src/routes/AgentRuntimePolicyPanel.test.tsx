import React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";

import type { AgentSupervisionPolicy } from "../api/types";
import { AgentRuntimePolicyPanel } from "./AgentRuntimePolicyPanel";

describe("AgentRuntimePolicyPanel", () => {
  it("keeps wake-message and supervision controls while dropping legacy delegation limits", () => {
    const markup = renderToStaticMarkup(
      <AgentRuntimePolicyPanel
        copy={{
          allowWakeMessages: "允许唤醒消息",
          communication: "通信",
          context: "上下文",
          evidenceLevel: "证据等级",
          requiresReview: "需要复核",
          resetConfig: "重置",
          reviewMode: "复核模式",
          saveRuntimePolicy: "保存",
          savingRuntimePolicy: "保存中",
          supervisionEnabled: "启用监督",
          supervisionPolicyTitle: "监督策略",
        }}
        lang="zh"
        roleLabel="实验 Agent"
        dirtyLabel="待保存"
        cleanLabel="已保存"
        isDirty={false}
        isPending={false}
        canSave
        notice={{ tone: "success", text: "保存成功" }}
        allowWakeMessages={false}
        supervisionPolicyDraft={{ supervisionEnabled: true, requiresReview: false, reviewMode: "advisory", evidenceLevel: "standard" } as AgentSupervisionPolicy}
        inboxPendingCount={2}
        groupContextEventCount={4}
        onAllowWakeMessagesChange={() => undefined}
        onUpdateSupervisionPolicy={() => undefined}
        onReset={() => undefined}
        onSave={() => undefined}
      />,
    );

    expect(markup).toContain('data-vui-recipe="settings-form-page"');
    expect(markup).toContain('data-vui="settings-form-footer"');
    expect((markup.match(/data-vui="field-row"/g) ?? []).length).toBe(5);
    expect(markup).toContain("通信 · 实验 Agent");
    expect(markup).toContain("监督策略");
    expect(markup).toContain('aria-label="重置运行策略"');
    expect(markup).toContain("允许唤醒消息");
    expect(markup).toContain("保存成功");
    expect(markup).toContain('tabindex="0"');
    expect(markup).not.toContain('type="number"');
    expect(markup).not.toContain("委派");
    expect(markup).not.toContain("允许子 Agent");
    expect(markup).not.toContain("最大并发");
    expect(markup).not.toContain("最大深度");
    expect(markup).not.toContain("上下文模式");
    expect(markup).not.toContain(">通信: 2 pending<");
    expect(markup).not.toContain("state-success");
  });
});
