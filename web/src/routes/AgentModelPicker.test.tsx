import React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";

import type { AgentModelChoice } from "../api/types";
import {
  AgentModelPicker,
  agentModelChoiceDisabledReason,
  expandedAgentModelProviderIds,
  filterUsableProviderCandidates,
  groupAgentModelCandidates,
  hasUsableProviderChannel,
} from "./AgentModelPicker";
import candidateListSource from "../components/conversation/ConversationModelCandidateList.tsx?raw";
import pickerSource from "./AgentModelPicker.tsx?raw";
import pickerStyles from "./AgentModelPicker.styles";

function candidate(
  modelRef: string,
  label: string,
  overrides: Partial<AgentModelChoice> = {},
): AgentModelChoice {
  const [providerId, modelKey] = modelRef.split("/");
  return {
    modelId: modelRef,
    modelRef,
    modelKey,
    upstreamId: modelKey,
    label,
    model: modelKey,
    providerId,
    providerLabel: providerId === "ai-pixel" ? "Ai-Pixel" : providerId,
    providerKind: "openai",
    providerBaseUrl: "https://relay.example/v1",
    transport: "responses",
    source: "discovered",
    runtimeSelectable: false,
    availability: "observed",
    verificationStatus: "unverified",
    catalogStale: false,
    providerStatus: "reachable",
    providerHealthy: true,
    slotCompatibility: { dialogue: { allowed: true, reasonCode: "" } },
    capabilities: {},
    apiKeyEnv: "",
    apiKeyConfigured: true,
    apiKeyState: "configured",
    requiresApiKey: false,
    missingApiKey: false,
    capabilityStatus: "unknown",
    capabilitySource: "unknown",
    ...overrides,
  };
}

const candidates = [
  candidate("ai-pixel/gpt-5.6-luna", "Luna", {
    reasoningEffortValues: ["low", "high"],
  }),
  candidate("ai-pixel/gpt-5.6-sol", "Sol", {
    source: "pinned",
    runtimeSelectable: true,
    availability: "pinned",
  }),
  candidate("ai-pixel/gpt-5.6-terra", "Terra"),
  candidate("ai-pixel/image2", "Image 2", {
    slotCompatibility: {
      dialogue: { allowed: false, reasonCode: "non_dialogue_model" },
    },
  }),
];

describe("AgentModelPicker", () => {
  it("renders a closed trigger with the selected model via a compact VPopover host", () => {
    const html = renderToStaticMarkup(
      <AgentModelPicker
        candidates={candidates}
        slot={{ slot: "dialogue", label: "对话", description: "", required: true }}
        selectedModelRef="ai-pixel/gpt-5.6-sol"
        disabled={false}
        pendingModelRef=""
        configDraftDirty={false}
        agentDraftDirty={false}
        onSelectPinned={() => undefined}
        onPromote={() => undefined}
      />,
    );

    expect(html).toContain("Sol");
    expect(html).toContain('aria-haspopup="dialog"');
    expect(pickerSource).toContain("<VPopover");
    expect(pickerSource).toContain("onOpenChange={handleOpenChange}");
    expect(pickerSource).not.toContain("createPortal(");
    expect(pickerStyles.dialogContent).toContain("352px");
    expect(pickerStyles.dialogContent).toContain("100dvh");
  });

  it("localizes the promote confirmation title for English mode", () => {
    expect(pickerSource).toContain('title={lang === "zh" ? "添加并使用模型" : "Add and use model"}');
    const html = renderToStaticMarkup(
      <AgentModelPicker
        lang="en"
        candidates={candidates}
        slot={{ slot: "dialogue", label: "dialogue", description: "", required: true }}
        selectedModelRef="ai-pixel/gpt-5.6-sol"
        disabled={false}
        pendingModelRef=""
        configDraftDirty={false}
        agentDraftDirty={false}
        onSelectPinned={() => undefined}
        onPromote={() => undefined}
      />,
    );
    expect(html).toContain('aria-label="Select dialogue"');
  });

  it("groups one relay's models and keeps observed and incompatible rows visible in grouping", () => {
    const groups = groupAgentModelCandidates(candidates, "dialogue", "");
    expect(groups).toHaveLength(1);
    expect(groups[0]?.providerLabel).toBe("Ai-Pixel");
    expect(groups[0]?.items.map((item) => item.label)).toEqual([
      "Image 2",
      "Luna",
      "Sol",
      "Terra",
    ]);
    expect(agentModelChoiceDisabledReason(candidates[0]!, "dialogue", false)).toBe("");
    expect(agentModelChoiceDisabledReason(candidates[3]!, "dialogue", false)).toContain("对话模型");
  });

  it("searches canonical identity and preserves provider grouping", () => {
    const groups = groupAgentModelCandidates(candidates, "dialogue", "terra");
    expect(groups).toHaveLength(1);
    expect(groups[0]?.providerId).toBe("ai-pixel");
    expect(groups[0]?.items.map((item) => item.modelRef)).toEqual([
      "ai-pixel/gpt-5.6-terra",
    ]);
  });

  it("starts provider groups collapsed and gives search a temporary disclosure state", () => {
    const groups = groupAgentModelCandidates(candidates, "dialogue", "");
    expect([...expandedAgentModelProviderIds(groups, "", new Set(), new Set())]).toEqual([]);
    expect([...expandedAgentModelProviderIds(groups, "", new Set(["ai-pixel"]), new Set())])
      .toEqual(["ai-pixel"]);
    expect([...expandedAgentModelProviderIds(groups, "luna", new Set(), new Set())])
      .toEqual(["ai-pixel"]);
    expect([...expandedAgentModelProviderIds(groups, "luna", new Set(["ai-pixel"]), new Set(["ai-pixel"]))])
      .toEqual([]);
    expect([...expandedAgentModelProviderIds(groups, "", new Set(["ai-pixel"]), new Set(["ai-pixel"]))])
      .toEqual(["ai-pixel"]);
  });

  it("delegates provider disclosure to the shared candidate list", () => {
    // Disclosure groups, hidden panels and keyboard traversal have one owner
    // now: ConversationModelCandidateList. The picker keeps grouping, search
    // and disable reasons, and must not fork its own list body again.
    expect(candidateListSource).toContain("aria-expanded={groupExpanded}");
    expect(candidateListSource).toContain("aria-controls={groupPanelId}");
    expect(candidateListSource).toContain("hidden={!groupExpanded}");
    expect(candidateListSource).toContain("expandedModelCandidateGroupKeys(");
    expect(pickerSource).toContain("<ConversationModelCandidateList");
  });

  it("blocks promotion while either owning draft is dirty", () => {
    const discovered = candidates[0]!;
    expect(agentModelChoiceDisabledReason(discovered, "dialogue", true)).toBe(
      "请先保存或放弃未保存修改",
    );
    expect(agentModelChoiceDisabledReason(candidates[1]!, "dialogue", true)).toBe("");
  });

  it("hides broken provider channels from the menu entirely", () => {
    const broken = candidate("bad-relay/gpt-broken", "Broken", {
      providerStatus: "auth_failed",
      providerHealthy: false,
    });
    const missingKey = candidate("no-key-relay/gpt-nokey", "NoKey", {
      missingApiKey: true,
      providerStatus: "not_discovered",
      providerHealthy: false,
    });
    const mixed = [...candidates, broken, missingKey];

    expect(hasUsableProviderChannel(broken)).toBe(false);
    const filtered = filterUsableProviderCandidates(mixed);
    expect(filtered.map((item) => item.providerId)).not.toContain("bad-relay");
    expect(filtered.map((item) => item.providerId)).not.toContain("no-key-relay");

    const groups = groupAgentModelCandidates(filtered, "dialogue", "");
    expect(groups.map((group) => group.providerId)).toEqual(["ai-pixel"]);
    expect(groups.some((group) => group.providerId === "bad-relay")).toBe(false);
  });

  it("keeps the selected trigger label when its provider channel is broken", () => {
    const brokenSelected = candidate("bad-relay/gpt-broken", "Broken", {
      source: "pinned",
      runtimeSelectable: true,
      availability: "pinned",
      providerStatus: "auth_failed",
      providerHealthy: false,
    });
    const html = renderToStaticMarkup(
      <AgentModelPicker
        candidates={[...candidates, brokenSelected]}
        slot={{ slot: "dialogue", label: "对话", description: "", required: true }}
        selectedModelRef="bad-relay/gpt-broken"
        disabled={false}
        pendingModelRef=""
        configDraftDirty={false}
        agentDraftDirty={false}
        onSelectPinned={() => undefined}
        onPromote={() => undefined}
      />,
    );

    expect(html).toContain("Broken");
    expect(html).toContain("bad-relay");
    expect(html).not.toContain("选择模型");
  });

  it("keeps healthy provider groups untouched beside filtered ones", () => {
    const broken = candidate("bad-relay/gpt-broken", "Broken", {
      providerStatus: "discovery_failed",
      providerHealthy: false,
    });
    const legacyUndefined = candidate("legacy-relay/gpt-legacy", "Legacy", {
      providerStatus: undefined,
      providerHealthy: undefined,
    });
    const groups = groupAgentModelCandidates(
      filterUsableProviderCandidates([...candidates, broken, legacyUndefined]),
      "dialogue",
      "",
    );

    expect(groups.map((group) => group.providerId)).toEqual(["ai-pixel", "legacy-relay"]);
    expect(groups[0]?.items.map((item) => item.label)).toEqual([
      "Image 2",
      "Luna",
      "Sol",
      "Terra",
    ]);
  });
});
