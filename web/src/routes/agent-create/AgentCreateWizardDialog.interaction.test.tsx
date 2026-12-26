/** @vitest-environment happy-dom */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import React, { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, describe, expect, it, vi } from "vitest";

import { clearControlToken, seedControlTokenForTests } from "../../api/client";
import { queryKeys } from "../../api/queryKeys";
import {
  type AgentAvatarOptionsPayload,
  type AgentConfigWorkspaceAgent,
  type AgentModelChoice,
} from "../../api/types";
import { AgentCreateWizardDialog } from "./AgentCreateWizardDialog";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const jsonResponse = (payload: unknown) =>
  new Response(JSON.stringify(payload), { status: 200, headers: { "Content-Type": "application/json" } });

function modelChoice(
  overrides: Partial<AgentModelChoice> & Pick<AgentModelChoice, "modelId" | "label">,
): AgentModelChoice {
  return {
    modelRef: overrides.modelId,
    modelKey: overrides.modelId,
    upstreamId: "",
    model: overrides.label,
    providerId: "provider-a",
    providerLabel: "Provider A",
    providerKind: "vllm",
    providerBaseUrl: "https://example.invalid/v1",
    transport: "openai",
    source: "pinned",
    runtimeSelectable: true,
    availability: "available",
    verificationStatus: "verified",
    catalogStale: false,
    slotCompatibility: {},
    capabilities: {},
    apiKeyEnv: "TEST_KEY",
    apiKeyConfigured: true,
    apiKeyState: "configured",
    requiresApiKey: true,
    missingApiKey: false,
    capabilityStatus: "ready",
    capabilitySource: "catalog",
    ...overrides,
  } as AgentModelChoice;
}

const promptTemplates = [
  { promptTemplateId: "prompt-chat-default", templateId: "prompt-chat-default", name: "默认会话", category: "chat" },
];

function workspacePayload(models: AgentModelChoice[]) {
  return { agentModelChoices: models, promptTemplates };
}

const bundleLabels: Record<string, string> = {
  core: "核心工具包",
  research: "研究工具包",
  coding: "编码工具包",
};

function toolsPayload(bundleIds: string[]) {
  return {
    toolBundles: bundleIds.map((bundleId) => ({
      bundleId,
      label: bundleLabels[bundleId] ?? bundleId,
      description: `${bundleId} bundle`,
      category: "general",
      toolNames: ["grep_search_tool"],
      preferredToolNames: [],
      toolCount: 1,
      preferredToolCount: 0,
      highRiskToolCount: 0,
      explicitAllowToolCount: 0,
      riskTags: [],
    })),
  };
}

type DeferredRoute = "workspace" | "tools";

/**
 * Fetch router whose workspace/tools payloads start withheld, so test bodies
 * control exactly when the async catalog reaches the wizard — the timing the
 * normalize-defaults defect lives in.
 */
function createRouter(avatarOptions: AgentAvatarOptionsPayload = { directory: "", options: [], count: 0, modelDefault: null }) {
  const payloads: Record<DeferredRoute, unknown> = { workspace: undefined, tools: undefined };
  const resolvers: Record<DeferredRoute, Array<(response: Response) => void>> = { workspace: [], tools: [] };
  const postBodies: Array<Record<string, unknown>> = [];
  let configLanguage: "zh" | "en" = "zh";
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(typeof input === "string" ? input : input instanceof URL ? input.href : input.url);
    if (url.endsWith("/api/agents") && String(init?.method || "GET").toUpperCase() === "POST") {
      const parsed = JSON.parse(String(init?.body || "{}")) as Record<string, unknown>;
      postBodies.push(parsed);
      return jsonResponse({
        agentId: "agent-created",
        displayName: String(parsed.displayName || "Agent"),
        directSessionId: "session-created",
        primaryMode: String(parsed.primaryMode || "chat"),
        status: "active",
      });
    }
    if (url.includes("/api/agents/config-workspace")) {
      if (payloads.workspace === undefined) {
        return new Promise<Response>((resolve) => { resolvers.workspace.push(resolve); });
      }
      return jsonResponse(payloads.workspace);
    }
    if (url.includes("/api/tools")) {
      if (payloads.tools === undefined) {
        return new Promise<Response>((resolve) => { resolvers.tools.push(resolve); });
      }
      return jsonResponse(payloads.tools);
    }
    if (url.includes("/api/config/test-llm")) return jsonResponse({ ok: true, message: "" });
    if (url.includes("/api/config/bootstrap") || url.includes("/api/config/public")) {
      return jsonResponse({ language: configLanguage });
    }
    if (url.includes("/api/agents/avatar-options")) {
      return jsonResponse(avatarOptions);
    }
    return jsonResponse({});
  });
  return {
    fetchMock,
    postBodies,
    setLanguage(language: "zh" | "en") {
      configLanguage = language;
    },
    /** Respond to any held request with `payload`, and serve it to future requests. */
    setResponse(route: DeferredRoute, payload: unknown) {
      payloads[route] = payload;
      const pending = resolvers[route];
      resolvers[route] = [];
      for (const resolve of pending) resolve(jsonResponse(payload));
    },
  };
}

function buttonByText(text: string): HTMLButtonElement | null {
  const buttons = Array.from(document.querySelectorAll("button"));
  return buttons.find((button) => (button.textContent ?? "").includes(text)) ?? null;
}

function modelTriggerText(): string {
  const trigger = document.querySelector<HTMLButtonElement>('button[aria-haspopup="listbox"][aria-label="模型"]');
  return trigger ? (trigger.textContent ?? "") : "";
}

function bundleCheckbox(label: string): HTMLInputElement | null {
  const checkboxes = Array.from(document.querySelectorAll<HTMLInputElement>('input[type="checkbox"]'));
  return checkboxes.find((box) => (box.closest("label")?.textContent ?? "").includes(label)) ?? null;
}

describe("AgentCreateWizardDialog async defaults interaction", () => {
  let root: Root | null = null;
  let queryClient: QueryClient | null = null;

  afterEach(async () => {
    if (root) {
      await act(async () => {
        root?.unmount();
      });
    }
    document.body.innerHTML = "";
    root = null;
    queryClient = null;
    clearControlToken();
    vi.unstubAllGlobals();
  });

  async function flush() {
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
  }

  async function waitFor(predicate: () => boolean, message: string) {
    for (let attempt = 0; attempt < 200 && !predicate(); attempt += 1) {
      await act(async () => {
        await new Promise((resolve) => setTimeout(resolve, 10));
      });
    }
    expect(predicate(), message).toBe(true);
  }

  async function mountWizard(router: ReturnType<typeof createRouter>, options: {
    lang?: "zh" | "en";
    onClose?: () => void;
    onCreated?: (agent: AgentConfigWorkspaceAgent) => void;
    onStartConversation?: (agent: AgentConfigWorkspaceAgent) => Promise<boolean> | boolean | void;
    onOpenAdvancedConfig?: (agent: AgentConfigWorkspaceAgent) => void;
  } = {}) {
    router.setLanguage(options.lang ?? "zh");
    vi.stubGlobal("fetch", router.fetchMock);
    seedControlTokenForTests();
    queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const activeClient = queryClient;
    await act(async () => {
      activeClient.setQueryData(queryKeys.configPublic(), { language: options.lang ?? "zh" });
      root = createRoot(document.body);
      root.render(
        <QueryClientProvider client={activeClient}>
          <AgentCreateWizardDialog
            open
            onClose={options.onClose ?? (() => undefined)}
            onCreated={options.onCreated}
            onStartConversation={options.onStartConversation}
            onOpenAdvancedConfig={options.onOpenAdvancedConfig}
          />
        </QueryClientProvider>,
      );
    });
    await flush();
  }

  async function refetchWorkspace() {
    await act(async () => {
      await queryClient?.refetchQueries({ queryKey: queryKeys.agentConfigWorkspace() });
    });
    await flush();
  }

  async function refetchTools() {
    await act(async () => {
      await queryClient?.refetchQueries({ queryKey: queryKeys.tools() });
    });
    await flush();
  }

  async function typeName(value: string) {
    const input = document.querySelector<HTMLInputElement>('input[placeholder="例如：项目开发 Agent"]');
    expect(input, "display name input should render in the basic form").toBeTruthy();
    await act(async () => {
      const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")?.set;
      setter?.call(input!, value);
      input!.dispatchEvent(new Event("input", { bubbles: true }));
    });
    await flush();
  }

  async function clickButton(text: string) {
    const button = buttonByText(text);
    expect(button, `button "${text}" should render`).toBeTruthy();
    await act(async () => {
      button!.click();
    });
    await flush();
  }

  async function pickModelOption(labelPart: string) {
    const trigger = document.querySelector<HTMLButtonElement>('button[aria-haspopup="listbox"][aria-label="模型"]');
    expect(trigger, "model select trigger should render").toBeTruthy();
    await act(async () => {
      trigger!.click();
    });
    await flush();
    const option = Array.from(document.querySelectorAll<HTMLButtonElement>('button[role="option"]'))
      .find((candidate) => (candidate.textContent ?? "").includes(labelPart));
    expect(option, `model option "${labelPart}" should render`).toBeTruthy();
    await act(async () => {
      option!.click();
    });
    await flush();
  }

  async function toggleBundle(label: string) {
    const box = bundleCheckbox(label);
    expect(box, `bundle checkbox "${label}" should render`).toBeTruthy();
    await act(async () => {
      box!.click();
    });
    await flush();
  }

  const catalogBase = [
    modelChoice({ modelId: "provider-a/model-a", label: "Model Alpha" }),
    modelChoice({ modelId: "provider-a/model-b", label: "Model Beta" }),
  ];

  async function probeDefaultModel() {
    await waitFor(() => modelTriggerText().includes("Model Alpha"), "default model should be selected before probing");
    await clickButton("探测当前模型");
    await waitFor(() => modelTriggerText().includes("探测通过"), "probe should pass for the default model");
  }

  it("shows only the basic creation fields first and reveals professional settings on demand", async () => {
    const modelDefault = { filename: "model.png", path: "model.png", url: "/avatars/model.png", source: "model", sizeBytes: 20 };
    const custom = { filename: "custom.png", path: "custom.png", url: "/avatars/custom.png", source: "library", sizeBytes: 20 };
    const router = createRouter({ directory: "", options: [custom], count: 1, modelDefault });
    router.setResponse("workspace", workspacePayload(catalogBase));
    router.setResponse("tools", toolsPayload(["core"]));
    await mountWizard(router);

    const input = document.querySelector<HTMLInputElement>('input[placeholder="例如：项目开发 Agent"]');
    expect(input?.labels?.item(0)?.textContent).toBe("Agent 名称");
    expect(document.querySelector('button[aria-label="使用位置"]')).toBeTruthy();
    await waitFor(() => modelTriggerText().includes("Model Alpha"), "the default model should be ready in the basic form");
    await waitFor(() => Boolean(bundleCheckbox("核心工具包")), "capability templates should render in the basic form");
    expect(buttonByText("下一步")).toBeNull();
    expect(buttonByText("上一步")).toBeNull();
    expect(buttonByText("高级设置")?.getAttribute("aria-expanded")).toBe("false");
    expect(document.querySelector('[aria-label="提示词"]')).toBeNull();
    expect(buttonByText("更换头像")).toBeNull();
    expect(document.querySelector('[role="listbox"][aria-label="头像图库"]')).toBeNull();
    expect(document.body.textContent).toContain("默认权限范围");
    expect(document.body.textContent).toContain("私人读写");
    expect(document.body.textContent).not.toContain("工作目录");
    expect(document.body.textContent).not.toContain("Working directory");

    await clickButton("高级设置");
    expect(buttonByText("高级设置")?.getAttribute("aria-expanded")).toBe("true");
    expect(document.querySelector('button[aria-label="服务商"]')).toBeTruthy();
    expect(buttonByText("探测全部已配密钥（2）")).toBeTruthy();
    expect(document.querySelector('[aria-label="提示词"]')).toBeTruthy();
    await waitFor(() => Boolean(document.querySelector('img[src="/avatars/model.png"]')), "model avatar should render in advanced settings");
    expect(buttonByText("更换头像")?.getAttribute("aria-expanded")).toBe("false");
    expect(document.querySelector('[role="listbox"][aria-label="头像图库"]')).toBeNull();

    await clickButton("更换头像");
    const choice = document.querySelector<HTMLButtonElement>('[role="option"][aria-label="custom.png"]');
    expect(choice).toBeTruthy();
    await act(async () => { choice?.click(); });
    expect(choice?.getAttribute("aria-selected")).toBe("true");
    await clickButton("收起图库");
    expect(document.querySelector('[role="listbox"][aria-label="头像图库"]')).toBeNull();
    expect(document.querySelector('img[src="/avatars/custom.png"]')).toBeTruthy();

    await clickButton("更换头像");
    await clickButton("使用模型默认");
    expect(document.querySelector('img[src="/avatars/model.png"]')).toBeTruthy();
  });

  it("keeps backfilling untouched fields after the user types before the catalog arrives (defect ⑥)", async () => {
    const router = createRouter();
    await mountWizard(router);

    // Keystrokes land while the async catalog is still in flight.
    await typeName("我的研究助手");

    // Catalog and tool registry arrive late; defaults must still apply.
    router.setResponse("workspace", workspacePayload(catalogBase));
    router.setResponse("tools", toolsPayload(["core", "research"]));
    const nameInput = document.querySelector<HTMLInputElement>('input[placeholder="例如：项目开发 Agent"]');
    expect(nameInput?.value).toBe("我的研究助手");

    await waitFor(() => modelTriggerText().includes("Model Alpha"), "default model should auto-fill despite the earlier keystroke");
    await waitFor(() => Boolean(bundleCheckbox("核心工具包")), "tool bundle grid should render");
    expect(bundleCheckbox("核心工具包")?.checked).toBe(true);
    expect(bundleCheckbox("研究工具包")?.checked).toBe(false);
    await probeDefaultModel();
    expect(buttonByText("创建 Agent")?.disabled).toBe(false);
  });

  it("keeps a user-selected valid model when refreshed defaults arrive later", async () => {
    const router = createRouter();
    await mountWizard(router);
    router.setResponse("workspace", workspacePayload(catalogBase));
    router.setResponse("tools", toolsPayload(["core"]));
    await waitFor(() => modelTriggerText().includes("Model Alpha"), "default model should arrive first");

    await pickModelOption("Model Beta");
    expect(modelTriggerText()).toContain("Model Beta");

    // Late catalog refresh: the default would still be Model Alpha, and the
    // user-picked Model Beta must survive it. Gamma keeps the payload distinct
    // so the query actually produces new data.
    router.setResponse("workspace", workspacePayload([
      ...catalogBase,
      modelChoice({ modelId: "provider-a/model-c", label: "Model Gamma" }),
    ]));
    await refetchWorkspace();
    await waitFor(() => modelTriggerText().includes("Model Beta"), "user-picked model should survive the late refresh");
    expect(modelTriggerText()).not.toContain("Model Gamma");
  });

  it("keeps the user's tool-bundle selection when the registry refreshes later", async () => {
    const router = createRouter();
    await mountWizard(router);
    router.setResponse("workspace", workspacePayload(catalogBase));
    router.setResponse("tools", toolsPayload(["core", "research"]));
    await waitFor(() => Boolean(bundleCheckbox("核心工具包")), "tool bundle grid should render");

    expect(bundleCheckbox("核心工具包")?.checked).toBe(true);
    await toggleBundle("研究工具包");
    expect(bundleCheckbox("研究工具包")?.checked).toBe(true);

    // Registry refresh adds a bundle; the empty-selection default fill must
    // not clobber the user's picks.
    router.setResponse("tools", toolsPayload(["core", "research", "coding"]));
    await refetchTools();
    await waitFor(() => Boolean(bundleCheckbox("编码工具包")), "newly published bundle should appear");
    expect(bundleCheckbox("核心工具包")?.checked).toBe(true);
    expect(bundleCheckbox("研究工具包")?.checked).toBe(true);
    expect(bundleCheckbox("编码工具包")?.checked).toBe(false);
  });

  it("replaces a user-picked model that later turns out unavailable with the default", async () => {
    const router = createRouter();
    await mountWizard(router);
    router.setResponse("workspace", workspacePayload(catalogBase));
    router.setResponse("tools", toolsPayload(["core"]));
    await waitFor(() => modelTriggerText().includes("Model Alpha"), "default model should arrive first");

    await pickModelOption("Model Beta");
    expect(modelTriggerText()).toContain("Model Beta");

    // Spec-expected behavior (archive plan 2026-07-19:81): a field-level
    // default may replace the user's model when the late catalog proves it
    // unusable, so creation stays possible instead of stuck disabled.
    router.setResponse("workspace", workspacePayload([
      modelChoice({ modelId: "provider-a/model-a", label: "Model Alpha" }),
      modelChoice({
        modelId: "provider-a/model-b",
        label: "Model Beta",
        missingApiKey: true,
        apiKeyConfigured: false,
        apiKeyState: "missing",
      }),
    ]));
    await refetchWorkspace();
    await waitFor(() => modelTriggerText().includes("Model Alpha"), "unavailable pick should be replaced by the default");
    expect(modelTriggerText()).not.toContain("Model Beta");
    expect(document.body.textContent).not.toContain("当前模型不可用");
  });

  it("creates from the single basic form with default permissions and keeps the advanced entry", async () => {
    const router = createRouter();
    router.setResponse("workspace", workspacePayload(catalogBase));
    router.setResponse("tools", toolsPayload(["core"]));
    const onOpenAdvancedConfig = vi.fn();
    const onStartConversation = vi.fn();
    await mountWizard(router, { onOpenAdvancedConfig, onStartConversation });
    await waitFor(() => Boolean(bundleCheckbox("核心工具包")), "capability templates should be ready");
    await typeName("我的助手");
    await probeDefaultModel();

    const createButton = buttonByText("创建 Agent");
    expect(createButton?.disabled).toBe(false);
    await clickButton("创建 Agent");
    await waitFor(() => Boolean(buttonByText("继续高级配置")), "creation success actions should render");

    expect(router.postBodies).toHaveLength(1);
    const payload = router.postBodies[0]!;
    expect(payload.displayName).toBe("我的助手");
    expect(payload.primaryMode).toBe("chat");
    expect(payload.llmBindings).toEqual({ dialogue: { modelId: "provider-a/model-a" } });
    expect(payload.promptTemplateId).toBe("prompt-chat-default");
    expect(payload.personaProfile).toEqual({});
    expect(payload.taskProfile).toEqual({});
    expect(payload.toolPolicy).toEqual({
      allowedTools: ["grep_search_tool"],
      preferredTools: [],
      readScopes: ["private"],
      writeScopes: ["private"],
      networkAccess: "controlled",
      mutationAccess: "controlled",
      maxCallsPerTurn: 32,
    });
    expect(payload.metadata).toEqual({
      creationChannel: "agent_center",
      onboardingStatus: "complete",
      onboardingMissing: [],
      creationToolBundleIds: ["core"],
    });
    expect(payload).not.toHaveProperty("workingDirectory");
    expect(payload).not.toHaveProperty("cwd");
    expect(payload).not.toHaveProperty("permissionPreset");
    expect(onStartConversation).not.toHaveBeenCalled();

    await clickButton("继续高级配置");
    expect(onOpenAdvancedConfig).toHaveBeenCalledTimes(1);
    expect((onOpenAdvancedConfig.mock.calls[0]?.[0] as { agentId?: string })?.agentId).toBe("agent-created");
  });

  it("keeps role and responsibility fields in the basic form for non-chat presets", async () => {
    const router = createRouter();
    router.setResponse("workspace", workspacePayload(catalogBase));
    router.setResponse("tools", toolsPayload(["core", "research", "collaboration"]));
    await mountWizard(router);
    expect(document.querySelector('input[placeholder="必填，例如 research_reviewer"]')).toBeNull();
    await clickButton("研究协作");
    await waitFor(
      () => Boolean(document.querySelector('input[placeholder="必填，例如 research_reviewer"]')),
      "role fields should appear after applying the non-chat preset",
    );
    const role = document.querySelector<HTMLInputElement>('input[placeholder="必填，例如 research_reviewer"]');
    expect(role?.value).toBe("research_assistant");
    const textareas = Array.from(document.querySelectorAll<HTMLTextAreaElement>("textarea"));
    expect(textareas.some((area) => area.value.includes("证据优先"))).toBe(true);
    expect(textareas.some((area) => area.value.includes("研究、资料核验"))).toBe(true);
    expect(buttonByText("高级设置")?.getAttribute("aria-expanded")).toBe("false");
    expect(modelTriggerText()).toContain("Model Alpha");
  });

  it("renders the simplified form and advanced toggle in English", async () => {
    const router = createRouter();
    router.setResponse("workspace", workspacePayload(catalogBase));
    router.setResponse("tools", toolsPayload(["core"]));
    await mountWizard(router, { lang: "en" });
    const input = document.querySelector<HTMLInputElement>('input[placeholder="e.g. Project development Agent"]');
    const inputId = input?.getAttribute("id");
    expect(inputId).toBeTruthy();
    expect(document.querySelector(`label[for="${inputId}"]`)?.textContent).toBe("Agent name");
    expect(buttonByText("Advanced settings")?.getAttribute("aria-expanded")).toBe("false");
    expect(document.querySelector('[aria-label="Prompt"]')).toBeNull();
    expect(buttonByText("Create Agent")).toBeTruthy();
    expect(buttonByText("Cancel")).toBeTruthy();
    expect(document.body.textContent).toContain("Default permission scope");
    expect(document.body.textContent).not.toContain("默认权限范围");

    await clickButton("Advanced settings");
    expect(buttonByText("Advanced settings")?.getAttribute("aria-expanded")).toBe("true");
    expect(document.querySelector('button[aria-label="Provider"]')).toBeTruthy();
    expect(buttonByText("Probe all keyed (2)")).toBeTruthy();
    expect(document.querySelector('[aria-label="Prompt"]')).toBeTruthy();
    expect(document.body.textContent).not.toContain("提示词");
  });

  it("guards dirty exit and lets the user keep editing or discard", async () => {
    const router = createRouter();
    router.setResponse("workspace", workspacePayload(catalogBase));
    router.setResponse("tools", toolsPayload(["core"]));
    const onClose = vi.fn();
    await mountWizard(router, { onClose });
    await waitFor(() => modelTriggerText().includes("Model Alpha"), "default model should arrive");
    await typeName("未保存助手");

    await clickButton("取消");
    expect(document.body.textContent).toContain("放弃本次填写？");
    expect(onClose).not.toHaveBeenCalled();

    await clickButton("继续填写");
    expect(document.body.textContent).not.toContain("放弃本次填写？");
    expect(document.querySelector<HTMLInputElement>('input[placeholder="例如：项目开发 Agent"]')?.value).toBe("未保存助手");
    expect(onClose).not.toHaveBeenCalled();

    await clickButton("取消");
    await clickButton("放弃并关闭");
    expect(onClose).toHaveBeenCalledTimes(1);
  });
});
