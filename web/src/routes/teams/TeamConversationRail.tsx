import type { ReactNode } from "react";
import type { AgentInstance, ChatRoomDetail, Team, TeamMember } from "../../api/types";
import { VButton } from "../../components/vui";
import { agentDisplayInfo } from "../agentDisplay";
import styles from "./TeamConversationRail.styles";

export function teamMemberDisplay(member: TeamMember, agentsById: ReadonlyMap<string, Partial<AgentInstance>> | undefined, lang: "zh" | "en") {
  const info = agentDisplayInfo(agentsById?.get(member.agentId), lang, { name: member.agentName || undefined, templateId: member.role });
  return { name: info.name === member.agentId ? info.functionLabel : info.name, role: member.role.includes("_") ? info.functionLabel : member.role };
}

export function teamMemberSessionId(member: TeamMember, room: ChatRoomDetail | null) {
  return String(room?.participants?.find((participant) => participant.kind !== "user" && participant.agentId === member.agentId)?.sessionId || "").trim();
}

export function TeamConversationRail({ team, room, lang, selectedMemberId, groupSelected, onOpenGroup, onOpenMember, navigation, agentsById, onConfigureMember, onSyncRoom, syncPending, syncDisabledReason, syncError, memberConfiguration }: {
  team: Team; room: ChatRoomDetail | null; lang: "zh" | "en"; selectedMemberId: string; groupSelected: boolean;
  onOpenGroup: () => void; onOpenMember: (member: TeamMember, sessionId: string) => void; navigation?: ReactNode;
  agentsById?: ReadonlyMap<string, Partial<AgentInstance>>;
  onConfigureMember?: (memberId: string) => void;
  onSyncRoom?: () => void;
  syncPending?: boolean;
  syncDisabledReason?: string;
  syncError?: string;
  memberConfiguration?: ReactNode;
}) {
  const zh = lang === "zh";
  const memberEntries = team.members.map((member) => {
    const sessionId = teamMemberSessionId(member, room);
    const display = teamMemberDisplay(member, agentsById, lang);
    const stale = member.agentStatus === "stale";
    return {
      id: member.memberId, title: display.name, subtitle: display.role,
      avatar: display.name.slice(0, 1), selected: selectedMemberId === member.memberId,
      disabled: !sessionId || stale, stale, unsynced: !sessionId && !stale,
      onClick: () => onOpenMember(member, sessionId),
    };
  });
  // Syncing a team room restores every member session at once, so the room-level
  // action lives once above the list instead of repeating on every member row.
  const unsyncedCount = memberEntries.filter((entry) => entry.unsynced).length;
  const showSyncNotice = Boolean(onSyncRoom) && unsyncedCount > 0;
  const syncNoticeTitle = zh
    ? `${unsyncedCount} 位成员的会话尚未同步`
    : unsyncedCount === 1 ? "1 member session is not synced yet" : `${unsyncedCount} member sessions are not synced yet`;
  const entries = [{ id: "group", title: team.name, subtitle: zh ? `团队讨论 · ${team.members.length} 位成员` : `Team discussion · ${team.members.length} members`, avatar: zh ? "团" : "T", selected: groupSelected, disabled: false, stale: false, unsynced: false, onClick: onOpenGroup }, ...memberEntries];
  return <nav aria-label={zh ? "团队与成员对话" : "Team and member conversations"} className={styles.root}>
    <div className={styles.entries}><p className={styles.heading}>{zh ? "团队与成员" : "Team and members"}</p>
      {showSyncNotice ? <div className={styles.syncNotice} role="group" aria-label={zh ? "成员会话同步" : "Member session sync"}>
        <div className={styles.syncNoticeCopy}>
          <p className={styles.syncNoticeTitle}>{syncNoticeTitle}</p>
          <p className={styles.syncNoticeHint}>{zh ? "同步后就能在左侧直接打开与成员的对话。" : "Sync once to open conversations with each member from here."}</p>
        </div>
        <VButton density="compact" variant="secondary" className={styles.syncNoticeAction} aria-label={zh ? "同步成员会话" : "Sync member sessions"}
          isPending={syncPending} isDisabled={Boolean(syncPending) || Boolean(syncDisabledReason)}
          disabledReason={syncPending ? undefined : syncDisabledReason}
          onClick={() => onSyncRoom?.()}>
          {zh ? "同步会话" : "Sync sessions"}
        </VButton>
      </div> : null}
      {syncError ? <p role="alert" className={styles.recoveryHint}>{syncError}</p> : null}
      {entries.map((entry) => <div key={entry.id} className={styles.entryGroup}><VButton variant="ghost" contentLayout="plain" aria-label={entry.title + (zh ? entry.id === "group" ? " · 团队讨论" : " · 成员对话" : entry.id === "group" ? " · Team discussion" : " · Member conversation")} aria-pressed={entry.selected}
        isDisabled={entry.disabled} disabledReason={entry.disabled ? zh ? "成员会话尚不可用，请先同步成员会话或检查成员配置" : "Sync member sessions or check the member configuration first" : undefined}
        className={styles.entry} onClick={entry.onClick}>
        <span className={styles.identity}><span className={styles.avatar}>{entry.avatar}</span><span className={styles.copy}><span className={styles.name} title={entry.title}>{entry.title}</span><span className={styles.role} title={entry.subtitle}>{entry.subtitle}</span></span>
          {entry.unsynced ? <span className={styles.statusTag}>{zh ? "未同步" : "Not synced"}</span> : null}
          {entry.stale ? <span className={styles.statusTag}>{zh ? "待配置" : "Setup needed"}</span> : null}
        </span>
      </VButton>{entry.disabled && entry.stale && onConfigureMember ? <div className={styles.recovery}>
        <span className={styles.recoveryHint}>{zh ? "成员配置不可用" : "Member configuration unavailable"}</span>
        <VButton density="compact" variant="secondary" aria-label={`${entry.title} · ${zh ? "配置成员" : "Configure member"}`} onClick={() => onConfigureMember(entry.id)}>
          {zh ? "配置成员" : "Configure member"}
        </VButton>
      </div> : null}</div>)}
    </div>
    {navigation ? <div className={styles.navigation}>{navigation}</div> : null}
    {memberConfiguration}
  </nav>;
}
