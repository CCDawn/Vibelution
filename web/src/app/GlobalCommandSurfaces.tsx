/**
 * 全局命令面（workbench 根路由挂载，与 AppShell 并列）：全局快捷键分发 +
 * 命令面板 + 会话搜索。
 *
 * - Ctrl+K / ⌘K 在普通 Chat 中委托统一搜索；其他页面唤起 VCommandPalette；
 * - Ctrl+P / ⌘P 优先委托已挂载的 Chat 搜索；其他页面使用全局分页搜索；
 * - 快捷键基建见 web/src/shortcuts/；用户覆盖持久化到
 *   localStorage（vibelution.shortcuts.overrides），改键入口在设置页
 *   「快捷键」分区（ConfigShortcutsPanel），覆盖变更经订阅即时生效，无需重载。
 *
 * 本组件只渲染 portal 对话框，不进 AppShell 布局树；特性开关经
 * config 公共接口自行解析（与 AppShell 共享同一 react-query 缓存键）。
 */
import { useQuery } from "@tanstack/react-query";
import { useCallback, useEffect, useMemo, useState } from "react";
import { useNavigate } from "react-router-dom";

import { CONFIG_SETTINGS_SEARCH_ALIASES } from "../routes/configSettingsSearch";
import { fetchConfigBootstrap } from "../api/config";
import { queryKeys } from "../api/queryKeys";
import { VCommandPalette } from "../components/vui/product/workbench-shell/VCommandPalette";
import { VSessionSearchDialog } from "../components/vui/product/workbench-shell/VSessionSearchDialog";
import { useShellI18n } from "../i18n/useShellI18n";
import {
  resolveEffectiveBindings,
  type ShortcutCommandId,
  type ShortcutOverrides,
} from "../shortcuts/commands";
import {
  readStoredShortcutOverrides,
  subscribeStoredShortcutOverrides,
  writeStoredShortcutOverrides,
} from "../shortcuts/shortcutOverrides";
import { isAppleKeyboardPlatform } from "../shortcuts/platform";
import { useGlobalShortcuts } from "../shortcuts/useGlobalShortcuts";
import { requestSessionIndexSearch } from "../shortcuts/sessionSearchDispatch";
import { serializeChatRouteSelection, TASK_CENTER_HREF } from "../routes/chat/chatSelectionProjection";
import { useSessionSearchQuery } from "../routes/useSessionSearchQuery";
import { isWorkbenchDomainEnabled } from "./workbenchContract";
import {
  isCommandItem,
  readRecentCommandIds,
  recordRecentCommandId,
  resolvePaletteScope,
  withRecentGroupTop,
} from "./paletteScope";

export function GlobalCommandSurfaces() {
  const { lang, t } = useShellI18n();
  const navigate = useNavigate();

  const configQuery = useQuery({
    queryKey: queryKeys.configPublic(),
    queryFn: fetchConfigBootstrap,
  });
  const chatEnabled = isWorkbenchDomainEnabled(configQuery.data, "chat");

  const [surface, setSurface] = useState<"commands" | "search" | null>(null);
  const [paletteQuery, setPaletteQuery] = useState("");
  const [searchQuery, setSearchQuery] = useState("");
  // 命令面板最近使用（MRU）：只记面板内执行的命令条目（会话搜索不记）。
  const [recentCommandIds, setRecentCommandIds] = useState<readonly string[]>(() =>
    readRecentCommandIds(),
  );
  // 用户覆盖：与设置页改键（ConfigShortcutsPanel）共用同一 localStorage 存储；
  // 订阅变更即时重读，改键无需重载即对新分发生效。
  const [overrides, setOverrides] = useState<ShortcutOverrides>(() => readStoredShortcutOverrides());
  useEffect(() => {
    writeStoredShortcutOverrides(overrides);
  }, [overrides]);
  useEffect(
    () =>
      subscribeStoredShortcutOverrides(() => {
        setOverrides(readStoredShortcutOverrides());
      }),
    [],
  );

  const effective = useMemo(() => resolveEffectiveBindings(overrides), [overrides]);
  const isApple = useMemo(() => isAppleKeyboardPlatform(), []);

  // Keep the prefix editable while sharing Ctrl+P's paging, retry and result navigation.
  const paletteScope = useMemo(() => resolvePaletteScope(paletteQuery), [paletteQuery]);
  const prefixedSearch = surface === "commands" && paletteScope.kind === "sessions";
  const searchOpen = surface === "search" || prefixedSearch;
  const catalogSearch = useSessionSearchQuery({
    queryText: prefixedSearch ? paletteScope.text : searchQuery,
    filters: { agentId: "", teamId: "" },
    enabled: searchOpen,
  });

  const recordRecentPaletteCommand = useCallback((commandId: string) => {
    setRecentCommandIds((previous) => recordRecentCommandId(commandId, previous));
  }, []);

  const runCommand = useCallback(
    (commandId: ShortcutCommandId, binding = "") => {
      if (requestSessionIndexSearch(commandId, binding)) {
        setSurface(null);
        return;
      }
      if (commandId === "openCommandPalette") {
        setPaletteQuery("");
        setSurface(current => current === "commands" ? null : "commands");
      } else if (commandId === "openSessionSearch") {
        setSurface(current => current === "search" ? null : "search");
      }
    },
    [],
  );

  useGlobalShortcuts({
    effective,
    isApple,
    recording: false,
    onCommand: runCommand,
    onRecord: () => undefined,
  });

  const openSession = useCallback(
    (sessionId: string) => {
      setSurface(null);
      navigate({
        pathname: "/chat",
        search: serializeChatRouteSelection("", { kind: "session", sessionId }),
      });
    },
    [navigate],
  );

  const paletteItems = useMemo(() => {
    const navItems: { to: string; label: string; keywords: string }[] = [
      ...(chatEnabled ? [{ to: "/chat", label: t("navChat"), keywords: "chat 对话 会话" },
        { to: TASK_CENTER_HREF, label: lang === "zh" ? "任务中心" : "Task center", keywords: "tasks approvals 待审批 待继续 异常 全部会话" }] : []),
      ...(chatEnabled
        ? [{ to: "/finance", label: lang === "zh" ? "炒股智能体" : "Investment assistant", keywords: "finance 金融 炒股" }, { to: "/companions", label: t("navCompanions"), keywords: "companions 伴侣 虚拟人" }]
        : []),
      { to: "/teams", label: t("navTeams"), keywords: "teams 团队" },
      { to: "/kernel", label: lang === "zh" ? "运行诊断" : "Runtime diagnostics", keywords: "kernel 内核 运行内核 TaskLedger WorkRun" },
      { to: "/memory", label: t("navMemory"), keywords: "memory 记忆" },
      { to: "/memory/team", label: lang === "zh" ? "团队知识库" : "Team libraries", keywords: "knowledge base 知识库 共享 团队记忆" },
      { to: "/memory/knowledge", label: lang === "zh" ? "知识管理" : "Knowledge management", keywords: "knowledge sources 知识库 知识来源" },
      { to: "/agents", label: t("navAgents"), keywords: "agents 智能体 助手 prompts skills tools" },
      { to: "/agents/prompts", label: t("navPrompts"), keywords: "prompts 提示词 提示模板 templates" },
      { to: "/agents/tools", label: t("navTools"), keywords: "tools 工具" },
      { to: "/agents/skills", label: t("navSkills"), keywords: "skills 技能" },
      { to: "/logs", label: t("navLogs"), keywords: "logs 日志" },
      { to: "/usage", label: t("navUsage"), keywords: "usage 用量 统计" },
      { to: "/git", label: t("navGit"), keywords: "git 版本 提交 变更" },
      // 设置页导航：落地位置由 settingsNavigation 统一裁决（意图 > 上次停留 > 默认）。
      { to: "/config", label: t("navConfig"), keywords: "config settings 配置 设置 偏好 preferences" },
      ...CONFIG_SETTINGS_SEARCH_ALIASES.map(({ groupId, pageId, terms }) => ({
        to: "/config?" + new URLSearchParams({ section: groupId, page: pageId }),
        label: pageId === "model-connection" ? (lang === "zh" ? "模型服务" : "Model services")
          : pageId === "runtime-context" ? (lang === "zh" ? "上下文与恢复" : "Context and recovery")
          : (lang === "zh" ? "界面与外观" : "Appearance"),
        keywords: terms.join(" "),
      })),
    ];
    // MRU 只记录命令面板内执行的条目。
    const runWithRecent = (commandId: string, run: () => void) => () => {
      recordRecentPaletteCommand(commandId);
      run();
    };
    const baseItems = [
      ...navItems.map((item) => ({
        id: `nav:${item.to}`,
        label: item.label,
        detail: lang === "en" ? "Navigation" : "导航",
        group: lang === "en" ? "Navigation" : "导航",
        keywords: item.keywords,
        onRun: runWithRecent(`nav:${item.to}`, () => navigate(item.to)),
      })),
      {
        id: "action:open-session-search",
        label: lang === "en" ? "Search all sessions" : "搜索全部会话",
        detail: lang === "en" ? "Open the session search dialog (Ctrl+P)" : "打开会话搜索（Ctrl+P）",
        group: lang === "en" ? "Actions" : "动作",
        keywords: "search session 会话 搜索 find",
        onRun: runWithRecent("action:open-session-search", () => runCommand("openSessionSearch")),
      },
    ];
    // `>` 命令模式过滤掉导航条目；有记录时注入「最近使用」分组置顶（去重）。
    const scopedItems = paletteScope.kind === "commands" ? baseItems.filter(isCommandItem) : baseItems;
    return withRecentGroupTop(scopedItems, recentCommandIds, lang === "en" ? "Recent" : "最近使用");
  }, [
    chatEnabled,
    lang,
    navigate,
    t,
    paletteScope.kind,
    recordRecentPaletteCommand,
    recentCommandIds,
  ]);

  const commandsOnly = paletteScope.kind === "commands";
  const paletteLabels = {
    searchPlaceholder: commandsOnly
      ? (lang === "en" ? "Run a command…" : "运行命令…")
      : (lang === "en" ? "Search commands or navigation…" : "搜索命令或导航…"),
    emptyTitle: lang === "en" ? "No matching commands" : "没有匹配的命令",
    hint: lang === "en" ? "↑↓ select · Enter run · Esc close" : "↑↓ 选择 · Enter 执行 · Esc 关闭",
  };

  const sessionItems = useMemo(
    () =>
      catalogSearch.sessions.map((session) => ({
        id: session.id,
        title: session.title || session.id,
        detail: session.taskSummary || session.resultCard?.summary || "",
        meta: [session.agentDisplayName || session.agentId || "", session.updatedAt || session.lastActive || ""]
          .filter(Boolean)
          .join(" · "),
        highlight: catalogSearch.debouncedQueryText,
        onOpen: () => openSession(session.id),
      })),
    [catalogSearch.sessions, catalogSearch.debouncedQueryText, openSession],
  );

  if (!searchOpen) {
    return (
      <VCommandPalette
        open={surface === "commands"}
        onOpenChange={open => setSurface(open ? "commands" : null)}
        items={paletteItems}
        labels={paletteLabels}
        matchQuery={commandsOnly ? paletteScope.text : undefined}
        maxVisible={7}
        query={paletteQuery}
        onQueryChange={setPaletteQuery}
        data-vui="global-command-palette"
      />
    );
  }
  return (
    <VSessionSearchDialog
      open
      onOpenChange={open => { if (!open) setSurface(null); }}
      query={prefixedSearch ? paletteQuery : searchQuery}
      onQueryChange={prefixedSearch ? setPaletteQuery : setSearchQuery}
      items={sessionItems}
      loading={catalogSearch.isLoading}
      error={catalogSearch.searchError}
      onRetry={() => void catalogSearch.retrySearch()}
      retrying={catalogSearch.isFetching}
      hasMore={catalogSearch.hasMore}
      loadingMore={catalogSearch.isLoadingMore}
      onLoadMore={() => void catalogSearch.loadMore()}
      totalEstimate={catalogSearch.totalEstimate}
      labels={{
        searchPlaceholder: lang === "en" ? "Search all sessions…" : "搜索全部会话…",
        emptyTitle: lang === "en" ? "No matching sessions" : "没有匹配的会话",
        emptyHint: lang === "en" ? "Try another keyword" : "换个关键词试试",
        loadMore: lang === "en" ? "Load more" : "加载更多",
        loadingMore: lang === "en" ? "Loading…" : "加载中…",
        errorTitle: lang === "en" ? "Search request failed" : "搜索请求失败",
        retry: lang === "en" ? "Retry" : "重试",
        hint: lang === "en" ? "↑↓ select · Enter open · Esc close" : "↑↓ 选择 · Enter 打开 · Esc 关闭",
        resultSummary: (loaded: number, total: number) =>
          lang === "en" ? `Loaded ${loaded} of about ${total}` : `已加载 ${loaded} / 共约 ${total} 条`,
      }}
      data-vui="global-session-search"
    />
  );
}
