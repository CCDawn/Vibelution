import { sessionIsAtRest } from "./sessionActivityState";
import "../design/route-css/companions.tailwind.css";

import { useQuery } from "@tanstack/react-query";
import { ArrowRight, Clock3, Sparkles } from "lucide-react";

import { listVirtualHumanCompanions } from "../api/agentPlugins";
import { queryKeys } from "../api/queryKeys";
import { VButton, VPage, VRouteLinkButton, VStateSurface, VStatusChip, VUI_WORKBENCH_PANE_CLASS } from "../components/vui";
import { CompanionCardSkeleton } from "../app/PageFrameLoadingShell";
import { usePageVisibility } from "../app/pollingPolicy";
import { useShellI18n } from "../i18n/useShellI18n";
import { useChatRouteSelection } from "./chat/useChatRouteSelection";
import { agentCenterConfigRoute } from "./agentCenterRoutes";
import { CompanionPortrait } from "./companions/CompanionPortrait";
import {
  companionAbout,
  companionIdentity,
  currentLifeActivity,
  formatCompanionLocalTime,
  formatLifeTime,
  lifeMoodLabel,
} from "./companions/companionPresentation";
import styles from "./companions/companions.styles";
import {
  isSessionActivitySeen,
  markSessionActivitySeen,
} from "./sessionActivityIndicator";

const COPY = {
  zh: {
    kicker: "Virtual humans",
    title: "人物大厅",
    subtitle: "查看人物近况，或进入房间继续你们的对话。",
    count: "位已启用人物",
    living: "正在生活",
    paused: "生活已暂停",
    enter: "进入她的房间",
    profile: "查看人物档案",
    localTime: "她那里",
    codeRole: "PERSONAL COMPANION",
    now: "此刻正在",
    mood: "今天的心情",
    relationship: "与你的关系",
    tomorrow: "明日安排",
    relationshipEmpty: "还在慢慢熟悉",
    newMessage: "有新消息",
    tomorrowEmpty: "等待今晚规划",
    loading: "正在载入人物大厅",
    loadFailed: "人物大厅暂时不可用",
    retry: "重新载入",
    empty: "还没有启用虚拟人的 Agent",
    emptyHint: "在 Agent 管理中选择一个 Agent，并在“能力绑定”里启用虚拟人生活插件。",
    manage: "前往 Agent 管理",
    footerLeft: "暂停期间可以继续聊天，人物不会按日程发起新活动。",
    footerRight: "进入房间可查看历史消息。",
  },
  en: {
    kicker: "Virtual humans",
    title: "Companion lobby",
    subtitle: "Check in on a companion or open their room to continue your conversation.",
    count: "enabled people",
    living: "Living now",
    paused: "Life paused",
    enter: "Enter her room",
    profile: "View profile",
    localTime: "Local time",
    codeRole: "PERSONAL COMPANION",
    now: "Living now",
    mood: "Today's mood",
    relationship: "Your relationship",
    tomorrow: "Tomorrow",
    relationshipEmpty: "Still getting acquainted",
    newMessage: "New message",
    tomorrowEmpty: "Planning tonight",
    loading: "Loading companion lobby",
    loadFailed: "Companion lobby is unavailable",
    retry: "Retry",
    empty: "No Agent has the virtual-human plugin enabled",
    emptyHint: "Choose an Agent in Agent Management and enable Virtual Human Life under Capabilities.",
    manage: "Open Agent Management",
    footerLeft: "You can still chat while scheduled activities are paused.",
    footerRight: "Open a room to read earlier messages.",
  },
} as const;

export function CompanionsRoute() {
  const { lang } = useShellI18n();
  const copy = COPY[lang];
  const { openCompanionSession } = useChatRouteSelection();
  const pageVisible = usePageVisibility();
  const companionsQuery = useQuery({
    queryKey: queryKeys.virtualHumanCompanions(),
    queryFn: listVirtualHumanCompanions,
    refetchInterval: pageVisible ? 30_000 : false,
  });
  const companions = companionsQuery.data ?? [];

  return (
    <VPage
      ariaLabel={copy.title}
      className={styles.route}
      data-vui-domain-recipe="virtual-human-companion-lobby"
    >
      <header className={styles.hero}>
        <div className={styles.heroCopy}>
          <p className={styles.kicker}>{copy.kicker}</p>
          <h1 className={styles.title}>{copy.title}</h1>
          <p className={styles.subtitle}>{copy.subtitle}</p>
        </div>
        {!companionsQuery.isPending && !companionsQuery.isError ? (
          <div className={styles.count} aria-label={`${companions.length} ${copy.count}`}>
            <strong>{companions.length}</strong>
            <span>{copy.count}</span>
          </div>
        ) : null}
      </header>

      {companionsQuery.isPending ? (
        <section className={styles.grid} aria-label={copy.title} aria-busy="true">
          <span className={styles.srOnly}>{copy.loading}</span>
          <CompanionCardSkeleton />
        </section>
      ) : companionsQuery.isError ? (
        <div className={styles.stateHost}>
          <VStateSurface
            title={copy.loadFailed}
            tone="error"
            actions={(
              <VButton type="button" isPending={companionsQuery.isFetching} onPress={() => companionsQuery.refetch()}>
                {copy.retry}
              </VButton>
            )}
          >
            {companionsQuery.error instanceof Error ? companionsQuery.error.message : copy.loadFailed}
          </VStateSurface>
        </div>
      ) : companions.length === 0 ? (
        <div className={styles.stateHost}>
          <VStateSurface
            title={copy.empty}
            tone="empty"
            icon={<Sparkles size={15} />}
            actions={<VRouteLinkButton to="/agents">{copy.manage}</VRouteLinkButton>}
          >
            {copy.emptyHint}
          </VStateSurface>
        </div>
      ) : (
        <section className={styles.grid} aria-label={copy.title}>
          {companions.map((companion) => {
            const paused = Boolean(companion.snapshot.state?.lifePaused);
            const activity = paused ? null : currentLifeActivity(companion.snapshot);
            const activityLabel = paused ? (lang === "zh" ? "日程状态" : "Schedule") : copy.now;
            const relationship = String(companion.snapshot.state?.relationshipSummary || "").trim();
            const tomorrowCount = companion.snapshot.tomorrowSchedule?.activities.length ?? 0;
            const sessionActivity = companion.sessionActivity;
            const activityStamp = String(sessionActivity?.activityStamp || "").trim();
            const hasUnread = Boolean(
              activityStamp
              && sessionIsAtRest(sessionActivity ?? {})
              && !isSessionActivitySeen(companion.directSessionId, activityStamp),
            );
            const openCompanion = () => {
              if (activityStamp) {
                markSessionActivitySeen(companion.directSessionId, activityStamp);
              }
              openCompanionSession(
                companion.directSessionId,
                companion.agentId,
                {
                  returnLabel: lang === "zh" ? "人物大厅" : "Companion lobby",
                  telemetrySource: "virtual_human_companion_lobby",
                },
              );
            };
            return (
              <article
                key={companion.agentId}
                className={`${VUI_WORKBENCH_PANE_CLASS} ${styles.card}`}
                data-companion-id={companion.agentId}
              >
                <div className={styles.cardCopy}>
                  <div className={styles.presenceRow}>
                    <span className={styles.presenceStatus}>
                      <VStatusChip tone={paused ? "warning" : "success"}>
                        {paused ? copy.paused : copy.living}
                      </VStatusChip>
                      {hasUnread ? <span className={styles.unreadBadge}>{copy.newMessage}</span> : null}
                    </span>
                    <span className={styles.localTime}>
                      {copy.localTime} · {formatCompanionLocalTime(companion.snapshot, lang)}
                    </span>
                  </div>

                  <div className={styles.identityBlock}>
                    <p className={styles.identityCode}>{companion.agentCode} · {copy.codeRole}</p>
                    <h2>{companion.displayName}</h2>
                    <p className={styles.identity}>{companionIdentity(companion)}</p>
                    <p className={styles.about}>{paused ? (lang === "zh" ? "日程已暂停，你仍可以进入房间和她聊天。" : "Scheduled activity is paused. You can still chat in the room.") : companionAbout(companion)}</p>
                  </div>

                  <section className={styles.nowCard} aria-label={activityLabel}>
                    <span className={styles.nowIcon} aria-hidden="true"><Clock3 size={18} /></span>
                    <span className={styles.nowCopy}>
                      <span>{activityLabel}</span>
                      <strong>{paused ? (lang === "zh" ? "已暂停" : "Paused") : activity?.title || copy.living}</strong>
                    </span>
                    <time className={styles.nowTime}>
                      {activity ? `${formatLifeTime(activity.startAt, lang)}–${formatLifeTime(activity.endAt, lang)}` : ""}
                    </time>
                  </section>

                  <div className={styles.relationshipStrip}>
                    <span><small>{copy.mood}</small><strong>{lifeMoodLabel(companion.snapshot, lang)}</strong></span>
                    <span><small>{copy.relationship}</small><strong>{relationship || copy.relationshipEmpty}</strong></span>
                    <span><small>{copy.tomorrow}</small><strong>{tomorrowCount ? `${tomorrowCount}` : copy.tomorrowEmpty}</strong></span>
                  </div>

                  <div className={styles.cardActions}>
                    <VButton
                      type="button"
                      className={styles.primaryAction}
                      onPress={openCompanion}
                      trailingIcon={<ArrowRight size={16} aria-hidden="true" />}
                    >
                      {copy.enter}
                    </VButton>
                    <VRouteLinkButton
                      variant="secondary"
                      className={styles.secondaryAction}
                      to={agentCenterConfigRoute({
                        agentId: companion.agentId,
                        pane: "config",
                        returnTo: "/companions",
                        returnLabel: "companions",
                      })}
                    >
                      {copy.profile}
                    </VRouteLinkButton>
                  </div>
                </div>

                <CompanionPortrait companion={companion} className={styles.cardPortrait} />
              </article>
            );
          })}
        </section>
      )}

      <footer className={styles.footer}>
        {companions.some((person) => person.snapshot.state?.lifePaused) ? <span>{copy.footerLeft}</span> : null}
        <span>{copy.footerRight}</span>
      </footer>
    </VPage>
  );
}
