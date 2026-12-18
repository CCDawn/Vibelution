import { MoreHorizontal, Power } from "lucide-react";
import { useState } from "react";

import {
  VButton,
  VCommandPalette,
  VComposerApprovalCard,
  VConfirmDialog,
  VContextualHint,
  VDialog,
  VDropdownMenu,
  VHoverCard,
  VNativeButton,
  VPopover,
  VRouteLinkButton,
  VToastProvider,
  VTooltip,
  VWorkbenchPowerMenu,
  useVToast,
} from "../../../components/vui";
import { ConversationTurnModelControl } from "../../../components/conversation/ConversationTurnModelControl";
import { ConversationModelControlTrigger } from "../../../components/conversation/ConversationModelControlTrigger";
import { ConversationTurnNavigator } from "../../../components/conversation/ConversationTurnNavigator";
import {
  ConversationModelCandidateList,
  type ConversationModelCandidateGroup,
} from "../../../components/conversation/ConversationModelCandidateList";
import type { SessionLlmModelOption } from "../../../api/types";
import { VuiPreviewCard } from "../VuiPreviewCard";
import { VuiPreviewSection } from "../VuiPreviewSection";

const turnModelChoices: SessionLlmModelOption[] = [
  {
    modelId: "qwen3-max", modelRef: "qwen3-max", model: "qwen3-max", label: "Qwen3 Max",
    providerId: "dashscope", providerLabel: "DashScope", providerKind: "openai", apiKeyConfigured: true, missingApiKey: false,
    supportsReasoningEffort: true, reasoningEffortValues: ["low", "medium", "high"],
    reasoningEffortOptions: [], defaultReasoningEffort: "medium", isDefault: true,
  },
  {
    modelId: "deepseek-v3.2", modelRef: "deepseek-v3.2", model: "deepseek-v3.2", label: "DeepSeek V3.2",
    providerId: "deepseek", providerLabel: "DeepSeek", providerKind: "openai", apiKeyConfigured: true, missingApiKey: false,
    supportsReasoningEffort: false, reasoningEffortValues: [], reasoningEffortOptions: [],
    defaultReasoningEffort: "", isDefault: false,
  },
  {
    modelId: "glm-5.3", modelRef: "glm-5.3", model: "glm-5.3", label: "GLM-5.3",
    providerId: "bigmodel", providerLabel: "BigModel", providerKind: "anthropic", apiKeyConfigured: true, missingApiKey: false,
    supportsReasoningEffort: true, reasoningEffortValues: ["low", "medium", "high"],
    reasoningEffortOptions: [], defaultReasoningEffort: "high", isDefault: false,
  },
];

const previewModelCandidateGroups: ConversationModelCandidateGroup[] = [
  {
    groupKey: "dashscope",
    groupLabel: "DashScope",
    items: [
      { key: "qwen3-max", label: "Qwen3 Max", title: "dashscope/qwen3-max" },
      { key: "qwen3-turbo", label: "Qwen3 Turbo", title: "dashscope/qwen3-turbo" },
    ],
  },
  {
    groupKey: "deepseek",
    groupLabel: "DeepSeek",
    items: [
      { key: "deepseek-v3.2", label: "DeepSeek V3.2", title: "deepseek/deepseek-v3.2" },
      {
        key: "deepseek-r1",
        label: "DeepSeek R1",
        title: "deepseek/deepseek-r1",
        reason: "该服务尚未配置 API Key",
      },
    ],
  },
];

function ConversationModelCandidateListPreview() {
  const [query, setQuery] = useState("");
  const [selectedKey, setSelectedKey] = useState("qwen3-max");
  const needle = query.trim().toLowerCase();
  const groups = needle
    ? previewModelCandidateGroups
      .map((group) => ({
        ...group,
        items: group.items.filter((row) => row.label.toLowerCase().includes(needle)),
      }))
      .filter((group) => group.items.length > 0)
    : previewModelCandidateGroups;
  return (
    <ConversationModelCandidateList
      lang="zh"
      groups={groups}
      selectedKey={selectedKey}
      query={query}
      onQueryChange={setQuery}
      defaultExpandedGroupKeys={["dashscope"]}
      onSelect={setSelectedKey}
      listLabel="模型候选列表预览"
      searchLabel="搜索模型"
      emptyLabel="没有匹配的模型"
    />
  );
}

function ToastPreview() {
  const { toast } = useVToast();
  return (
    <div className="flex flex-wrap gap-2">
      <VButton variant="secondary" onPress={() => toast("已复制到剪贴板", { tone: "success" })}>
        成功提示
      </VButton>
      <VButton variant="secondary" onPress={() => toast("复制失败", { tone: "danger" })}>
        失败提示
      </VButton>
    </div>
  );
}

export function InteractiveCatalog() {
  const [turnIndex, setTurnIndex] = useState(3);
  const [dialogOpen, setDialogOpen] = useState(false);
  const [confirmOpen, setConfirmOpen] = useState(false);
  const [paletteOpen, setPaletteOpen] = useState(false);
  const [approvalDecision, setApprovalDecision] = useState("");
  const [modelParameters, setModelParameters] = useState({ contextWindow: 64000, reasoningEffort: "medium" });
  const [modelTriggerOpen, setModelTriggerOpen] = useState(false);

  return (
    <VuiPreviewSection title="Interactive">
      <VuiPreviewCard name="VComposerApprovalCard" className="col-span-full">
        {approvalDecision ? <><p role="status">{approvalDecision}（仅预览）</p><VButton onClick={() => setApprovalDecision("")}>重新预览</VButton></> :
          <VComposerApprovalCard lang="zh" title="允许更新助理设置吗？" description="将本次选择保存为助理设置。"
            fullPreview="更新助理设置\n仅本次调用；此示例不会写入真实设置。" risk="设置变更" scope="仅本次调用"
            pending={false} approveDisabled={false} rejectDisabled={false}
            onApprove={() => setApprovalDecision("已允许本次")} onReject={() => setApprovalDecision("已拒绝")} />}
      </VuiPreviewCard>
      <VuiPreviewCard name="ConversationTurnNavigator" className="col-span-full">
        <div className="@container/conversation relative h-64 w-full">
          <ConversationTurnNavigator
            entries={Array.from({ length: 120 }, (_, index) => ({
              turnIndex: index, anchorRowIndex: index, userRowKey: `preview-user-${index}`,
              assistantRowKey: `preview-assistant-${index}`, label: `跳转到第 ${index + 1} 轮`,
              userPreviewText: `第 ${index + 1} 轮：优化对话阅读体验`,
              assistantPreviewText: "左侧短横线导航，悬停查看摘要，点击定位；窄屏隐藏。",
              isRunning: false,
            }))}
            currentIndex={turnIndex} ariaLabel="示例会话轮次导航" onNavigate={(entry) => setTurnIndex(entry.turnIndex)}
          />
          <p className="pl-14 pt-4" role="status">当前第 {turnIndex + 1} 轮 · 拖窄容器可验证导航隐藏</p>
          <VButton className="ml-14 mt-4" onPress={() => setTurnIndex(119)}>定位第 120 轮</VButton>
        </div>
      </VuiPreviewCard>
      <VuiPreviewCard name="ConversationModelControlTrigger">
        <VPopover
          open={modelTriggerOpen}
          onOpenChange={setModelTriggerOpen}
          aria-label="模型入口预览"
          trigger={<ConversationModelControlTrigger label="Qwen3 Max · 中" open={modelTriggerOpen} aria-label="模型入口预览" />}
        >
          <p>共享模型入口的展开状态；此预览不修改模型设置。</p>
        </VPopover>
      </VuiPreviewCard>
<VuiPreviewCard name="ConversationModelCandidateList">
<ConversationModelCandidateListPreview />
</VuiPreviewCard>
      <VuiPreviewCard name="ConversationTurnModelControl">
        <ConversationTurnModelControl
          sessionId="preview-session"
          agentId="preview-agent"
          configRevision={1}
          model={turnModelChoices[0]}
          contextWindow={modelParameters.contextWindow}
          maxContextWindow={128000}
          currentReasoningEffort={modelParameters.reasoningEffort}
          onSave={setModelParameters}
        />
      </VuiPreviewCard>
      <VuiPreviewCard name="VRouteLinkButton">
        <VRouteLinkButton to="/agents">打开</VRouteLinkButton>
      </VuiPreviewCard>
      <VuiPreviewCard name="VNativeButton">
        <VNativeButton className="border border-vui-border-subtle bg-vui-control-muted px-3 py-1.5 text-vui-xs font-semibold text-vui-fg-primary">确认</VNativeButton>
      </VuiPreviewCard>
      <VuiPreviewCard name="VTooltip">
        <VTooltip content="知识包">
          <VButton variant="secondary">悬停</VButton>
        </VTooltip>
      </VuiPreviewCard>
      <VuiPreviewCard name="VHoverCard">
        <VHoverCard
          content={
            <>
              <p>知识包摘要：近 7 天新增 12 条证据。</p>
              <p className="mt-2 text-vui-fg-secondary">停留查看关键状态，移开即收起。</p>
            </>
          }
        >
          <VButton variant="secondary">悬停预览</VButton>
        </VHoverCard>
      </VuiPreviewCard>
      <VuiPreviewCard name="VContextualHint">
        <VContextualHint label="详情" content="知识包" />
      </VuiPreviewCard>
      <VuiPreviewCard name="VToastProvider">
        <VToastProvider closeLabel="关闭提示">
          <ToastPreview />
        </VToastProvider>
      </VuiPreviewCard>
      <VuiPreviewCard name="VDropdownMenu">
        <VDropdownMenu
          aria-label="更多操作"
          trigger={<VButton isIconOnly aria-label="更多操作" icon={<MoreHorizontal size={16} />} />}
          items={[{ id: "rename", label: "重命名", onSelect: () => undefined }, { id: "remove", label: "移除", danger: true, onSelect: () => undefined }]}
        />
      </VuiPreviewCard>
      <VuiPreviewCard name="VPopover">
        <VPopover aria-label="筛选" trigger={<VButton variant="secondary">筛选</VButton>}>
          <VNativeButton className="px-2 py-1 text-vui-xs text-vui-fg-primary">已验证</VNativeButton>
        </VPopover>
      </VuiPreviewCard>
      <VuiPreviewCard name="VDialog">
        <VButton variant="secondary" onPress={() => setDialogOpen(true)}>打开</VButton>
        <VDialog open={dialogOpen} onOpenChange={setDialogOpen} title="实验协议" />
      </VuiPreviewCard>
      <VuiPreviewCard name="VConfirmDialog">
        <VButton variant="danger" onPress={() => setConfirmOpen(true)}>移除</VButton>
        <VConfirmDialog
          open={confirmOpen}
          onOpenChange={setConfirmOpen}
          title="移除项目"
          cancelLabel="取消"
          confirmLabel="移除"
          tone="danger"
          onConfirm={() => setConfirmOpen(false)}
        />
      </VuiPreviewCard>
      <VuiPreviewCard name="VWorkbenchPowerMenu">
        <VWorkbenchPowerMenu
          labels={{ menu: "运行", restart: "重启", stop: "停止", forceStop: "强制停止" }}
          variant="labeled"
          triggerIcon={<Power size={15} />}
          onAction={() => undefined}
        />
      </VuiPreviewCard>
      <VuiPreviewCard name="VCommandPalette">
        <VButton variant="secondary" onPress={() => setPaletteOpen(true)}>打开命令面板</VButton>
        <VCommandPalette
          open={paletteOpen}
          onOpenChange={setPaletteOpen}
          items={[
            { id: "cmd:current", group: "命令", label: "前往当前任务", onRun: () => undefined },
            {
              id: "question:SCI-001",
              group: "题目",
              label: "SCI-001",
              detail: "What makes prime numbers so special?",
              onRun: () => undefined,
            },
          ]}
          labels={{
            searchPlaceholder: "搜索题目或命令…",
            emptyTitle: "没有匹配项",
            hint: "↑↓ 选择 · Enter 执行 · Esc 关闭",
          }}
        />
      </VuiPreviewCard>
    </VuiPreviewSection>
  );
}
