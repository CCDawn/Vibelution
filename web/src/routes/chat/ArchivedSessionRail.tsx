import { ArchiveRestore } from "lucide-react";
import { useMemo, useState } from "react";

import type { SessionSummary } from "../../api/types";
import { VButton, VIconButton, VInput, VStateSurface } from "../../components/vui";
import type { TranslationKey } from "../../i18n/dictionary";
import { isSessionArchived } from "../conversationIndexModel";
import { sessionBlocksMutation } from "../sessionActivityState";
import { archiveSortStamp, sortArchivedSessions, visibleArchivedSessions } from "./archivedSessionRailModel";
import type { SessionListPreferences } from "./sessionListPreferences";
import styles from "./ArchivedSessionRail.styles";

type ArchivedSessionRailProps = {
  sessions: readonly SessionSummary[];
  totalCount: number;
  preferences: SessionListPreferences;
  loading: boolean;
  error: string;
  errors: Record<string, string>;
  activeSessionId: string | null;
  pendingIds?: ReadonlySet<string>;
  lang: "zh" | "en";
  t: (key: TranslationKey) => string;
  onOpen: (sessionId: string) => void;
  onUnarchive: (session: SessionSummary) => void;
  onRetry: () => void;
};

export function ArchivedSessionRail({
  sessions, totalCount, preferences, loading, error, errors, activeSessionId,
  pendingIds, lang, t, onOpen, onUnarchive, onRetry,
}: ArchivedSessionRailProps) {
  const [expanded, setExpanded] = useState(false);
  const [query, setQuery] = useState("");
  const { sortBy, timelineGrouping } = preferences;
  const zh = lang === "zh";
  const searchLabel = zh ? "搜索归档会话" : "Search archived chats";
  const dates = useMemo(() => new Intl.DateTimeFormat(zh ? "zh-CN" : "en-US", { dateStyle: "medium" }), [zh]);
  const sorted = useMemo(() => sortArchivedSessions(sessions, sortBy), [sessions, sortBy]);
  const term = query.trim().toLowerCase();
  const matches = useMemo(() => term ? sorted.filter((row) =>
    [row.title, row.agentDisplayName, row.taskSummary].some((text) => text?.toLowerCase().includes(term)),
  ) : sorted, [sorted, term]);
  const visible = visibleArchivedSessions(matches, expanded);
  const count = Math.max(totalCount, sessions.length);
  const day = (row: SessionSummary) => {
    const stamp = archiveSortStamp(row, sortBy);
    return stamp ? dates.format(stamp) : (zh ? "日期未知" : "Undated");
  };

  return (
    <section className={styles.section} data-vui="archived-session-rail" aria-label={t("archivedSessionsGroup")}>
      <VInput type="search" className={styles.search} value={query} autoComplete="off" placeholder={searchLabel} aria-label={searchLabel}
        onChange={(event) => { setQuery(event.currentTarget.value); setExpanded(false); }} />
      <div className={styles.count} role="status">
        {loading ? t("loadingSession") : term
          ? (zh ? `匹配 ${matches.length} 条` : `${matches.length} matches`)
          : (zh ? `共 ${count} 条会话` : `${count} ${count === 1 ? "chat" : "chats"}`)}
      </div>
      {error && <VStateSurface tone="error" density="compact" title={error}
        actions={<VButton data-archive-retry="" variant="secondary" onPress={onRetry}>{zh ? "重试" : "Retry"}</VButton>} />}
      {!loading && !error && !matches.length && <VStateSurface tone="empty" title={term
        ? (zh ? "没有匹配的归档会话" : "No matching archived chats") : t("noArchivedSessions")} />}
      {visible.map((row, index) => {
        const date = day(row);
        const title = row.title || row.agentDisplayName || row.id;
        const busy = pendingIds?.has(row.id);
        const action = t(busy ? "unarchiveSessionBusy" : "unarchiveSession");
        return (
          <div key={row.id} data-archive-id={row.id}>
            {timelineGrouping && (!index || day(visible[index - 1]) !== date) && <h3 className={styles.date}>{date}</h3>}
            <div className={styles.row}>
              <VButton variant="ghost" className={styles.open} contentLayout="plain"
                aria-current={row.id === activeSessionId ? "page" : undefined}
                title={title} onPress={() => onOpen(row.id)}>
                <span className={styles.title}>{title}</span>
                <span className={styles.meta}>{[row.agentDisplayName, !timelineGrouping && date].filter(Boolean).join(" · ")}</span>
              </VButton>
              <VIconButton className={styles.action} label={`${action} ${title}`} tooltip={action} icon={<ArchiveRestore size={16} aria-hidden="true" />}
                isDisabled={busy || sessionBlocksMutation(row) || !isSessionArchived(row) || row.archiveState?.source === "agent_archive"}
                onPress={() => onUnarchive(row)} />
            </div>
            {errors[row.id] && <p role="alert" className={styles.error}>{errors[row.id]}</p>}
          </div>
        );
      })}
      {visible.length < matches.length && (
        <VButton variant="ghost" className={styles.action} onPress={() => setExpanded(true)}>
          {t("showMoreArchivedSessions")} ({matches.length - visible.length})
        </VButton>
      )}
    </section>
  );
}
