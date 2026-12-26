import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";

import {
  fetchAgentCapabilitySnapshot,
  probeAgentCapabilities,
  type AgentCapabilityGap,
  type AgentCapabilitySnapshot,
  type AgentCapabilityTemplateId,
  type AgentCapabilityTool,
} from "../../api/agentCapabilities";
import { updateAgent } from "../../api/agents";
import type { AgentConfigWorkspaceAgent } from "../../api/types";
import {
  VButton,
  VCheckbox,
  VConfirmDialog,
  VDialog,
  VStatusChip,
  VSurface,
} from "../../components/vui";
import type { AgentToolPolicyDraft } from "./agentRouteDraftModel";
import {
  listCapabilityToolsForAllowlistDraft,
  stageCapabilityToolsInAllowlistDraft,
} from "./agentCapabilityToolDraft";
import { capabilityQueryKey, toolStateLabel, toolStateTone, WebToolDiagnostics } from "./WebToolDiagnostics";
import styles from "./AgentCapabilityEntryPanel.styles";

type AgentCapabilityEntryPanelProps = {
  agentId: string;
  agentName: string;
  lang: "zh" | "en";
  toolPolicyDraft: AgentToolPolicyDraft;
  toolPolicyDraftDirty?: boolean;
  applyBlockedReason?: string;
  onApplied: (agent: AgentConfigWorkspaceAgent, templateId: string) => void;
  onStageMissingTools: (tools: readonly AgentCapabilityTool[]) => void;
};

function label(lang: "zh" | "en", zh: string, en: string) {
  return lang === "zh" ? zh : en;
}

function templateTitle(snapshot: AgentCapabilitySnapshot | undefined, templateId: string, lang: "zh" | "en") {
  const template = snapshot?.templates.find((item) => item.id === templateId);
  if (!template) return templateId || label(lang, "未选择", "Not selected");
  return label(lang, template.label, template.labelEn);
}

function permissionTierLabel(value: string, lang: "zh" | "en") {
  const normalized = String(value || "").trim().toLowerCase();
  if (!normalized) return "";
  const labels: Record<string, [string, string]> = {
    low: ["低权限", "Low access"],
    medium: ["中权限", "Medium access"],
    high: ["高权限", "High access"],
  };
  const pair = labels[normalized];
  return pair ? label(lang, pair[0], pair[1]) : value;
}

function accessValueLabel(value: string, lang: "zh" | "en") {
  const normalized = String(value || "").trim().toLowerCase();
  if (!normalized) return "-";
  const zh: Record<string, string> = {
    none: "禁止",
    restricted: "受限",
    full: "完全允许",
    inherit: "沿用全局",
    controlled: "受控",
    workspace: "仅工作区内",
  };
  const en: Record<string, string> = {
    none: "Off",
    restricted: "Restricted",
    full: "Allowed",
    inherit: "Inherit",
    controlled: "Controlled",
    workspace: "Workspace only",
  };
  return (lang === "zh" ? zh : en)[normalized] ?? value;
}

function permissionPresetLabel(value: string, lang: "zh" | "en") {
  const normalized = String(value || "").trim().toLowerCase();
  if (!normalized) return "-";
  const zh: Record<string, string> = {
    request_approval: "请求批准",
    auto_review: "自动审查",
    full_access: "完全访问",
  };
  const en: Record<string, string> = {
    request_approval: "Request approval",
    auto_review: "Auto review",
    full_access: "Full access",
  };
  return (lang === "zh" ? zh : en)[normalized] ?? value;
}

function probeStatusLabel(status: string, lang: "zh" | "en") {
  const labels: Record<string, [string, string]> = {
    pass: ["通过", "Passed"],
    warn: ["需留意", "Needs attention"],
    fail: ["未通过", "Failed"],
  };
  const pair = labels[status] ?? [status, status];
  return label(lang, pair[0], pair[1]);
}

function executableProbeStatusLabel(status: string, lang: "zh" | "en") {
  const labels: Record<string, [string, string]> = {
    ok: ["版本已确认", "Version verified"],
    missing: ["缺失", "Missing"],
    timeout: ["检查超时", "Timed out"],
    error: ["检查失败", "Check failed"],
  };
  const pair = labels[status] ?? [status, status];
  return label(lang, pair[0], pair[1]);
}

function probeCheckLabel(checkId: string, snapshot: AgentCapabilitySnapshot | undefined, lang: "zh" | "en") {
  if (checkId.startsWith("executable:")) {
    const executableId = checkId.slice("executable:".length);
    const executable = snapshot?.environment.executables.find((item) => item.id === executableId);
    return `${label(lang, "命令", "Command")} ${executable?.label || executableId}`;
  }
  const labels: Record<string, [string, string]> = {
    workspace_readable: ["工作区可读", "Workspace readable"],
    workspace_writable: ["工作区可写", "Workspace writable"],
    policy_network: ["网络访问", "Network access"],
    policy_write_scope: ["可写目录", "Writable folders"],
  };
  const pair = labels[checkId];
  return pair ? label(lang, pair[0], pair[1]) : checkId;
}

function gapTitle(gap: AgentCapabilityGap, lang: "zh" | "en") {
  if (gap.code === "executable_missing") {
    return gap.detail
      ? label(lang, `缺少 ${gap.detail}`, `Missing ${gap.detail}`)
      : label(lang, "缺少本机命令", "Missing local command");
  }
  if (gap.toolName) return gap.toolName;
  const labels: Record<string, [string, string]> = {
    workspace_missing: ["工作区不存在", "Workspace missing"],
    workspace_unreadable: ["工作区不可读", "Workspace unreadable"],
    workspace_readonly: ["工作区不可写", "Workspace is read-only"],
    policy_network_disabled: ["网络访问已关闭", "Network access is off"],
    policy_write_scope_missing: ["未设置可写目录", "No writable folder set"],
  };
  const pair = labels[gap.code];
  return pair ? label(lang, pair[0], pair[1]) : gap.code;
}

function gapDetail(gap: AgentCapabilityGap) {
  if (gap.code === "executable_missing") return "";
  if (gap.code === "policy_network_disabled" || gap.code === "policy_write_scope_missing") return "";
  return gap.detail || "";
}

function gapAdvice(gap: AgentCapabilityGap, lang: "zh" | "en") {
  const advice: Record<string, [string, string]> = {
    open_tool_center: [
      "到工具中心确认该工具已登记、启用并可用，然后重新检查。",
      "Check in the Tool Center that this tool is registered, enabled, and available, then check again.",
    ],
    fix_dependency: [
      "先补齐该工具需要的运行依赖，然后重新检查。",
      "Install or repair the dependency this tool needs, then check again.",
    ],
    review_permissions: [
      "到该 Agent 的配置里单独审查工具权限；应用能力模板不会自动授予权限。",
      "Review this Agent's configuration or tool permissions separately. Applying a template grants nothing.",
    ],
    install_dependency: [
      "安装缺失的本机命令并确认已加入 PATH，然后再运行一次本机检查。",
      "Install the missing local command, make sure it is on PATH, then check this machine again.",
    ],
    review_workspace: [
      "检查 Agent 工作区路径是否存在，以及当前进程的读取或写入权限。",
      "Check that the Agent workspace exists and that this process can read or write it.",
    ],
  };
  const pair = advice[gap.actionKind] ?? [
    "检查对应配置项后重新检查。",
    "Review the related setting and check again.",
  ];
  return label(lang, pair[0], pair[1]);
}

function formatBytes(value: number | null | undefined) {
  if (typeof value !== "number" || !Number.isFinite(value) || value < 0) return "-";
  if (value < 1024) return `${value} B`;
  const units = ["KB", "MB", "GB", "TB"];
  let amount = value / 1024;
  let index = 0;
  while (amount >= 1024 && index < units.length - 1) {
    amount /= 1024;
    index += 1;
  }
  return `${amount >= 10 ? amount.toFixed(0) : amount.toFixed(1)} ${units[index]}`;
}

function formatCapturedAt(value: string, lang: "zh" | "en") {
  if (!value) return "-";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return date.toLocaleString(lang === "zh" ? "zh-CN" : "en-US", { hour12: false });
}

export function AgentCapabilityEntryPanel({
  agentId,
  agentName,
  lang,
  toolPolicyDraft,
  toolPolicyDraftDirty = false,
  applyBlockedReason = "",
  onApplied,
  onStageMissingTools,
}: AgentCapabilityEntryPanelProps) {
  const queryClient = useQueryClient();
  const [open, setOpen] = useState(false);
  const [selectedTemplateId, setSelectedTemplateId] = useState<AgentCapabilityTemplateId | "">("");
  const [confirmingTemplateId, setConfirmingTemplateId] = useState<AgentCapabilityTemplateId | "">("");
  const [selectedDraftTools, setSelectedDraftTools] = useState<Set<string>>(() => new Set());
  const [actionMessage, setActionMessage] = useState("");

  useEffect(() => {
    setSelectedTemplateId("");
    setConfirmingTemplateId("");
    setSelectedDraftTools(new Set());
    setActionMessage("");
    setOpen(false);
  }, [agentId]);

  const snapshotQuery = useQuery({
    queryKey: capabilityQueryKey(agentId, selectedTemplateId),
    queryFn: ({ signal }) => fetchAgentCapabilitySnapshot(agentId, {
      templateId: selectedTemplateId || undefined,
      signal,
    }),
    enabled: Boolean(agentId),
    staleTime: 5_000,
    retry: false,
  });
  const snapshot = snapshotQuery.data;

  useEffect(() => {
    if (selectedTemplateId || !snapshot) return;
    const initial = snapshot.appliedTemplateId || snapshot.recommendedTemplateId;
    if (initial) setSelectedTemplateId(initial);
  }, [selectedTemplateId, snapshot]);

  const selectedTemplate = snapshot?.templates.find(item => item.id === selectedTemplateId) ?? null;
  const appliedTemplateId = snapshot?.appliedTemplateId || "";
  const diagnostic = snapshot?.diagnostics[0] ?? null;
  const candidateDiffers = Boolean(selectedTemplateId && selectedTemplateId !== appliedTemplateId);
  const pendingApplyTemplate = snapshot?.templates.find(item => item.id === confirmingTemplateId) ?? null;
  const draftCandidateTools = listCapabilityToolsForAllowlistDraft(
    toolPolicyDraft,
    diagnostic?.tools ?? [],
  );
  const selectedDraftToolList = draftCandidateTools.filter((tool) => selectedDraftTools.has(tool.name));
  const draftPlan = stageCapabilityToolsInAllowlistDraft(toolPolicyDraft, selectedDraftToolList);
  const allDraftCandidatesSelected = Boolean(
    draftCandidateTools.length
    && draftCandidateTools.every((tool) => selectedDraftTools.has(tool.name)),
  );
  const hasSelectedDraftTools = selectedDraftToolList.length > 0;
  const emptyAllowedToolsDraft = !toolPolicyDraft.allowedTools.some((name) => String(name || "").trim());

  useEffect(() => {
    setSelectedDraftTools(new Set());
  }, [selectedTemplateId]);

  const probeMutation = useMutation({
    mutationFn: () => probeAgentCapabilities(
      agentId,
      selectedTemplateId || snapshot?.diagnosticTemplateId || "general",
    ),
    onSuccess: (nextSnapshot) => {
      queryClient.setQueryData(
        capabilityQueryKey(agentId, nextSnapshot.diagnosticTemplateId),
        nextSnapshot,
      );
      setActionMessage(
        label(lang, "本机检查已完成，没有调用 Agent 工具，也没有发起网络请求。", "Machine check finished without running Agent tools or making network requests."),
      );
    },
  });

  const applyMutation = useMutation({
    mutationFn: async (templateId: AgentCapabilityTemplateId) => {
      if (!snapshot) throw new Error(label(lang, "能力快照尚未加载。", "Capability snapshot is not loaded."));
      const updated = await updateAgent(agentId, {
        metadata: { capabilityTemplateId: templateId },
        expectedUpdatedAt: snapshot.authority.updatedAt,
        expectedConfigRevision: snapshot.authority.configRevision,
      });
      return { updated, templateId };
    },
    onSuccess: ({ updated, templateId }) => {
      setConfirmingTemplateId("");
      setSelectedTemplateId(templateId);
      setActionMessage(label(
        lang,
        `已保存“${templateTitle(snapshot, templateId, lang)}”模板。现有工具权限保持不变。`,
        `Saved the ${templateTitle(snapshot, templateId, lang)} template. Existing tool permissions were preserved.`,
      ));
      onApplied(updated, templateId);
      void queryClient.invalidateQueries({ queryKey: ["agents", agentId, "capabilities"] });
    },
  });

  const openPanel = () => {
    setOpen(true);
    void snapshotQuery.refetch();
  };

  const toggleDraftTool = (name: string, selected: boolean) => {
    setSelectedDraftTools((current) => {
      const next = new Set(current);
      if (selected) next.add(name);
      else next.delete(name);
      return next;
    });
  };

  const stageSelectedDraftTools = () => {
    if (!draftPlan.additions.length) return;
    onStageMissingTools(selectedDraftToolList);
    setSelectedDraftTools(new Set());
    setOpen(false);
  };

  const activeTemplateLabel = snapshot
    ? templateTitle(snapshot, selectedTemplateId || snapshot.diagnosticTemplateId, lang)
    : "";
  const probeByExecutableId = new Map(
    (snapshot?.probe?.executables ?? []).map(item => [item.id, item] as const),
  );

  return (
    <>
      <VSurface
        as="section"
        tone="toolbar"
        padding="compact"
        className={styles.entry}
        data-vui="agent-capability-entry"
      >
        <div className={styles.entryCopy}>
          <strong>{label(lang, "能力模板与运行环境", "Capabilities & environment")}</strong>
          <span>
            {snapshot
              ? label(
                  lang,
                  `${activeTemplateLabel} · 必需工具 ${diagnostic?.readiness.requiredReady ?? 0}/${diagnostic?.readiness.requiredTotal ?? 0} 就绪 · 已读取本机环境`,
                  `${activeTemplateLabel} · required tools ${diagnostic?.readiness.requiredReady ?? 0}/${diagnostic?.readiness.requiredTotal ?? 0} ready · local environment collected`,
                )
              : snapshotQuery.isError
                ? label(lang, "暂时读不到能力与环境信息，可点开重试。", "Capabilities and environment are unavailable. Open to retry.")
                : label(lang, "正在读取工具配置、安装状态与本机环境…", "Reading tool setup, installation state, and local environment…")}
          </span>
        </div>
        <div className={styles.entryActions}>
          {snapshot && diagnostic ? (
            <VStatusChip tone={diagnostic.status === "ready" ? "success" : "warning"}>
              {diagnostic.status === "ready"
                ? label(lang, "能力齐全", "Ready")
                : label(lang, "有缺项", "Needs attention")}
            </VStatusChip>
          ) : null}
          <VButton
            type="button"
            variant="secondary"
            density="compact"
            onPress={openPanel}
            data-vui="agent-capability-open"
          >
            {label(lang, "查看能力与环境", "Review capabilities")}
          </VButton>
        </div>
      </VSurface>

      <VDialog
        open={open}
        onOpenChange={setOpen}
        size="lg"
        title={label(lang, `能力模板与运行环境 · ${agentName}`, `Capability template & environment · ${agentName}`)}
        description={label(
          lang,
          "模板只记录 Agent 的能力目标。应用模板不会授予新工具，也不会改动现有工具权限、网络访问、写入范围或审批设置。",
          "A template records the Agent's capability goal only. Applying it grants no new tools and leaves tool permissions, network access, write scope, and approvals unchanged.",
        )}
        contentClassName={styles.dialogContent}
        data-vui="agent-capability-dialog"
      >
        <div className={styles.dialogRoot}>
          {snapshotQuery.isPending && !snapshot ? (
            <p className={styles.muted}>{label(lang, "正在读取能力与环境…", "Loading capabilities and environment…")}</p>
          ) : null}
          {snapshotQuery.isError && !snapshot ? (
            <VSurface tone="card" padding="compact" className={styles.errorPanel}>
              <strong>{label(lang, "暂时无法读取能力与环境", "Unable to load capabilities and environment")}</strong>
              <p>{snapshotQuery.error instanceof Error ? snapshotQuery.error.message : String(snapshotQuery.error)}</p>
              <VButton type="button" variant="secondary" density="compact" onPress={() => { void snapshotQuery.refetch(); }}>
                {label(lang, "重试", "Retry")}
              </VButton>
            </VSurface>
          ) : null}
          {snapshot ? (
            <>
              <VSurface tone="card" padding="compact" className={styles.section} data-vui="agent-capability-templates">
                <div className={styles.sectionHeader}>
                  <div>
                    <strong>{label(lang, "1. 选择能力模板", "1. Choose a capability template")}</strong>
                    <span>
                      {label(lang, "当前已应用", "Applied")}：
                      {appliedTemplateId
                        ? templateTitle(snapshot, appliedTemplateId, lang)
                        : label(lang, "未应用（当前按推荐模板检查）", "None (checking with the recommended template)")}
                      {" · "}
                      {label(lang, "推荐", "Recommended")}：
                      {templateTitle(snapshot, snapshot.recommendedTemplateId, lang)}
                    </span>
                  </div>
                  <VStatusChip tone={diagnostic?.status === "ready" ? "success" : "warning"}>
                    {diagnostic?.status === "ready"
                      ? label(lang, "必需项齐全", "Required items ready")
                      : label(lang, "有缺项", "Gaps found")}
                  </VStatusChip>
                </div>
                <div className={styles.templateGrid}>
                  {snapshot.templates.map((template) => {
                    const selected = selectedTemplateId === template.id;
                    const applied = appliedTemplateId === template.id;
                    return (
                      <VButton
                        key={template.id}
                        type="button"
                        variant={selected ? "primary" : "secondary"}
                        density="normal"
                        className={styles.templateButton}
                        aria-pressed={selected}
                        onPress={() => {
                          setSelectedTemplateId(template.id);
                          setConfirmingTemplateId("");
                          setActionMessage("");
                          probeMutation.reset();
                        }}
                      >
                        <span className={styles.templateButtonBody}>
                          <span className={styles.templateTitleRow}>
                            <strong>{label(lang, template.label, template.labelEn)}</strong>
                            {applied ? <em>{label(lang, "已应用", "Applied")}</em> : null}
                          </span>
                          <small>{label(lang, template.summary, template.summaryEn)}</small>
                        </span>
                      </VButton>
                    );
                  })}
                </div>
                <div className={styles.applyRow}>
                  <p>
                    {label(
                      lang,
                      "选中的模板只决定下方检查哪些能力。应用前会再次确认，只保存该 Agent 的模板选择，不改动工具权限。",
                      "The selected template only decides what is checked below. Applying asks for confirmation and saves only this Agent's template choice without changing tool permissions.",
                    )}
                  </p>
                  <VButton
                    type="button"
                    variant="primary"
                    density="compact"
                    isDisabled={!candidateDiffers || Boolean(applyBlockedReason) || applyMutation.isPending}
                    onPress={() => {
                      if (selectedTemplateId) setConfirmingTemplateId(selectedTemplateId);
                    }}
                    data-vui="agent-capability-apply-candidate"
                  >
                    {label(lang, "确认并应用模板", "Review and apply")}
                  </VButton>
                </div>
                {applyBlockedReason ? <p className={styles.warningText}>{applyBlockedReason}</p> : null}
                {actionMessage ? <p className={styles.successText} role="status">{actionMessage}</p> : null}
                {applyMutation.isError && !confirmingTemplateId ? (
                  <p className={styles.errorText} role="alert">
                    {applyMutation.error instanceof Error ? applyMutation.error.message : String(applyMutation.error)}
                  </p>
                ) : null}
              </VSurface>

              <VSurface tone="card" padding="compact" className={styles.section} data-vui="agent-capability-diagnostics">
                <div className={styles.sectionHeader}>
                  <div>
                    <strong>
                      {label(lang, `2. 能力检查 · ${activeTemplateLabel}`, `2. Capability check · ${activeTemplateLabel}`)}
                    </strong>
                    <span>
                      {label(lang, "按当前工具权限和实际安装状态检查；是否可用仍由统一授权规则决定。", "Checked against current tool permissions and live installation state; the shared authorization rules decide what is allowed.")}
                    </span>
                  </div>
                  <VStatusChip tone={diagnostic?.status === "ready" ? "success" : "warning"}>
                    {label(lang, "必需", "Required")} {diagnostic?.readiness.requiredReady ?? 0}/{diagnostic?.readiness.requiredTotal ?? 0}
                    {" · "}
                    {label(lang, "推荐", "Preferred")} {diagnostic?.readiness.preferredReady ?? 0}/{diagnostic?.readiness.preferredTotal ?? 0}
                  </VStatusChip>
                </div>
                {snapshot ? (
                  <details>
                    <summary>{label(lang, "网络搜索与网页读取诊断", "Web search and page diagnostics")}</summary>
                    <WebToolDiagnostics snapshot={snapshot} lang={lang} />
                  </details>
                ) : null}
                {diagnostic?.authorizationError ? (
                  <p className={styles.warningText}>
                    {label(lang, "暂时无法完成权限检查，以下结果仅供参考：", "Permissions could not be fully evaluated; results below are for reference only:")}
                    {" "}{diagnostic.authorizationError}
                  </p>
                ) : null}
                <div className={styles.toolList}>
                  {(diagnostic?.tools ?? []).map((tool) => (
                    <div key={`${tool.role}:${tool.name}`} className={styles.toolRow}>
                      <div className={styles.toolCopy}>
                        <strong>{tool.name}</strong>
                        <span>
                          {tool.role === "required" ? label(lang, "必需", "Required") : label(lang, "推荐", "Preferred")}
                          {tool.permissionTier ? ` · ${permissionTierLabel(tool.permissionTier, lang)}` : ""}
                          {tool.registered
                            ? ` · ${tool.enabled ? label(lang, "已安装并启用", "Installed and enabled") : label(lang, "已安装未启用", "Installed but disabled")}`
                            : ` · ${label(lang, "未在工具中心登记", "Not registered in Tool Center")}`}
                        </span>
                        {tool.detail ? <small>{tool.detail}</small> : null}
                      </div>
                      <VStatusChip tone={toolStateTone(tool.state)}>{toolStateLabel(tool.state, lang)}</VStatusChip>
                    </div>
                  ))}
                </div>
                <div className={styles.gapBlock}>
                  <strong>{label(lang, "待补项目与建议", "What to fix")}</strong>
                  {diagnostic?.gaps.length ? diagnostic.gaps.map((gap, index) => (
                    <div key={`${gap.code}:${gap.toolName || gap.source}:${index}`} className={styles.gapRow}>
                      <div>
                        <strong>{gapTitle(gap, lang)}</strong>
                        {gapDetail(gap) ? <span>{gapDetail(gap)}</span> : null}
                      </div>
                      <p>{gapAdvice(gap, lang)}</p>
                    </div>
                  )) : (
                    <p className={styles.successText}>{label(lang, "没有发现缺项。", "No gaps found.")}</p>
                  )}
                </div>

                <VSurface
                  as="div"
                  tone="inset"
                  padding="compact"
                  className={styles.draftToolBlock}
                  data-vui="agent-capability-draft-tools"
                >
                  <div className={styles.draftToolHeader}>
                    <div className={styles.draftToolHeaderCopy}>
                      <strong>{label(lang, "补齐缺失工具（仅填草稿）", "Fill missing tools (draft only)")}</strong>
                      <span>
                        {label(
                          lang,
                          "只列出已安装、已启用、仅因当前允许清单未包含而被拦下的工具。勾选后会打开该 Agent 的工具配置并填入草稿；不会改动禁用清单，也不会放宽网络、审批、路径或写入范围。",
                          "Lists only installed, enabled template tools blocked solely because the allowlist does not include them yet. Selected tools open this Agent's tool editor as a draft; the blocklist, network, approvals, paths, and write scopes stay unchanged.",
                        )}
                      </span>
                    </div>
                    {draftCandidateTools.length ? (
                      <div className={styles.chips}>
                        {!allDraftCandidatesSelected ? (
                          <VButton
                            type="button"
                            variant="secondary"
                            density="compact"
                            onPress={() => setSelectedDraftTools(new Set(draftCandidateTools.map((tool) => tool.name)))}
                            data-vui="agent-capability-draft-select-all"
                          >
                            {label(lang, "全选可补齐项", "Select all")}
                          </VButton>
                        ) : null}
                        {hasSelectedDraftTools ? (
                          <VButton
                            type="button"
                            variant="secondary"
                            density="compact"
                            onPress={() => setSelectedDraftTools(new Set())}
                            data-vui="agent-capability-draft-clear"
                          >
                            {label(lang, "清空", "Clear")}
                          </VButton>
                        ) : null}
                      </div>
                    ) : null}
                  </div>

                  {draftCandidateTools.length ? (
                    <>
                      <div className={styles.draftToolList}>
                        {draftCandidateTools.map((tool) => (
                          <VCheckbox
                            key={tool.name}
                            className={styles.draftToolOption}
                            isSelected={selectedDraftTools.has(tool.name)}
                            onChange={(selected) => toggleDraftTool(tool.name, selected)}
                            data-vui="agent-capability-draft-tool"
                          >
                            <span className={styles.draftToolCopy}>
                              <strong>{tool.name}</strong>
                              <small>
                                {tool.role === "required" ? label(lang, "必需", "Required") : label(lang, "推荐", "Preferred")}
                                {tool.permissionTier ? ` · ${permissionTierLabel(tool.permissionTier, lang)}` : ""}
                                {tool.requiresExplicitAllow ? ` · ${label(lang, "需显式允许", "Explicit allow required")}` : ""}
                                {` · ${label(lang, "仅加入允许清单", "Adds to allowlist only")}`}
                              </small>
                            </span>
                          </VCheckbox>
                        ))}
                      </div>

                      <div className={styles.draftManifest} role="status">
                        <strong>{label(lang, "将加入允许清单的工具", "Tools to add to the allowlist")}</strong>
                        {draftPlan.additions.length ? (
                          <div className={styles.draftToolAdditions}>
                            {draftPlan.additions.map((name) => <code key={name}>{name}</code>)}
                          </div>
                        ) : (
                          <span>
                            {label(lang, "尚未选择。请勾选要补齐的工具，确认下面的清单后再填入草稿。", "Nothing selected. Choose the tools to fill, review the list below, then fill the draft.")}
                          </span>
                        )}
                      </div>

                      {emptyAllowedToolsDraft ? (
                        <p className={styles.probeNotice}>
                          {label(
                            lang,
                            "当前允许清单为空。保存后仅允许本次新增的工具，其他工具仍会被拒绝。",
                            "The allowlist is currently empty. After saving, only the tools added here are allowed; all other tools stay denied.",
                          )}
                        </p>
                      ) : null}
                      {toolPolicyDraftDirty ? (
                        <p className={styles.warningText}>
                          {label(
                            lang,
                            "工具配置草稿里还有未保存的修改。这里只会把所选工具加入草稿的允许清单，其他草稿内容保持不变。",
                            "The tool settings draft has unsaved changes. This only adds the selected tools to the draft allowlist and keeps every other draft field.",
                          )}
                        </p>
                      ) : null}

                      <div className={styles.draftActionRow}>
                        <p>
                          {label(
                            lang,
                            "此按钮不会保存或授权。点击后会打开该 Agent 的工具配置并填入草稿，请核对允许清单，再点击“保存工具配置”确认。",
                            "This button never saves or grants access. It opens this Agent's tool editor with a staged draft; review the allowlist, then confirm with Save tool config.",
                          )}
                        </p>
                        <VButton
                          type="button"
                          variant="primary"
                          density="compact"
                          isDisabled={!draftPlan.additions.length}
                          onPress={stageSelectedDraftTools}
                          data-vui="agent-capability-stage-tools"
                        >
                          {label(lang, "填入草稿并打开配置（不保存）", "Fill draft & open tool editor (no save)")}
                        </VButton>
                      </div>
                    </>
                  ) : (
                    <p className={styles.muted}>
                      {label(
                        lang,
                        "当前没有只靠加入允许清单就能补齐的缺项。未安装、依赖缺失、未启用，或受网络、写入、审批限制的工具，请按上方建议处理。",
                        "No gap can be fixed by allowlisting alone right now. For tools that are not installed, have missing dependencies, are disabled, or are limited by network, write, or approval rules, follow the guidance above.",
                      )}
                    </p>
                  )}
                </VSurface>
              </VSurface>

              <VSurface tone="card" padding="compact" className={styles.section} data-vui="agent-capability-environment">
                <div className={styles.sectionHeader}>
                  <div>
                    <strong>{label(lang, "3. 本机环境", "3. Local environment")}</strong>
                    <span>{label(lang, "读取时间", "Collected")}：{formatCapturedAt(snapshot.environment.capturedAt, lang)}</span>
                  </div>
                  <VButton
                    type="button"
                    variant="secondary"
                    density="compact"
                    isPending={probeMutation.isPending}
                    onPress={() => probeMutation.mutate()}
                    data-vui="agent-capability-probe"
                  >
                    {label(lang, "检查本机环境", "Check this machine")}
                  </VButton>
                </div>
                <p className={styles.probeNotice}>
                  {label(
                    lang,
                    "这项检查只确认工作区可读性和固定版本命令（如 git --version），不发网络请求、不调用 Agent 工具、不修改文件。",
                    "This check only confirms workspace readability and fixed version commands such as git --version. It makes no network requests, runs no Agent tools, and writes no files.",
                  )}
                </p>
                <div className={styles.factGrid}>
                  <div><span>{label(lang, "操作系统", "Platform")}</span><strong>{snapshot.environment.platform.system} {snapshot.environment.platform.release} · {snapshot.environment.platform.machine}</strong></div>
                  <div><span>Python / CPU</span><strong>{snapshot.environment.platform.pythonVersion} · {snapshot.environment.platform.cpuCount} {label(lang, "线程", "threads")}</strong></div>
                  <div><span>{label(lang, "内存", "Memory")}</span><strong>{snapshot.environment.memory ? `${formatBytes(snapshot.environment.memory.availableBytes)} / ${formatBytes(snapshot.environment.memory.totalBytes)}` : label(lang, "未提供", "Unavailable")}</strong></div>
                  <div><span>{label(lang, "磁盘", "Disk")}</span><strong>{snapshot.environment.workspace.freeBytes != null ? `${formatBytes(snapshot.environment.workspace.freeBytes)} ${label(lang, "可用", "free")}` : "-"}</strong></div>
                </div>
                <div className={styles.workspaceRow}>
                  <div>
                    <span>{label(lang, "Agent 工作区", "Agent workspace")}</span>
                    <code>{snapshot.environment.workspace.resolvedPath || snapshot.environment.workspace.path || "-"}</code>
                  </div>
                  <div className={styles.chips}>
                    <VStatusChip tone={snapshot.environment.workspace.exists ? "success" : "danger"}>
                      {snapshot.environment.workspace.exists ? label(lang, "存在", "Exists") : label(lang, "不存在", "Missing")}
                    </VStatusChip>
                    <VStatusChip tone={snapshot.environment.workspace.readable ? "success" : "warning"}>
                      {snapshot.environment.workspace.readable ? label(lang, "可读", "Readable") : label(lang, "不可读", "Unreadable")}
                    </VStatusChip>
                    <VStatusChip tone={snapshot.environment.workspace.writable ? "success" : "warning"}>
                      {snapshot.environment.workspace.writable ? label(lang, "可写", "Writable") : label(lang, "只读", "Read-only")}
                    </VStatusChip>
                  </div>
                </div>
                <div className={styles.executableList}>
                  {snapshot.environment.executables.map((executable) => {
                    const probed = probeByExecutableId.get(executable.id);
                    const available = probed?.available ?? executable.available;
                    const version = probed?.version || executable.version;
                    return (
                      <div key={executable.id} className={styles.executableRow}>
                        <div>
                          <strong>{executable.label}</strong>
                          <span>{version || executable.path || label(lang, "未在 PATH 中找到", "Not found in PATH")}</span>
                        </div>
                        <VStatusChip tone={available ? (probed?.status === "ok" || !probed ? "success" : "warning") : "warning"}>
                          {probed
                            ? executableProbeStatusLabel(probed.status, lang)
                            : (available ? label(lang, "存在", "Present") : label(lang, "缺失", "Missing"))}
                        </VStatusChip>
                      </div>
                    );
                  })}
                </div>
                {snapshot.probe ? (
                  <div className={styles.probeResult} data-vui="agent-capability-probe-result">
                    <strong>
                      {label(lang, "检查结果", "Check results")} · {formatCapturedAt(snapshot.probe.probedAt, lang)} · {snapshot.probe.durationMs} ms
                    </strong>
                    <div className={styles.probeChecks}>
                      {!snapshot.probe.executedAgentTools && !snapshot.probe.networkRequests && (
                        <p className={styles.muted}>{label(lang, "只检查本机环境，没有验证真实联网和工具调用。", "Local checks only. Network access and tool execution are untested.")}</p>
                      )}
                      {snapshot.probe.checks.map((check) => (
                        <div key={check.id} className={styles.probeCheck}>
                          <span>{probeCheckLabel(check.id, snapshot, lang)}</span>
                          <strong>{check.observed || "-"}</strong>
                          <VStatusChip tone={check.status === "pass" ? "success" : check.status === "fail" ? "danger" : "warning"}>
                            {probeStatusLabel(check.status, lang)}
                          </VStatusChip>
                        </div>
                      ))}
                    </div>
                  </div>
                ) : null}
                {probeMutation.isError ? (
                  <p className={styles.errorText} role="alert">
                    {probeMutation.error instanceof Error ? probeMutation.error.message : String(probeMutation.error)}
                  </p>
                ) : null}
              </VSurface>

              <VSurface tone="inset" padding="compact" className={styles.authorityNote}>
                <strong>{label(lang, "保存范围与当前权限", "What is saved & current permissions")}</strong>
                <p>
                  {label(
                    lang,
                    "应用模板只保存能力模板选择，并确认配置期间没有被其他人修改。权限来源：",
                    "Applying a template saves the template choice only and checks that the configuration was not changed elsewhere. Policy source:",
                  )}
                  {" "}{snapshot.policy.policyId || snapshot.authority.policyId || "-"}
                  {" · "}{label(lang, "权限预设", "Permission preset")}：{permissionPresetLabel(snapshot.policy.permissionPreset, lang)}
                  {" · "}{label(lang, "网络", "Network")}：{accessValueLabel(snapshot.policy.networkAccess, lang)}
                  {" · "}{label(lang, "变更", "Changes")}：{accessValueLabel(snapshot.policy.mutationAccess, lang)}
                </p>
              </VSurface>
            </>
          ) : null}
        </div>
      </VDialog>

      <VConfirmDialog
        open={Boolean(confirmingTemplateId)}
        onOpenChange={(nextOpen) => {
          if (!nextOpen && !applyMutation.isPending) setConfirmingTemplateId("");
        }}
        title={label(lang, "确认应用能力模板", "Confirm capability template")}
        description={label(
          lang,
          `只把“${pendingApplyTemplate ? label(lang, pendingApplyTemplate.label, pendingApplyTemplate.labelEn) : confirmingTemplateId}”记录为该 Agent 的能力目标，不改变现有权限。`,
          `Record only “${pendingApplyTemplate ? label(lang, pendingApplyTemplate.label, pendingApplyTemplate.labelEn) : confirmingTemplateId}” as this Agent's capability goal without changing existing permissions.`,
        )}
        confirmLabel={label(lang, "确认应用（不授予权限）", "Apply without granting permissions")}
        cancelLabel={label(lang, "取消", "Cancel")}
        confirmPending={applyMutation.isPending}
        confirmDisabled={Boolean(applyBlockedReason)}
        onCancel={() => {
          if (!applyMutation.isPending) setConfirmingTemplateId("");
        }}
        onConfirm={() => {
          if (confirmingTemplateId && !applyBlockedReason) applyMutation.mutate(confirmingTemplateId);
        }}
        size="sm"
      >
        <div className={styles.confirmBody}>
          <p>
            {label(
              lang,
              "当前工具权限、权限预设、网络访问、写入范围、变更权限与审批规则都会保留。若缺少工具，可在上方检查结果中勾选“补齐缺失工具（仅填草稿）”，打开工具配置核对后再保存。",
              "Current tool permissions, permission preset, network access, write scopes, change access, and approval rules all stay unchanged. For missing tools, select them under “Fill missing tools (draft only)” in the check results above, then review and save in the tool editor.",
            )}
          </p>
          <p>
            {label(lang, "目标 Agent", "Target Agent")}：{agentName}
            {" · "}{label(lang, "模板", "Template")}：
            {pendingApplyTemplate ? label(lang, pendingApplyTemplate.label, pendingApplyTemplate.labelEn) : "-"}
          </p>
          {applyBlockedReason ? <p className={styles.warningText}>{applyBlockedReason}</p> : null}
          {applyMutation.isError ? (
            <p className={styles.errorText} role="alert">
              {applyMutation.error instanceof Error ? applyMutation.error.message : String(applyMutation.error)}
            </p>
          ) : null}
        </div>
      </VConfirmDialog>
    </>
  );
}
