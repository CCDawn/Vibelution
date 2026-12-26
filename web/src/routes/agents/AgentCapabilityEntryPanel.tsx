import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";

import {
  fetchAgentCapabilitySnapshot,
  probeAgentCapabilities,
  type AgentCapabilityGap,
  type AgentCapabilitySnapshot,
  type AgentCapabilityTemplateId,
  type AgentCapabilityTool,
  type AgentCapabilityToolState,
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
  type VStatusTone,
} from "../../components/vui";
import type { AgentToolPolicyDraft } from "./agentRouteDraftModel";
import {
  listCapabilityToolsForAllowlistDraft,
  stageCapabilityToolsInAllowlistDraft,
} from "./agentCapabilityToolDraft";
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

function capabilityQueryKey(agentId: string, templateId: string) {
  return ["agents", agentId, "capabilities", templateId] as const;
}

function templateTitle(snapshot: AgentCapabilitySnapshot | undefined, templateId: string, lang: "zh" | "en") {
  const template = snapshot?.templates.find((item) => item.id === templateId);
  if (!template) return templateId || label(lang, "未选择", "Not selected");
  return label(lang, template.label, template.labelEn);
}

function toolStateLabel(state: AgentCapabilityToolState, lang: "zh" | "en") {
  const labels: Record<string, [string, string]> = {
    ready: ["就绪", "Ready"],
    missing_registration: ["未注册", "Not registered"],
    dependency_unavailable: ["依赖缺失", "Dependency unavailable"],
    inactive_registration: ["未启用", "Inactive"],
    policy_blocked: ["策略禁止", "Blocked by policy"],
    policy_restricted: ["受策略限制", "Restricted by policy"],
    policy_not_granted: ["未授予", "Not granted"],
    approval_required: ["需审批", "Approval required"],
    policy_unavailable: ["策略不可用", "Policy unavailable"],
  };
  const pair = labels[state] ?? [state, state];
  return label(lang, pair[0], pair[1]);
}

function toolStateTone(state: AgentCapabilityToolState): VStatusTone {
  if (state === "ready") return "success";
  if (state === "policy_not_granted" || state === "approval_required") return "warning";
  if (state === "policy_blocked" || state === "policy_unavailable") return "danger";
  return "warning";
}

function gapAdvice(gap: AgentCapabilityGap, lang: "zh" | "en") {
  const advice: Record<string, [string, string]> = {
    open_tool_center: [
      "到工具中心检查注册、启用和暴露状态，再刷新诊断。",
      "Check registration, enablement, and visibility in the Tool Center, then refresh.",
    ],
    fix_dependency: [
      "修复该工具声明的运行依赖，再刷新诊断。",
      "Repair the dependency declared by this tool, then refresh diagnostics.",
    ],
    review_permissions: [
      "到该 Agent 的配置或工具权限中单独审查；应用能力模板不会自动授予权限。",
      "Review this Agent's configuration or tool permissions separately. Applying a template grants nothing.",
    ],
    install_dependency: [
      "安装缺失的本地命令并确认 PATH，再运行轻量探测。",
      "Install the missing local command, confirm PATH, then run the lightweight probe.",
    ],
    review_workspace: [
      "检查 Agent 工作区路径是否存在，以及当前进程的读取或写入权限。",
      "Check that the Agent workspace exists and that this process can read or write it.",
    ],
  };
  const pair = advice[gap.actionKind] ?? [
    "检查对应配置项并重新运行诊断。",
    "Review the related setting and rerun diagnostics.",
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
        label(lang, "轻量探测已完成，未执行 Agent 工具，也未发起网络请求。", "Lightweight probe finished without running Agent tools or making network requests."),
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
          <strong>{label(lang, "能力模板与环境诊断", "Capability template & environment")}</strong>
          <span>
            {snapshot
              ? label(
                  lang,
                  `${activeTemplateLabel} · 必需工具 ${diagnostic?.readiness.requiredReady ?? 0}/${diagnostic?.readiness.requiredTotal ?? 0} · 本机环境已采集`,
                  `${activeTemplateLabel} · required tools ${diagnostic?.readiness.requiredReady ?? 0}/${diagnostic?.readiness.requiredTotal ?? 0} · local environment captured`,
                )
              : snapshotQuery.isError
                ? label(lang, "诊断暂不可用，可重试。", "Diagnostics are unavailable. Retry from the panel.")
                : label(lang, "正在读取工具策略、注册状态与本机环境…", "Reading tool policy, registration state, and local environment…")}
          </span>
        </div>
        <div className={styles.entryActions}>
          {snapshot && diagnostic ? (
            <VStatusChip tone={diagnostic.status === "ready" ? "success" : "warning"}>
              {diagnostic.status === "ready"
                ? label(lang, "能力就绪", "Capable")
                : label(lang, "有待处理项", "Needs attention")}
            </VStatusChip>
          ) : null}
          <VButton
            type="button"
            variant="secondary"
            density="compact"
            onPress={openPanel}
            data-vui="agent-capability-open"
          >
            {label(lang, "打开能力诊断", "Open capability diagnostics")}
          </VButton>
        </div>
      </VSurface>

      <VDialog
        open={open}
        onOpenChange={setOpen}
        size="lg"
        title={label(lang, `能力模板、环境与诊断 · ${agentName}`, `Capability template, environment & diagnostics · ${agentName}`)}
        description={label(
          lang,
          "模板只记录能力目标。应用模板不会授予新工具，也不会修改现有工具策略、权限预设、网络、写入范围或审批要求。",
          "A template records a capability goal only. Applying it grants no tools and does not change tool policy, permission preset, network, write scope, or approvals.",
        )}
        contentClassName={styles.dialogContent}
        data-vui="agent-capability-dialog"
      >
        <div className={styles.dialogRoot}>
          {snapshotQuery.isPending && !snapshot ? (
            <p className={styles.muted}>{label(lang, "正在加载能力诊断…", "Loading capability diagnostics…")}</p>
          ) : null}
          {snapshotQuery.isError && !snapshot ? (
            <VSurface tone="card" padding="compact" className={styles.errorPanel}>
              <strong>{label(lang, "无法读取能力诊断", "Unable to load capability diagnostics")}</strong>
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
                        : label(lang, "未应用（仅诊断推荐模板）", "None (diagnosing recommended template)")}
                      {" · "}
                      {label(lang, "推荐", "Recommended")}：
                      {templateTitle(snapshot, snapshot.recommendedTemplateId, lang)}
                    </span>
                  </div>
                  <VStatusChip tone={diagnostic?.status === "ready" ? "success" : "warning"}>
                    {diagnostic?.status === "ready"
                      ? label(lang, "必需项就绪", "Required items ready")
                      : label(lang, "存在缺项", "Gaps detected")}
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
                      "选定模板只决定下方诊断口径。应用时需要再次确认，并仅写入 Agent metadata.capabilityTemplateId。",
                      "The selected template only drives diagnostics below. Applying requires a second confirmation and writes only metadata.capabilityTemplateId.",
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
                    {label(lang, "检查并确认应用", "Review and apply")}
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
                      {label(lang, `2. 能力诊断 · ${activeTemplateLabel}`, `2. Capability diagnostics · ${activeTemplateLabel}`)}
                    </strong>
                    <span>
                      {label(lang, "沿用当前工具策略与真实注册状态；授权判断由统一工具授权服务计算。", "Uses the current tool policy and live registration state through the shared authorization service.")}
                    </span>
                  </div>
                  <VStatusChip tone={diagnostic?.status === "ready" ? "success" : "warning"}>
                    {label(lang, "必需", "Required")} {diagnostic?.readiness.requiredReady ?? 0}/{diagnostic?.readiness.requiredTotal ?? 0}
                    {" · "}
                    {label(lang, "偏好", "Preferred")} {diagnostic?.readiness.preferredReady ?? 0}/{diagnostic?.readiness.preferredTotal ?? 0}
                  </VStatusChip>
                </div>
                {diagnostic?.authorizationError ? (
                  <p className={styles.warningText}>
                    {label(lang, "授权服务返回错误，以下诊断仅供参考：", "Authorization evaluation failed; diagnostics are partial:")}
                    {" "}{diagnostic.authorizationError}
                  </p>
                ) : null}
                <div className={styles.toolList}>
                  {(diagnostic?.tools ?? []).map((tool) => (
                    <div key={`${tool.role}:${tool.name}`} className={styles.toolRow}>
                      <div className={styles.toolCopy}>
                        <strong>{tool.name}</strong>
                        <span>
                          {tool.role === "required" ? label(lang, "必需", "Required") : label(lang, "偏好", "Preferred")}
                          {tool.permissionTier ? ` · ${tool.permissionTier}` : ""}
                          {tool.registered
                            ? ` · ${tool.enabled ? label(lang, "已启用", "Enabled") : label(lang, "未启用", "Disabled")}`
                            : ` · ${label(lang, "未注册", "Unregistered")}`}
                        </span>
                        {tool.detail ? <small>{tool.detail}</small> : null}
                      </div>
                      <VStatusChip tone={toolStateTone(tool.state)}>{toolStateLabel(tool.state, lang)}</VStatusChip>
                    </div>
                  ))}
                </div>
                <div className={styles.gapBlock}>
                  <strong>{label(lang, "缺项与修复建议", "Gaps and remediation")}</strong>
                  {diagnostic?.gaps.length ? diagnostic.gaps.map((gap, index) => (
                    <div key={`${gap.code}:${gap.toolName || gap.source}:${index}`} className={styles.gapRow}>
                      <div>
                        <strong>{gap.toolName || gap.code}</strong>
                        <span>{gap.detail || gap.code}</span>
                      </div>
                      <p>{gapAdvice(gap, lang)}</p>
                    </div>
                  )) : (
                    <p className={styles.successText}>{label(lang, "未发现缺项。", "No gaps detected.")}</p>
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
                          "仅列出已注册、已启用、且只因 allowedTools 未列入而被拒的模板工具。勾选后会打开该 Agent 的工具配置并填入草稿；不会修改 blockedTools，也不会放宽网络、审批、路径或写入范围。",
                          "Lists only registered, active template tools denied solely because they are absent from allowedTools. Selected tools open this Agent's tool configuration with a staged draft; blockedTools, network, approvals, paths, and write scopes stay unchanged.",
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
                                {tool.role === "required" ? label(lang, "必需", "Required") : label(lang, "偏好", "Preferred")}
                                {tool.permissionTier ? ` · ${tool.permissionTier}` : ""}
                                {tool.requiresExplicitAllow ? ` · ${label(lang, "需显式允许", "Explicit allow required")}` : ""}
                                {` · ${label(lang, "仅加入 allowedTools", "Adds to allowedTools only")}`}
                              </small>
                            </span>
                          </VCheckbox>
                        ))}
                      </div>

                      <div className={styles.draftManifest} role="status">
                        <strong>{label(lang, "将新增到 allowedTools 的清单", "Will be added to allowedTools")}</strong>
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
                            "当前 allowedTools 是显式空白名单。保存后只允许本次新增的工具，其他工具仍会被拒绝。",
                            "allowedTools is currently an explicit empty allowlist. After saving, only the newly added tools are allowed and every other tool stays denied.",
                          )}
                        </p>
                      ) : null}
                      {toolPolicyDraftDirty ? (
                        <p className={styles.warningText}>
                          {label(
                            lang,
                            "当前工具策略草稿还有未保存修改。此操作只在现有草稿上合并 allowedTools，其余草稿字段保持不变。",
                            "The tool policy draft has unsaved changes. This action only merges allowedTools into that draft and preserves every other draft field.",
                          )}
                        </p>
                      ) : null}

                      <div className={styles.draftActionRow}>
                        <p>
                          {label(
                            lang,
                            "此按钮不会保存或授权。点击后会打开该 Agent 的 Agent 工具配置并填入草稿，请核对允许清单，再点击“保存工具配置”确认。",
                            "This button never saves or grants access. It opens this Agent's tool configuration with a staged draft; review the allowed list, then confirm with Save tool config.",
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
                          {label(lang, "填入草稿并打开工具配置（不保存）", "Fill draft and open tool config (no save)")}
                        </VButton>
                      </div>
                    </>
                  ) : (
                    <p className={styles.muted}>
                      {label(
                        lang,
                        "当前没有可由 allowedTools 补齐的缺项。未注册、依赖缺失、未启用或受网络、写入、审批限制的工具，请按上方建议单独处理。",
                        "No gap can be fixed by allowedTools alone right now. Resolve unregistered, dependency, inactive, network, write, or approval gaps separately using the guidance above.",
                      )}
                    </p>
                  )}
                </VSurface>
              </VSurface>

              <VSurface tone="card" padding="compact" className={styles.section} data-vui="agent-capability-environment">
                <div className={styles.sectionHeader}>
                  <div>
                    <strong>{label(lang, "3. 真实机器环境", "3. Actual machine environment")}</strong>
                    <span>{label(lang, "采集时间", "Captured")}：{formatCapturedAt(snapshot.environment.capturedAt, lang)}</span>
                  </div>
                  <VButton
                    type="button"
                    variant="secondary"
                    density="compact"
                    isPending={probeMutation.isPending}
                    onPress={() => probeMutation.mutate()}
                    data-vui="agent-capability-probe"
                  >
                    {label(lang, "运行轻量探测", "Run lightweight probe")}
                  </VButton>
                </div>
                <p className={styles.probeNotice}>
                  {label(
                    lang,
                    "轻量探测只检查工作区可读性和固定版本命令（如 git --version），不发网络请求、不调用 Agent 工具、不修改文件。",
                    "The lightweight probe checks workspace readability and fixed version commands only. It makes no network requests, runs no Agent tools, and writes no files.",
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
                            ? (probed.status === "ok" ? label(lang, "版本已确认", "Version verified") : probed.status === "missing" ? label(lang, "缺失", "Missing") : probed.status)
                            : (available ? label(lang, "存在", "Present") : label(lang, "缺失", "Missing"))}
                        </VStatusChip>
                      </div>
                    );
                  })}
                </div>
                {snapshot.probe ? (
                  <div className={styles.probeResult} data-vui="agent-capability-probe-result">
                    <strong>
                      {label(lang, "探测结果", "Probe result")} · {formatCapturedAt(snapshot.probe.probedAt, lang)} · {snapshot.probe.durationMs} ms
                    </strong>
                    <div className={styles.probeChecks}>
                      {!snapshot.probe.executedAgentTools && !snapshot.probe.networkRequests && (
                        <p className={styles.muted}>{label(lang, "仅检查执行环境，尚未验证真实联网和工具调用。", "Local checks only. Network and tool execution are unverified.")}</p>
                      )}
                      {snapshot.probe.checks.map((check) => (
                        <div key={check.id} className={styles.probeCheck}>
                          <span>{check.id}</span>
                          <strong>{check.observed || "-"}</strong>
                          <VStatusChip tone={check.status === "pass" ? "success" : check.status === "fail" ? "danger" : "warning"}>
                            {check.status}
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
                <strong>{label(lang, "保存权威与边界", "Save authority & boundaries")}</strong>
                <p>
                  {label(
                    lang,
                    "模板应用仍通过现有 Agent 配置 PATCH 保存，并校验 updatedAt 与 configRevision。政策源：",
                    "Template application still saves through the existing Agent PATCH and checks updatedAt and configRevision. Policy source:",
                  )}
                  {" "}{snapshot.policy.policyId || snapshot.authority.policyId || "-"}
                  {" · "}{label(lang, "权限预设", "Permission preset")}：{snapshot.policy.permissionPreset || "-"}
                  {" · "}{label(lang, "网络", "Network")}：{snapshot.policy.networkAccess}
                  {" · "}{label(lang, "变更", "Mutation")}：{snapshot.policy.mutationAccess}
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
          `只把“${pendingApplyTemplate ? label(lang, pendingApplyTemplate.label, pendingApplyTemplate.labelEn) : confirmingTemplateId}”记录到该 Agent 的能力目标中。`,
          `Record only “${pendingApplyTemplate ? label(lang, pendingApplyTemplate.label, pendingApplyTemplate.labelEn) : confirmingTemplateId}” as this Agent's capability goal.`,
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
              "将保留当前工具策略、权限预设、网络访问、写入范围、变更权限与工具审批规则。若缺少工具，可在能力诊断中勾选“补齐缺失工具（仅填草稿）”，打开工具配置核对后再保存。",
              "Current tool policy, permission preset, network access, write scopes, mutation access, and approvals stay unchanged. For missing tools, select them under “Fill missing tools (draft only)” in diagnostics to open the tool editor for review and save.",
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
