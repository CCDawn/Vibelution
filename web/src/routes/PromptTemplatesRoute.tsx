import "../design/route-css/workbench-secondary.tailwind.css";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Archive, ArrowLeft, CheckCircle2, CheckSquare, FileText, RefreshCw, RotateCcw, Save, Search, Square, SquarePen, Tags } from "lucide-react";
import { useEffect, useMemo, useState } from "react";
import { useSearchParams } from "react-router-dom";

import {
  fetchPromptTemplate,
  listAgentSummaries,
  listPromptTemplates,
  resetPromptTemplate,
  updatePromptTemplate,
} from "../api/agents";
import { queryKeys } from "../api/queryKeys";
import { AgentInstance, PromptTemplate } from "../api/types";
import { WORKBENCH_LAYOUT_IDS } from "../components/layout/workbenchLayoutIds";
import {
  VButton,
  VConfirmDialog,
  VDenseToolbar,
  VIconButton,
  VListDetailPage,
  VNativeInput,
  VNativeTextarea,
  VStringSelect,
  VPanelHeader,
  VRouteLinkButton,
  VStateSurface,
  VStatusChip,
  VSurface,
  VTabs,
  VTooltip,
} from "../components/vui";
import { useShellI18n } from "../i18n/useShellI18n";
import { AgentManagementModuleBar } from "./AgentManagementModuleBar";
import { safeAgentCenterReturnToPath } from "./agentCenterRoutes";
import styles from "./PromptTemplatesRoute.styles";
import { ProgressiveRegionSkeleton } from "./shared/ProgressiveRegionSkeleton";

type PromptCategoryFilter = "all" | "chat" | "research" | "supervised_evolution" | "self_evolution" | "general";

type PromptEditorState = {
  templateId: string;
  name: string;
  category: string;
  content: string;
};

const CATEGORY_FILTERS: PromptCategoryFilter[] = [
  "all",
  "chat",
  "research",
  "supervised_evolution",
  "self_evolution",
  "general",
];


function copyFor(lang: string) {
  return lang === "zh"
    ? {
        eyebrow: "Agent 提示词",
        title: "Prompt Templates",
        subtitle: "统一管理所有长期 Agent 可绑定的系统提示词模板，科研、聊天、监督进化和自进化都在这里。",
        refresh: "刷新",
        search: "搜索模板、分类、路径或引用 Agent",
        templates: "模板",
        linkedAgents: "引用 Agent",
        editor: "提示词编辑器",
        bulkSelected: "已选",
        bulkSelectVisible: "选择可见",
        bulkClear: "清除选择",
        bulkCategory: "批量分类",
        bulkApplyCategory: "改分类",
        bulkReset: "批量恢复默认",
        bulkDeactivate: "批量停用",
        bulkWorking: "批量处理中...",
        bulkNoSelection: "请先选择提示词模板。",
        bulkCategoryResult: "批量分类更新完成",
        bulkResetResult: "批量恢复默认完成",
        bulkDeactivateResult: "批量停用完成",
        bulkSkippedNoDefault: "没有默认内容，跳过",
        bulkResetConfirm: "将覆盖所选模板的已保存内容和未保存草稿。没有默认内容的模板会跳过。确认恢复？",
        bulkDeactivateConfirm: "确认批量停用已选提示词模板？已绑定的 Agent 可能需要重新分配模板。",
        emptyList: "没有匹配的提示词模板。",
        emptyEditor: "选择一个提示词模板后在这里编辑。",
        loading: "加载中...",
        loadFailed: "读取失败",
        save: "保存模板",
        saving: "保存中",
        saved: "提示词模板已保存。",
        reset: "恢复默认",
        resetting: "恢复中",
        resetDone: "已恢复默认模板。",
        resetUnavailable: "没有默认内容",
        category: "分类",
        source: "源文件",
        sourceExists: "源文件存在",
        status: "状态",
        usage: "引用数",
        hash: "内容哈希",
        content: "提示词内容",
        defaultPreview: "默认内容预览",
        sourceAuthority: "内容权威",
        sourceDrift: "源文件状态",
        snapshotNotice: "已有会话保留创建时的提示词快照，新会话使用最新模板。",
        noAgents: "暂无 Agent 引用这个模板。",
        yes: "是",
        no: "否",
        all: "全部",
        returnToAgents: "返回 Agent 配置",
      }
    : {
        eyebrow: "Agent prompts",
        title: "Prompt Templates",
        subtitle: "Manage every prompt template that long-lived Agents can bind to across chat, research, supervised evolution, and self-evolution.",
        refresh: "Refresh",
        search: "Search templates, categories, paths, or linked Agents",
        templates: "Templates",
        linkedAgents: "Linked Agents",
        editor: "Prompt editor",
        bulkSelected: "Selected",
        bulkSelectVisible: "Select visible",
        bulkClear: "Clear selection",
        bulkCategory: "Bulk category",
        bulkApplyCategory: "Set category",
        bulkReset: "Bulk reset",
        bulkDeactivate: "Bulk deactivate",
        bulkWorking: "Working...",
        bulkNoSelection: "Select prompt templates first.",
        bulkCategoryResult: "Bulk category update finished",
        bulkResetResult: "Bulk reset finished",
        bulkDeactivateResult: "Bulk deactivate finished",
        bulkSkippedNoDefault: "No default content; skipped",
        bulkResetConfirm: "Replace saved settings and drafts for selected templates? Templates without defaults will be skipped.",
        bulkDeactivateConfirm: "Deactivate selected prompt templates? Linked Agents may need a replacement template.",
        emptyList: "No matching prompt templates.",
        emptyEditor: "Select a prompt template to edit it here.",
        loading: "Loading...",
        loadFailed: "Load failed",
        save: "Save template",
        saving: "Saving",
        saved: "Prompt template saved.",
        reset: "Restore default",
        resetting: "Restoring",
        resetDone: "Default template restored.",
        resetUnavailable: "No default content",
        category: "Category",
        source: "Source",
        sourceExists: "Source exists",
        status: "Status",
        usage: "Usage",
        hash: "Content hash",
        content: "Prompt content",
        defaultPreview: "Default preview",
        sourceAuthority: "Content authority",
        sourceDrift: "Source status",
        snapshotNotice: "Existing sessions keep the prompt snapshot captured at creation; new sessions use the latest template.",
        noAgents: "No Agents reference this template.",
        yes: "Yes",
        no: "No",
        all: "All",
        returnToAgents: "Back to Agent config",
      };
}

function categoryLabel(category: string, lang: string) {
  const labels: Record<string, { zh: string; en: string }> = {
    all: { zh: "全部", en: "All" },
    chat: { zh: "聊天", en: "Chat" },
    research: { zh: "科研", en: "Research" },
    supervised_evolution: { zh: "监督进化", en: "Supervised" },
    self_evolution: { zh: "自进化", en: "Self-evolution" },
    general: { zh: "通用", en: "General" },
  };
  const item = labels[category];
  return item ? item[lang === "zh" ? "zh" : "en"] : category || labels.general[lang === "zh" ? "zh" : "en"];
}

function templateSearchText(template: PromptTemplate, linkedAgents: AgentInstance[]) {
  return [
    template.promptTemplateId,
    template.templateId,
    template.name,
    template.category,
    template.sourcePath,
    template.sourceAuthority,
    template.sourceDriftStatus,
    template.status,
    template.contentHash,
    ...linkedAgents.flatMap((agent) => [agent.agentId, agent.agentCode, agent.displayName, agent.roleKey, agent.primaryMode]),
  ].join(" ").toLowerCase();
}

function errorMessage(error: unknown) {
  return error instanceof Error ? error.message : String(error || "");
}

function editorFromTemplate(template: PromptTemplate): PromptEditorState {
  return {
    templateId: template.promptTemplateId,
    name: template.name,
    category: template.category,
    content: template.content ?? "",
  };
}

function promptBulkActionSummary(action: string, success: number, skipped: number, failed: number, notes: string[], lang: string) {
  const parts = lang === "zh"
    ? [`成功 ${success}`, `跳过 ${skipped}`, `失败 ${failed}`]
    : [`success ${success}`, `skipped ${skipped}`, `failed ${failed}`];
  const preview = notes.slice(0, 3).join("；");
  return preview ? `${action}: ${parts.join(" / ")}。${preview}` : `${action}: ${parts.join(" / ")}`;
}

export function PromptTemplatesRoute() {
  const { lang } = useShellI18n();
  const copy = useMemo(() => copyFor(lang), [lang]);
  const queryClient = useQueryClient();
  const [searchParams, setSearchParams] = useSearchParams();
  const linkedAgentId = String(searchParams.get("agent") || "").trim();
  const linkedTemplateId = String(searchParams.get("template") || "").trim();
  const focusTarget = String(searchParams.get("focus") || "").trim();
  const returnToPath = safeAgentCenterReturnToPath(searchParams.get("returnTo"));
  const [searchText, setSearchText] = useState("");
  const [drafts, setDrafts] = useState<Map<string, PromptEditorState>>(() => new Map());
  const [resetTarget, setResetTarget] = useState<PromptEditorState | null>(null);
  const [notice, setNotice] = useState("");
  const [selectedTemplateIds, setSelectedTemplateIds] = useState<Set<string>>(() => new Set());
  const [bulkCategory, setBulkCategory] = useState("general");
  const [bulkPromptPending, setBulkPromptPending] = useState(false);
  const [bulkConfirm, setBulkConfirm] = useState<null | "deactivate" | "reset">(null);

  const templatesQuery = useQuery({
    queryKey: queryKeys.promptTemplates(),
    queryFn: () => listPromptTemplates({ includeInactive: true }),
  });
  const agentsQuery = useQuery({
    queryKey: queryKeys.agents(),
    queryFn: () => listAgentSummaries(),
  });
  const templates = templatesQuery.data?.templates ?? [];
  const agents = agentsQuery.data ?? [];
  const agentsByTemplate = useMemo(() => {
    const map = new Map<string, AgentInstance[]>();
    for (const agent of agents) {
      const key = String(agent.promptTemplateId || "").trim();
      if (!key) {
        continue;
      }
      map.set(key, [...(map.get(key) ?? []), agent]);
    }
    return map;
  }, [agents]);
  const linkedId = linkedTemplateId || (linkedAgentId
    ? agents.find(agent => agent.agentId === linkedAgentId)?.promptTemplateId : "");
  const linkedTemplate = templates.find(template => template.promptTemplateId === linkedId);
  const requestedCategory = (searchParams.get("category") || linkedTemplate?.category || "all") as PromptCategoryFilter;
  const categoryFilter = CATEGORY_FILTERS.includes(requestedCategory) ? requestedCategory : "all";
  // Filtering the list must not replace the open document.
  const activeTemplate = linkedTemplate ?? templates.find(template => categoryFilter === "all" || template.category === categoryFilter);
  const activeTemplateId = activeTemplate?.promptTemplateId ?? "";
  const filteredTemplates = useMemo(() => {
    const term = searchText.trim().toLowerCase();
    return templates.filter((template) => {
      if (categoryFilter !== "all" && template.category !== categoryFilter) {
        return false;
      }
      return !term || templateSearchText(template, agentsByTemplate.get(template.promptTemplateId) ?? []).includes(term);
    });
  }, [agentsByTemplate, categoryFilter, searchText, templates]);
  const selectedTemplates = useMemo(
    () => filteredTemplates.filter((template) => selectedTemplateIds.has(template.promptTemplateId)),
    [filteredTemplates, selectedTemplateIds],
  );
  const allVisibleTemplatesSelected = filteredTemplates.length > 0 && selectedTemplates.length === filteredTemplates.length;

  useEffect(() => {
    setSelectedTemplateIds((current) => {
      const visibleIds = new Set(filteredTemplates.map((template) => template.promptTemplateId));
      const next = new Set(Array.from(current).filter((templateId) => visibleIds.has(templateId)));
      return next.size === current.size ? current : next;
    });
  }, [filteredTemplates]);

  const activeAgents = activeTemplate ? agentsByTemplate.get(activeTemplate.promptTemplateId) ?? [] : [];
  const detailQuery = useQuery({
    queryKey: ["prompt-templates", activeTemplateId, "detail"] as const,
    queryFn: () => fetchPromptTemplate(activeTemplateId),
    enabled: Boolean(activeTemplateId),
  });

  const editableTemplate = detailQuery.data ?? activeTemplate;
  const baseline = editableTemplate ? editorFromTemplate(editableTemplate) : null;
  const editor = drafts.get(activeTemplateId) ?? baseline;

  function setEditor(next: PromptEditorState) {
    setNotice("");
    setDrafts(current => {
      const updated = new Map(current);
      if (baseline && next.name === baseline.name && next.content === baseline.content) updated.delete(next.templateId);
      else updated.set(next.templateId, next);
      return updated;
    });
  }

  function clearDraft(templateId: string, submitted?: PromptEditorState) {
    setDrafts(current => {
      if (!current.has(templateId) || (submitted && current.get(templateId) !== submitted)) return current;
      const updated = new Map(current);
      updated.delete(templateId);
      return updated;
    });
  }

  async function invalidatePromptTemplateState(templateId = "") {
    await queryClient.invalidateQueries({ queryKey: queryKeys.promptTemplates() });
    await queryClient.invalidateQueries({ queryKey: queryKeys.agentConfigWorkspace() });
    const targetTemplateId = templateId || activeTemplateId;
    if (targetTemplateId) {
      await queryClient.invalidateQueries({ queryKey: ["prompt-templates", targetTemplateId, "detail"] });
    }
  }

  const saveMutation = useMutation({
    mutationFn: (payload: PromptEditorState) =>
      updatePromptTemplate(payload.templateId, {
        name: payload.name,
        content: payload.content,
      }),
    onSuccess: async (template, submitted) => {
      queryClient.setQueryData(["prompt-templates", template.promptTemplateId, "detail"], template);
      clearDraft(template.promptTemplateId, submitted);
      if (activeTemplateId === template.promptTemplateId) setNotice(copy.saved);
      await invalidatePromptTemplateState(template.promptTemplateId);
    },
  });
  const resetMutation = useMutation({
    mutationFn: (templateId: string) =>
      resetPromptTemplate(templateId),
    onSuccess: async (template) => {
      queryClient.setQueryData(["prompt-templates", template.promptTemplateId, "detail"], template);
      clearDraft(template.promptTemplateId);
      if (activeTemplateId === template.promptTemplateId) setNotice(copy.resetDone);
      await invalidatePromptTemplateState(template.promptTemplateId);
    },
  });
  const savePending = saveMutation.isPending && saveMutation.variables?.templateId === activeTemplateId;
  const resetPending = resetMutation.isPending && resetMutation.variables === activeTemplateId;
  const busy = savePending || resetPending || detailQuery.isFetching || !detailQuery.data || bulkPromptPending;
  const hasDefault = Boolean(editableTemplate?.hasDefault);
  const categoriesInUse = new Set(templates.map((template) => template.category || "general"));
  const visibleFilters = CATEGORY_FILTERS.filter((filter) => filter === "all" || filter === "general" || categoriesInUse.has(filter));

  function selectCategory(categoryFilter: PromptCategoryFilter) {
    const next = new URLSearchParams(searchParams);
    next.delete("template");
    next.delete("agent");
    if (categoryFilter === "all") next.delete("category");
    else next.set("category", categoryFilter);
    setSearchParams(next, { replace: true });
    setNotice("");
  }

  function toggleTemplateSelection(templateId: string, selected: boolean) {
    setSelectedTemplateIds((current) => {
      const next = new Set(current);
      if (selected) {
        next.add(templateId);
      } else {
        next.delete(templateId);
      }
      return next;
    });
  }

  function selectVisibleTemplates() {
    setSelectedTemplateIds(new Set(filteredTemplates.map((template) => template.promptTemplateId)));
  }

  function clearSelectedTemplates() {
    setSelectedTemplateIds(new Set());
  }

  async function bulkPatchTemplates(patch: Partial<Pick<PromptTemplate, "category" | "status">>, actionLabel: string) {
    if (bulkPromptPending) {
      return;
    }
    if (!selectedTemplates.length) {
      setNotice(copy.bulkNoSelection);
      return;
    }
    // Deactivate confirmation is handled by VConfirmDialog via bulkConfirm.
    setBulkPromptPending(true);
    let success = 0;
    let failed = 0;
    const notes: string[] = [];
    for (const template of selectedTemplates) {
      try {
        await updatePromptTemplate(template.promptTemplateId, patch);
        success += 1;
      } catch (error) {
        failed += 1;
        notes.push(`${template.name || template.promptTemplateId}: ${error instanceof Error ? error.message : String(error)}`);
      }
    }
    setBulkPromptPending(false);
    setNotice(promptBulkActionSummary(actionLabel, success, 0, failed, notes, lang));
    clearSelectedTemplates();
    await invalidatePromptTemplateState();
  }

  async function bulkResetTemplates() {
    if (bulkPromptPending) {
      return;
    }
    if (!selectedTemplates.length) {
      setNotice(copy.bulkNoSelection);
      return;
    }
    // Confirm UI lives in VConfirmDialog via bulkConfirm.
    setBulkPromptPending(true);
    let success = 0;
    let skipped = 0;
    let failed = 0;
    const notes: string[] = [];
    for (const template of selectedTemplates) {
      if (!template.hasDefault) {
        skipped += 1;
        notes.push(`${template.name || template.promptTemplateId}: ${copy.bulkSkippedNoDefault}`);
        continue;
      }
      try {
        const restored = await resetPromptTemplate(template.promptTemplateId);
        queryClient.setQueryData(["prompt-templates", template.promptTemplateId, "detail"], restored);
        clearDraft(template.promptTemplateId);
        success += 1;
      } catch (error) {
        failed += 1;
        notes.push(`${template.name || template.promptTemplateId}: ${error instanceof Error ? error.message : String(error)}`);
      }
    }
    setBulkPromptPending(false);
    setNotice(promptBulkActionSummary(copy.bulkResetResult, success, skipped, failed, notes, lang));
    clearSelectedTemplates();
    await invalidatePromptTemplateState();
  }

  return (
    <>
      <VListDetailPage
        className={styles.routeClass}
        headerClassName={styles.headerClass}
        workspaceClassName={styles.workspaceClass}
        columnsClassName=""
        layoutId={WORKBENCH_LAYOUT_IDS.promptTemplates}
        resize={{ sidebar: { defaultWidth: 400, minWidth: 300, maxWidth: 520 } }}
        data-vui-domain-recipe="prompt-templates-workbench"
        ariaLabel={copy.title}
        eyebrow={copy.eyebrow}
        title={copy.title}
        meta={copy.subtitle}
        toolbar={(
          <AgentManagementModuleBar
            active="prompts"
            actions={(
              <>
                {returnToPath ? (
                  <VRouteLinkButton
                    className={styles.returnButtonClass}
                    icon={<ArrowLeft size={15} />}
                    to={returnToPath}
                  >
                    {copy.returnToAgents}
                  </VRouteLinkButton>
                ) : null}
                <VIconButton
                  type="button"
                  className={styles.refreshButtonClass}
                  label={copy.refresh}
                  icon={<RefreshCw size={15} />}
                  isDisabled={templatesQuery.isFetching}
                  onPress={() => templatesQuery.refetch()}
                />
              </>
            )}
          />
        )}
        list={(
        <VSurface as="section" className={styles.listPanelClass} ariaLabel={copy.templates} tone="panel" padding="compact">
          <VPanelHeader
            className={styles.panelHeaderClass}
            eyebrow={copy.templates}
            title={`${filteredTemplates.length} / ${templates.length}`}
            actions={<FileText size={17} />}
          />

          <label className={styles.searchBoxClass}>
            <Search size={14} />
            <VNativeInput className={styles.searchInputClass} value={searchText} onChange={(event) => setSearchText(event.target.value)} placeholder={copy.search} aria-label={copy.search} />
          </label>

          <div className={styles.filterRowClass}>
            <VTabs
              density="compact"
              className={styles.filterTabsClass}
              listClassName={styles.filterTabsListClass}
              triggerClassName={styles.filterTabsTriggerClass}
              aria-label={copy.templates}
              value={categoryFilter}
              onValueChange={(value) => {
                if ((CATEGORY_FILTERS as readonly string[]).includes(value)) {
                  selectCategory(value as PromptCategoryFilter);
                }
              }}
              items={visibleFilters.map((filter) => ({
                id: filter,
                label: filter === "all" ? copy.all : categoryLabel(filter, lang),
              }))}
            />
          </div>

          <VDenseToolbar className={styles.bulkActionBarClass} ariaLabel={copy.bulkSelected}>
            <div className={styles.bulkSummaryClass}>
              <CheckSquare size={15} />
              <strong className={styles.bulkSummaryTitleClass}>{copy.bulkSelected}</strong>
              <span>{selectedTemplates.length} / {filteredTemplates.length}</span>
            </div>
            <VButton
              type="button"
              className={styles.secondaryButtonClass}
              icon={allVisibleTemplatesSelected ? <Square size={14} /> : <CheckSquare size={14} />}
              isDisabled={!filteredTemplates.length || bulkPromptPending}
              disabledReason={bulkPromptPending ? copy.bulkWorking : copy.emptyList}
              onPress={allVisibleTemplatesSelected ? clearSelectedTemplates : selectVisibleTemplates}
            >
              {allVisibleTemplatesSelected ? copy.bulkClear : copy.bulkSelectVisible}
            </VButton>
            {selectedTemplates.length > 0 ? (
              <>
                <label className={styles.bulkSelectFieldClass}>
                  <Tags size={14} />
                  <span>{copy.bulkCategory}</span>
                  <VStringSelect
                    className={styles.bulkSelectClass}
                    ariaLabel={copy.bulkCategory}
                    value={bulkCategory}
                    isDisabled={bulkPromptPending}
                    onValueChange={setBulkCategory}
                    options={CATEGORY_FILTERS.filter((filter) => filter !== "all").map((filter) => ({
                      value: filter,
                      label: categoryLabel(filter, lang),
                    }))}
                  />
                </label>
                <VButton
                  type="button"
                  className={styles.primaryButtonClass}
                  icon={<CheckCircle2 size={14} />}
                  isDisabled={!selectedTemplates.length || bulkPromptPending}
                  disabledReason={bulkPromptPending ? copy.bulkWorking : copy.bulkNoSelection}
                  onPress={() => bulkPatchTemplates({ category: bulkCategory }, copy.bulkCategoryResult)}
                >
                  {bulkPromptPending ? copy.bulkWorking : copy.bulkApplyCategory}
                </VButton>
                <VButton
                  type="button"
                  className={styles.secondaryButtonClass}
                  icon={<RotateCcw size={14} />}
                  isDisabled={!selectedTemplates.length || bulkPromptPending}
                  disabledReason={bulkPromptPending ? copy.bulkWorking : copy.bulkNoSelection}
                  onPress={() => setBulkConfirm("reset")}
                >
                  {bulkPromptPending ? copy.bulkWorking : copy.bulkReset}
                </VButton>
                <VButton
                  type="button"
                  className={styles.secondaryButtonClass}
                  icon={<Archive size={14} />}
                  isDisabled={!selectedTemplates.length || bulkPromptPending}
                  disabledReason={bulkPromptPending ? copy.bulkWorking : copy.bulkNoSelection}
                  onPress={() => setBulkConfirm("deactivate")}
                >
                  {bulkPromptPending ? copy.bulkWorking : copy.bulkDeactivate}
                </VButton>
              </>
            ) : null}
          </VDenseToolbar>

          <div className={styles.templateListClass}>
            {templatesQuery.isError ? (
              <VStateSurface className={styles.emptyStateClass} tone="error" title={copy.loadFailed} />
            ) : templatesQuery.isPending ? (
              <ProgressiveRegionSkeleton variant="list" className={styles.emptyStateClass} label={copy.loading} />
            ) : filteredTemplates.length === 0 ? (
              <VStateSurface className={styles.emptyStateClass} tone="empty" title={copy.emptyList} />
            ) : (
              filteredTemplates.map((template) => {
                const linkedCount = agentsByTemplate.get(template.promptTemplateId)?.length ?? 0;
                const selected = selectedTemplateIds.has(template.promptTemplateId);
                const linkedTarget = linkedTemplateId === template.promptTemplateId
                  || Boolean(linkedAgentId && agentsByTemplate.get(template.promptTemplateId)?.some((agent) => agent.agentId === linkedAgentId));
                return (
                  <div key={template.promptTemplateId} className={`${styles.selectableRowClass} ${linkedTarget ? styles.selectableRowLinkedClass : ""}`}>
                    <VTooltip content={`${copy.bulkSelected}: ${template.name || template.promptTemplateId}`} width="compact">
                      <label className={`${styles.rowSelectClass} ${linkedTarget ? styles.linkedBorderClass : ""}`}>
                        <VNativeInput
                          className={styles.hiddenCheckboxClass}
                          type="checkbox"
                          checked={selected}
                          aria-label={`${copy.bulkSelected}: ${template.name || template.promptTemplateId}`}
                          onChange={(event) => toggleTemplateSelection(template.promptTemplateId, event.target.checked)}
                        />
                        {selected ? <CheckSquare size={15} /> : <Square size={15} />}
                      </label>
                    </VTooltip>
                    <VButton
                      type="button"
                      contentLayout="plain"
                      className={[
                        styles.templateButtonBaseClass,
                        activeTemplateId === template.promptTemplateId ? styles.templateButtonActiveClass : "",
                        linkedTarget ? styles.linkedBorderClass : "",
                      ].filter(Boolean).join(" ")}
                      onPress={() => {
                        const next = new URLSearchParams(searchParams);
                        next.set("template", template.promptTemplateId);
                        if (!next.has("category")) next.set("category", categoryFilter);
                        setSearchParams(next, { replace: true });
                        setNotice("");
                      }}
                    >
                      <span className={styles.templateMainClass}>
                        <strong>{template.name || template.promptTemplateId}{drafts.has(template.promptTemplateId) && (lang === "zh" ? " · 未保存" : " · Unsaved")}</strong>
                      </span>
                      <span className={styles.templateMetaClass}>
                        <span className={styles.categoryPillClass}>{categoryLabel(template.category, lang)}</span>
                        {template.status && template.status !== "active" ? <span>{template.status}</span> : null}
                        <span>{copy.usage}: {linkedCount}</span>
                      </span>
                    </VButton>
                  </div>
                );
              })
            )}
          </div>
        </VSurface>

      )}
      detail={(
        <VSurface as="section" className={`${styles.editorPanelClass} ${focusTarget === "editor" ? styles.editorPanelFocusedClass : ""}`} ariaLabel={copy.editor} tone="panel" padding="compact">
          {editor && editableTemplate ? (
            <>
              <VPanelHeader
                className={styles.editorHeaderClass}
                eyebrow={copy.editor}
                title={editableTemplate.name || editableTemplate.promptTemplateId}
                actions={drafts.has(activeTemplateId)
                  ? <VStatusChip tone="warning">{lang === "zh" ? "未保存" : "Unsaved"}</VStatusChip>
                  : <SquarePen size={18} />}
              />
              <details className={styles.sourceDetailsClass}>
                <summary>{lang === "zh" ? "来源与状态" : "Source and status"}</summary>
                <p className={styles.panelDescriptionClass}>{editableTemplate.promptTemplateId}</p>
                <p className={styles.panelDescriptionClass}>{editableTemplate.sourcePath || editableTemplate.category}</p>

                <div className={styles.editorMetaClass}>
                  <section className={styles.detailRowClass}>
                    <span className={styles.detailLabelClass}>{copy.category}</span>
                    <strong className={styles.detailValueClass}>{categoryLabel(editor.category, lang)}</strong>
                  </section>
                  <section className={styles.detailRowClass}>
                    <span className={styles.detailLabelClass}>{copy.sourceExists}</span>
                    <strong className={styles.detailValueClass}>{editableTemplate.sourceExists ? copy.yes : copy.no}</strong>
                  </section>
                  <section className={styles.detailRowClass}>
                    <span className={styles.detailLabelClass}>{copy.sourceAuthority}</span>
                    <strong className={styles.detailValueClass}>{editableTemplate.sourceAuthority || "-"}</strong>
                  </section>
                  <section className={styles.detailRowClass}>
                    <span className={styles.detailLabelClass}>{copy.sourceDrift}</span>
                    <strong className={styles.detailValueClass}>{editableTemplate.sourceDriftStatus || "-"}</strong>
                  </section>
                  <section className={styles.detailRowClass}>
                    <span className={styles.detailLabelClass}>{copy.status}</span>
                    <strong className={styles.detailValueClass}>{editableTemplate.status || "active"}</strong>
                  </section>
                </div>
              </details>

              <label className={`${styles.fieldClass} ${styles.nameFieldClass}`}>
                <span className={styles.fieldLabelClass}>{copy.templates}</span>
                <VNativeInput className={styles.fieldInputClass} readOnly={resetPending || bulkPromptPending || !detailQuery.data} value={editor.name} onChange={(event) => setEditor({ ...editor, name: event.target.value })} />
              </label>

              <label className={`${styles.fieldClass} ${styles.contentFieldClass}`}>
                <span className={styles.fieldLabelClass}>{copy.content}</span>
                <VNativeTextarea className={styles.contentTextareaClass} readOnly={resetPending || bulkPromptPending || !detailQuery.data} value={editor.content} onChange={(event) => setEditor({ ...editor, content: event.target.value })} />
              </label>

              <div className={styles.bottomGridClass}>
                <details className={styles.detailCardClass}>
                  <summary className={styles.defaultPreviewSummaryClass}>
                    <h3 className={styles.cardTitleClass}>{copy.defaultPreview}</h3>
                    <VStatusChip tone={hasDefault ? "success" : "neutral"}>{hasDefault ? copy.yes : copy.no}</VStatusChip>
                  </summary>
                  <p className={styles.detailCardHelperClass}>{editableTemplate.defaultContent || editableTemplate.defaultContentPreview || copy.resetUnavailable}</p>
                  <section className={styles.detailRowClass}>
                    <span className={styles.detailLabelClass}>{copy.hash}</span>
                    <strong className={styles.detailValueClass}>{editableTemplate.contentHash || "-"}</strong>
                  </section>
                </details>

                <section className={styles.agentListClass}>
                  <h3 className={styles.cardTitleClass}>{copy.linkedAgents}</h3>
                  <div className={styles.agentRowsClass}>
                    {activeAgents.length ? (
                      activeAgents.map((agent) => (
                        <article key={agent.agentId} className={`${styles.agentItemClass} ${agent.agentId === linkedAgentId ? styles.agentItemLinkedClass : ""}`}>
                          <strong className={styles.agentNameClass}>{agent.displayName || agent.agentCode || agent.agentId}</strong>
                          <code className={styles.agentCodeClass}>{agent.agentCode || agent.agentId}</code>
                          <span className={styles.agentMetaClass}>{agent.primaryMode} / {agent.roleKey || "-"}</span>
                        </article>
                      ))
                    ) : (
                      <p className={styles.helperTextClass}>{copy.noAgents}</p>
                    )}
                  </div>
                </section>
              </div>

              <div className={styles.actionsClass}>
                {detailQuery.isError && <p role="alert" className={styles.errorTextClass}>{copy.loadFailed}</p>}
                {notice ? <p className={styles.noticeClass}>{notice}</p> : null}
                {saveMutation.error ? <p className={styles.errorTextClass}>{errorMessage(saveMutation.error)}</p> : null}
                {resetMutation.error ? <p className={styles.errorTextClass}>{errorMessage(resetMutation.error)}</p> : null}
                <VButton
                  type="button"
                  className={styles.secondaryButtonClass}
                  icon={<RotateCcw size={15} />}
                  isDisabled={busy || !hasDefault}
                  disabledReason={busy ? copy.bulkWorking : copy.resetUnavailable}
                  tooltip={copy.snapshotNotice}
                  onPress={() => setResetTarget(baseline)}
                >
                  {copy.reset}
                </VButton>
                <VButton
                  type="button"
                  className={styles.primaryButtonClass}
                  icon={<Save size={15} />}
                  isDisabled={busy}
                  disabledReason={savePending ? copy.saving : resetPending ? copy.resetting : copy.loading}
                  tooltip={copy.snapshotNotice}
                  onPress={() => saveMutation.mutate(editor)}
                >
                  {savePending ? copy.saving : copy.save}
                </VButton>
              </div>
            </>
          ) : templatesQuery.isPending ? (
            <ProgressiveRegionSkeleton
              variant="detail"
              className={styles.emptyStateClass}
              label={copy.loading}
            />
          ) : (
            <VStateSurface
              fill
              className={styles.emptyStateClass}
              tone="empty"
              title={copy.emptyEditor}
            />
          )}
        </VSurface>
        )}
      />
      <VConfirmDialog
        open={Boolean(resetTarget)}
        onOpenChange={open => { if (!open) setResetTarget(null); }}
        title={lang === "zh" ? "恢复模板默认内容？" : "Restore template defaults?"}
        description={lang === "zh"
          ? `将覆盖「${resetTarget?.name || resetTarget?.templateId}」已保存的设置和当前草稿。新会话将使用默认内容，已有会话不受影响。`
          : `Restoring “${resetTarget?.name || resetTarget?.templateId}” replaces its saved settings and draft. Existing sessions keep their snapshots.`}
        tone="danger"
        confirmLabel={lang === "zh" ? "确认恢复" : "Restore defaults"}
        cancelLabel={lang === "zh" ? "取消" : "Cancel"}
        onConfirm={() => {
          if (resetTarget) resetMutation.mutate(resetTarget.templateId);
          setResetTarget(null);
        }}
      />
      <VConfirmDialog
        open={Boolean(bulkConfirm)}
        onOpenChange={(open) => {
          if (!open) {
            setBulkConfirm(null);
          }
        }}
        title={bulkConfirm === "reset" ? copy.bulkReset : copy.bulkDeactivate}
        description={bulkConfirm === "reset" ? copy.bulkResetConfirm : copy.bulkDeactivateConfirm}
        tone={bulkConfirm === "deactivate" ? "danger" : "neutral"}
        confirmLabel={bulkConfirm === "reset" ? copy.bulkReset : copy.bulkDeactivate}
        cancelLabel={lang === "zh" ? "取消" : "Cancel"}
        confirmPending={bulkPromptPending}
        onConfirm={() => {
          const kind = bulkConfirm;
          setBulkConfirm(null);
          if (kind === "reset") {
            void bulkResetTemplates();
          } else if (kind === "deactivate") {
            void bulkPatchTemplates({ status: "inactive" }, copy.bulkDeactivateResult);
          }
        }}
      />
    </>
  );
}
