import "../design/route-css/workbench-secondary.tailwind.css";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { BookOpen, CheckSquare, CloudDownload, Copy, FileText, RefreshCw, Search, Sparkles, Square } from "lucide-react";
import { useEffect, useMemo, useState } from "react";

import { fetchSkillLibrary, fetchSkillLibraryDetail, syncSkillLibrary } from "../api/skills";
import { queryKeys } from "../api/queryKeys";
import type { SkillLibraryItem } from "../api/types";
import { WORKBENCH_LAYOUT_IDS } from "../components/layout/workbenchLayoutIds";
import {
  VButton,
  VDenseToolbar,
  VIconButton,
  VListDetailPage,
  VNativeInput,
  VPanelHeader,
  VStateSurface,
  VStatusChip,
  VSurface,
  VTabs,
  VTooltip,
} from "../components/vui";
import { useShellI18n } from "../i18n/useShellI18n";
import { AgentManagementModuleBar } from "./AgentManagementModuleBar";
import styles from "./SkillsRoute.styles";

type SkillSourceFilter = "all" | "codex" | "agents" | "other";

const SOURCE_FILTERS: SkillSourceFilter[] = ["all", "codex", "agents", "other"];


function normalizeCommand(command: string) {
  return String(command || "").replace(/^\/+/, "").trim();
}

// Skill identity on this page is (source, command), not the bare command: the
// same slash command can exist under both ~/.codex/skills and ~/.agents/skills,
// and keying by command alone made those rows share highlight, selection and
// the detail cache slot. The key is "<source>:<normalized command>".
function skillKey(skill: Pick<SkillLibraryItem, "source" | "command">) {
  return `${skill.source}:${normalizeCommand(skill.command)}`;
}

function splitSkillKey(key: string) {
  const separator = key.indexOf(":");
  if (separator < 0) {
    return { source: "", command: "" };
  }
  return { source: key.slice(0, separator), command: key.slice(separator + 1) };
}

function sourceLabel(source: string, lang: string) {
  if (source === "codex") {
    return "Codex";
  }
  if (source === "agents") {
    return lang === "zh" ? "Agents 技能" : "Agents";
  }
  if (source === "other") {
    return lang === "zh" ? "其他" : "Other";
  }
  return source || (lang === "zh" ? "未知" : "Unknown");
}

function sourceFilterLabel(filter: SkillSourceFilter, lang: string) {
  if (filter === "all") {
    return lang === "zh" ? "全部" : "All";
  }
  return sourceLabel(filter, lang);
}

function formatBytes(value: number, lang: string) {
  const size = Number.isFinite(value) ? Math.max(0, value) : 0;
  if (size < 1024) {
    return lang === "zh" ? `${size} 字符` : `${size} chars`;
  }
  return `${(size / 1024).toFixed(size >= 10 * 1024 ? 0 : 1)}k`;
}

function skillSearchText(skill: SkillLibraryItem) {
  return [
    skill.name,
    skill.command,
    skill.description,
    skill.directoryName,
    skill.path,
    ...(skill.aliases ?? []),
  ].join(" ").toLowerCase();
}

function copyFor(lang: string) {
  return lang === "zh"
    ? {
        title: "Skill Library",
        eyebrow: "本地技能",
        subtitle: "查看本机可通过斜杠指令调用的 SKILL.md，不在这里安装、编辑或删除。",
        refresh: "刷新",
        syncSources: "同步来源",
        syncSourcesPending: "同步中…",
        syncSourcesFailed: "同步失败",
        search: "搜索技能、别名或路径",
        listTitle: "可用技能",
        detailTitle: "技能详情",
        emptyList: "没有匹配的技能", clearFilters: "清除筛选",
        noSkills: "还没有可用技能", syncHint: "同步本机技能来源后，可在这里查看指令和使用说明。",
        emptyDetail: "选择一个技能查看调用方式和 SKILL.md 预览。",
        rootPaths: "扫描根目录",
        command: "斜杠指令",
        aliases: "别名",
        path: "路径",
        hash: "内容哈希",
        size: "大小",
        preview: "SKILL.md 预览",
        fullContent: "完整内容",
        loading: "加载中...",
        loadFailed: "加载失败",
        copied: "已复制",
        copyFailed: "复制失败，请手动复制指令",
        copyCommand: "复制指令",
        bulkSelected: "已选",
        bulkSelect: "批量选择",
        bulkExit: "退出选择",
        bulkSelectVisible: "选择可见",
        bulkClear: "清除选择",
        bulkCopyCommands: "批量复制指令",
        bulkEdit: "批量编辑",
        bulkDelete: "批量删除",
        bulkReadOnlyReason: "技能库当前是只读索引；本页不直接编辑或删除本机 SKILL.md。",
        bulkNoSelection: "请先选择技能。",
        readOnly: "只读",
        truncated: "内容已截断",
      }
    : {
        title: "Skill Library",
        eyebrow: "Local skills",
        subtitle: "Browse local SKILL.md files callable through slash commands. Install, edit, and delete are out of this page.",
        refresh: "Refresh",
        syncSources: "Sync sources",
        syncSourcesPending: "Syncing…",
        syncSourcesFailed: "Sync failed",
        search: "Search skills, aliases, or paths",
        listTitle: "Available Skills",
        detailTitle: "Skill Detail",
        emptyList: "No matching skills.", clearFilters: "Clear filters",
        noSkills: "No skills available", syncHint: "Sync your local sources to see skill commands and instructions.",
        emptyDetail: "Select a skill to inspect its slash command and SKILL.md preview.",
        rootPaths: "Scan roots",
        command: "Slash command",
        aliases: "Aliases",
        path: "Path",
        hash: "Content hash",
        size: "Size",
        preview: "SKILL.md preview",
        fullContent: "Full content",
        loading: "Loading...",
        loadFailed: "Load failed",
        copied: "Copied",
        copyFailed: "Copy failed; copy the command manually",
        copyCommand: "Copy command",
        bulkSelected: "Selected",
        bulkSelect: "Bulk select",
        bulkExit: "Exit selection",
        bulkSelectVisible: "Select visible",
        bulkClear: "Clear selection",
        bulkCopyCommands: "Copy commands",
        bulkEdit: "Bulk edit",
        bulkDelete: "Bulk delete",
        bulkReadOnlyReason: "The skill library is a read-only index; this page does not edit or delete local SKILL.md files.",
        bulkNoSelection: "Select skills first.",
        readOnly: "Read-only",
        truncated: "Content truncated",
      };
}

export function SkillsRoute() {
  const { lang } = useShellI18n();
  const copy = useMemo(() => copyFor(lang), [lang]);
  const [searchText, setSearchText] = useState("");
  const [sourceFilter, setSourceFilter] = useState<SkillSourceFilter>("all");
  const [activeKey, setActiveKey] = useState("");
  const [copyState, setCopyState] = useState("");
  const [bulkSelectionMode, setBulkSelectionMode] = useState(false);
  const [selectedSkillKeys, setSelectedSkillKeys] = useState<Set<string>>(() => new Set());

  const queryClient = useQueryClient();
  const syncMutation = useMutation({
    mutationFn: () => syncSkillLibrary(),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: queryKeys.skills() });
    },
  });
  const libraryQuery = useQuery({
    queryKey: queryKeys.skills(),
    queryFn: () => fetchSkillLibrary(),
  });
  const skills = libraryQuery.data?.skills ?? [];
  const filteredSkills = useMemo(() => {
    const term = searchText.trim().toLowerCase();
    return skills.filter((skill) => {
      if (sourceFilter !== "all" && skill.source !== sourceFilter) {
        return false;
      }
      return !term || skillSearchText(skill).includes(term);
    });
  }, [searchText, skills, sourceFilter]);
  const selectedSkills = useMemo(
    () => filteredSkills.filter((skill) => selectedSkillKeys.has(skillKey(skill))),
    [filteredSkills, selectedSkillKeys],
  );
  const allVisibleSkillsSelected = filteredSkills.length > 0 && selectedSkills.length === filteredSkills.length;

  useEffect(() => {
    if (activeKey && skills.some((skill) => skillKey(skill) === activeKey)) {
      return;
    }
    setActiveKey(filteredSkills[0] ? skillKey(filteredSkills[0]) : "");
  }, [activeKey, filteredSkills, skills]);

  useEffect(() => {
    setSelectedSkillKeys((current) => {
      const visibleKeys = new Set(filteredSkills.map(skillKey));
      const next = new Set(Array.from(current).filter((key) => visibleKeys.has(key)));
      return next.size === current.size ? current : next;
    });
  }, [filteredSkills]);

  const activeSkillId = splitSkillKey(activeKey);
  const detailQuery = useQuery({
    queryKey: queryKeys.skill(activeSkillId.command, activeSkillId.source),
    queryFn: () => fetchSkillLibraryDetail(activeSkillId.command, activeSkillId.source),
    enabled: Boolean(activeSkillId.command),
  });
  const activeSkill = detailQuery.data ?? filteredSkills.find((skill) => skillKey(skill) === activeKey) ?? null;
  async function copyCommand(command: string) {
    const text = `${command} `;
    try {
      if (!navigator.clipboard || typeof navigator.clipboard.writeText !== "function") {
        setCopyState(copy.copyFailed);
        return;
      }
      await navigator.clipboard.writeText(text);
      setCopyState(copy.copied);
    } catch {
      setCopyState(copy.copyFailed);
    }
  }

  function toggleSkillSelection(key: string, selected: boolean) {
    setSelectedSkillKeys((current) => {
      const next = new Set(current);
      if (selected) {
        next.add(key);
      } else {
        next.delete(key);
      }
      return next;
    });
  }

  function selectVisibleSkills() {
    setSelectedSkillKeys(new Set(filteredSkills.map(skillKey)));
  }

  function clearSelectedSkills() {
    setSelectedSkillKeys(new Set());
  }

  async function copySelectedSkillCommands() {
    if (!selectedSkills.length) {
      setCopyState(copy.bulkNoSelection);
      return;
    }
    const text = selectedSkills.map((skill) => `${skill.command} `).join("\n");
    try {
      if (!navigator.clipboard || typeof navigator.clipboard.writeText !== "function") {
        setCopyState(copy.copyFailed);
        return;
      }
      await navigator.clipboard.writeText(text);
      setCopyState(copy.copied);
    } catch {
      setCopyState(copy.copyFailed);
    }
  }

  return (
    <VListDetailPage
      className={styles.routeClass}
      hideHeader
      workspaceClassName={styles.workspaceClass}
      columnsClassName=""
      layoutId={WORKBENCH_LAYOUT_IDS.skills}
      resize={{ sidebar: { defaultWidth: 304, minWidth: 300, maxWidth: 520 } }}
      data-vui-domain-recipe="skills-workbench"
      ariaLabel={copy.title}
      eyebrow={copy.eyebrow}
      title={copy.title}
      meta={copy.subtitle}
      toolbar={(
        <AgentManagementModuleBar
          active="skills"
          actions={(
            <>
            <VIconButton
              type="button"
              className={styles.refreshButtonClass}
              label={
                syncMutation.isPending
                  ? copy.syncSourcesPending
                  : syncMutation.isError
                    ? copy.syncSourcesFailed
                    : copy.syncSources
              }
              icon={<CloudDownload size={15} />}
              isDisabled={syncMutation.isPending}
              onPress={() => syncMutation.mutate()}
            />
            <VIconButton
              type="button"
              className={styles.refreshButtonClass}
              label={copy.refresh}
              icon={<RefreshCw size={15} />}
              isDisabled={libraryQuery.isFetching}
              onPress={() => libraryQuery.refetch()}
            />
            </>
          )}
        />
      )}
      list={(
        <VSurface as="section" className={styles.listPanelClass} ariaLabel={copy.listTitle} tone="rail" padding="none">
          <VPanelHeader
            className={styles.panelHeaderClass}
            title={`${copy.listTitle} · ${filteredSkills.length} / ${skills.length}`}
            actions={skills.length > 0 && (
              <VButton
                type="button"
                variant="ghost"
                className={styles.filterButtonClass}
                aria-pressed={bulkSelectionMode}
                onPress={() => {
                  setBulkSelectionMode((current) => !current);
                  clearSelectedSkills();
                }}
              >
                {bulkSelectionMode ? copy.bulkExit : copy.bulkSelect}
              </VButton>
            )}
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
              aria-label={copy.title}
              value={sourceFilter}
              onValueChange={(value) => {
                if ((SOURCE_FILTERS as readonly string[]).includes(value)) {
                  setSourceFilter(value as SkillSourceFilter);
                }
              }}
              items={SOURCE_FILTERS.map((filter) => ({
                id: filter,
                label: sourceFilterLabel(filter, lang),
              }))}
            />
          </div>

          {bulkSelectionMode ? <VDenseToolbar className={styles.bulkToolbarClass} ariaLabel={copy.bulkSelected}>
            <div className={styles.bulkSummaryClass}>
              <CheckSquare size={15} />
              <strong className={styles.bulkSummaryTitleClass}>{copy.bulkSelected}</strong>
              <span>{selectedSkills.length} / {filteredSkills.length}</span>
            </div>
            {selectedSkills.length ? <VButton
              type="button"
              className={styles.primaryButtonClass}
              icon={<Copy size={14} />}
              onPress={copySelectedSkillCommands}
            >
              {copy.bulkCopyCommands}
            </VButton> : null}
            <VButton
              type="button"
              className={styles.filterButtonClass}
              icon={allVisibleSkillsSelected ? <Square size={14} /> : <CheckSquare size={14} />}
              isDisabled={!filteredSkills.length}
              disabledReason={copy.emptyList}
              onPress={allVisibleSkillsSelected ? clearSelectedSkills : selectVisibleSkills}
            >
              {allVisibleSkillsSelected ? copy.bulkClear : copy.bulkSelectVisible}
            </VButton>
          </VDenseToolbar> : null}

          <div className={styles.skillListClass}>
            {libraryQuery.isError ? (
              <VStateSurface className={styles.emptyStateClass} tone="error" title={copy.loadFailed} />
            ) : libraryQuery.isPending ? (
              <div className={styles.loadingListClass} role="status" aria-busy="true">
                <span className={styles.srOnlyClass}>{copy.loading}</span>
                {Array.from({ length: 6 }, (_, index) => (
                  <div key={index} className={styles.loadingRowClass} aria-hidden="true">
                    <span className={styles.loadingCheckClass} />
                    <span className={styles.loadingNameClass} />
                  </div>
                ))}
              </div>
            ) : filteredSkills.length === 0 ? (
              skills.length ? <div className={styles.noResults}>
                <p role="status">{copy.emptyList}</p>
                <VButton variant="secondary" onPress={() => { setSearchText(""); setSourceFilter("all"); }}>{copy.clearFilters}</VButton>
              </div> : null
            ) : (
              filteredSkills.map((skill) => {
                const key = skillKey(skill);
                const selected = selectedSkillKeys.has(key);
                const isActive = key === activeKey;
                return (
                  <div key={`${skill.path}-${skill.hash}`} className={bulkSelectionMode ? `${styles.selectableRowClass} ${styles.selectableRowSelectingClass}` : styles.selectableRowClass}>
                    {bulkSelectionMode ? <VTooltip content={`${copy.bulkSelected}: ${skill.name}`} width="compact">
                      <label className={styles.rowSelectClass}>
                        <VNativeInput
                          className={styles.hiddenCheckboxClass}
                          type="checkbox"
                          checked={selected}
                          aria-label={`${copy.bulkSelected}: ${skill.name}`}
                          onChange={(event) => toggleSkillSelection(key, event.target.checked)}
                        />
                        {selected ? <CheckSquare size={15} aria-hidden="true" /> : <Square size={15} aria-hidden="true" />}
                      </label>
                    </VTooltip> : null}
                    <VButton
                      type="button"
                      contentLayout="plain"
                      className={isActive ? `${styles.skillButtonBaseClass} ${styles.skillButtonActiveClass}` : styles.skillButtonBaseClass}
                      aria-pressed={isActive}
                      onPress={() => setActiveKey(key)}
                    >
                      <BookOpen size={16} className={styles.skillIconClass} aria-hidden="true" />
                      <span className={styles.skillCopyClass}>
                        <strong className={styles.skillNameClass}>{skill.name}</strong>
                        <small className={styles.sourceCaptionClass}>{sourceLabel(skill.source, lang)}</small>
                      </span>
                    </VButton>
                  </div>
                );
              })
            )}
          </div>
          {skills.length > 0 && <p className={styles.bulkReadOnlyNoteClass}>{copy.bulkReadOnlyReason}</p>}
        </VSurface>
      )}
      detail={(
        <VSurface as="section" className={styles.detailPanelClass} ariaLabel={copy.detailTitle} tone="panel" padding="none">
          {!skills.length && !libraryQuery.isPending && !libraryQuery.isError ? (
            <div className={styles.firstUse}>
              <Sparkles size={28} aria-hidden="true" />
              <h2>{copy.noSkills}</h2>
              <p>{copy.syncHint}</p>
              {syncMutation.isError && <p role="alert">{copy.syncSourcesFailed}</p>}
              <VButton icon={<CloudDownload size={15} />} variant="primary" isPending={syncMutation.isPending}
                onPress={() => syncMutation.mutate()}>{copy.syncSources}</VButton>
            </div>
          ) : activeSkill ? (
            <>
              <div className={styles.detailHeaderClass}>
                <div>
                  <VPanelHeader
                    eyebrow={copy.detailTitle}
                    title={activeSkill.name}
                    actions={<VStatusChip tone="neutral">{sourceLabel(activeSkill.source, lang)}</VStatusChip>}
                  />
                  <p className={styles.detailDescriptionClass}>{activeSkill.description || activeSkill.directoryName}</p>
                </div>
                <VButton
                  type="button"
                  className={styles.primaryButtonClass}
                  icon={<Copy size={15} />}
                  onPress={() => copyCommand(activeSkill.command)}
                >
                  {copy.copyCommand}
                </VButton>
              </div>

              <div className={styles.commandPanelClass}>
                <BookOpen size={17} />
                <div className={styles.commandBodyClass}>
                  <span className={styles.commandLabelClass}>{copy.command}</span>
                  <code className={styles.commandCodeClass}>{activeSkill.command} </code>
                </div>
                {copyState ? <strong className={styles.commandFeedbackClass}>{copyState}</strong> : null}
              </div>

              <details>
                <summary className={styles.metadataSummaryClass}>{lang === "zh" ? "文件信息" : "File information"}</summary>
                <div className={styles.metaGridClass}>
                  <span className={styles.metaLabelClass}>{copy.aliases}</span>
                  <strong className={styles.metaValueClass}>{activeSkill.aliases.join(", ") || "-"}</strong>
                  <span className={styles.metaLabelClass}>{copy.path}</span>
                  <VTooltip content={activeSkill.path} width="wide">
                    <strong className={styles.metaValueClass} tabIndex={0}>{activeSkill.path}</strong>
                  </VTooltip>
                  <span className={styles.metaLabelClass}>{copy.hash}</span>
                  <strong className={styles.metaValueClass}>{activeSkill.hash}</strong>
                  <span className={styles.metaLabelClass}>{copy.size}</span>
                  <strong className={styles.metaValueClass}>{formatBytes(activeSkill.contentLength, lang)}</strong>
                </div>
              </details>

              <section className={styles.surfacePanelClass}>
                <div className={styles.contentHeaderClass}>
                  <div>
                    <p className={styles.panelEyebrowClass}>{detailQuery.data ? copy.fullContent : copy.preview}</p>
                    <h3 className={styles.panelTitleClass}>SKILL.md</h3>
                  </div>
                  <FileText size={17} />
                </div>
                {detailQuery.isError && !detailQuery.data ? (
                  <div className={styles.detailErrorClass} role="alert">
                    <span>{copy.loadFailed}</span>
                    <VButton
                      type="button"
                      variant="secondary"
                      className={styles.detailErrorRetryClass}
                      onPress={() => void detailQuery.refetch()}
                    >
                      {copy.refresh}
                    </VButton>
                  </div>
                ) : detailQuery.isPending && !detailQuery.data ? (
                  <div className={styles.loadingDetailClass} role="status" aria-busy="true">
                    <span className={styles.srOnlyClass}>{copy.loading}</span>
                    <span className={styles.loadingLineClass} aria-hidden="true" />
                    <span className={styles.loadingLineClass} aria-hidden="true" />
                    <span className={styles.loadingLineClass} aria-hidden="true" />
                    <span className={styles.loadingLineShortClass} aria-hidden="true" />
                  </div>
                ) : (
                  <pre className={styles.contentPreClass}>{detailQuery.data?.content ?? activeSkill.preview}</pre>
                )}
                {detailQuery.data?.contentTruncated || activeSkill.previewTruncated ? (
                  <p className={styles.truncatedNoticeClass}>{copy.truncated}</p>
                ) : null}
              </section>

              <details className={styles.surfacePanelClass}>
                <summary className={styles.metadataSummaryClass}>{copy.rootPaths}</summary>
                {(libraryQuery.data?.roots ?? []).map((root) => (
                  <div key={root.path} className={styles.rootRowClass}>
                    <span className={styles.rootSourceClass}>{sourceLabel(root.source, lang)}</span>
                    <code className={styles.rootPathClass}>{root.path}</code>
                  </div>
                ))}
              </details>
            </>
          ) : libraryQuery.isPending || libraryQuery.isError ? null : (
            <VStateSurface
              fill
              className={styles.emptyDetailClass}
              tone="empty"
              title={copy.emptyDetail}
              icon={<Sparkles size={18} />}
            />
          )}
        </VSurface>
      )}
    />
  );
}
