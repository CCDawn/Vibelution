/** The archive temporarily replaces the Agent directory in the same pane. */
import {
  lazy,
  Suspense,
  type Dispatch,
  type MouseEvent as ReactMouseEvent,
  type SetStateAction,
} from "react";

import type { AgentInstance, ConversationSummary, SessionSummary, Team } from "../../api/types";
import type { TranslationKey } from "../../i18n/dictionary";
import { AgentConversationDirectory } from "../AgentConversationDirectory";
import type { AgentContextMenuState } from "../AgentContextMenu";
import type { ModelLabelResolver } from "../agentDisplay";
import styles from "../ChatCodingRoute.styles";
import { ArchivedSessionRail } from "./ArchivedSessionRail";
import { ChatConversationIndexPanelContent } from "./ChatConversationIndexPanelContent";
import { avatarInitials } from "./chatRoutePresentation";
import type { SessionListPreferences } from "./sessionListPreferences";
import type { AgentRenameDraft } from "./useChatAgentDirectoryActions";

const AgentRenameDialog = lazy(() =>
  import("../AgentRenameDialog").then((module) => ({
    default: module.AgentRenameDialog,
  })),
);
const AgentContextMenu = lazy(() =>
  import("../AgentContextMenu").then((module) => ({
    default: module.AgentContextMenu,
  })),
);

export type ChatConversationIndexPanelProps = {
  activeGroupRoomId: string;
  activeSessionId: string | null;
  agentContextMenu: AgentContextMenuState | null;
  agentRenameDraft: AgentRenameDraft | null;
  allVisibleSessions: SessionSummary[];
  archiveVisibleAgents: AgentInstance[];
  archivedSessions: SessionSummary[];
  archivedSessionsPending: boolean;
  archivedTotalEstimate: number;
  cancelAgentRename: () => void;
  contextMenuAgentArchivePending: boolean;
  conversationIndexLoading: boolean;
  createSessionMutation: { isPending: boolean };
  directoryFilterText: string;
  formatConversationIndexTime: (value: string) => string;
  handleArchiveAgent: (agent: AgentInstance) => void;
  handleArchiveSession: (session: SessionSummary) => void;
  handleCreateAgentSession: (agent: AgentInstance) => void;
  handleOpenAgent: (agent: AgentInstance) => boolean;
  handleOpenAgentConfig: (agent: AgentInstance, latestSession: SessionSummary | null) => void;
  handleOpenAgentLatestSession: (agent: AgentInstance, latestSession: SessionSummary | null) => void;
  handleOpenDirectSession: (sessionId: string) => void;
  handleOpenGroupRoom: (roomId: string) => void;
  handleRenameAgent: (agent: AgentInstance) => void;
  lang: "zh" | "en";
  openAgentContextMenu: (
    event: ReactMouseEvent<HTMLElement>,
    agent: AgentInstance,
    latestSession: SessionSummary | null,
  ) => void;
  renameAgentMutation: { isPending: boolean };
  resolveModelLabel: ModelLabelResolver;
  runtimeRunningSessionIds: readonly string[];
  /** Fresh local optimistic turns; outranks a summary stuck on ``ready``. */
  optimisticRunningSessionIds?: readonly string[];
  selectedChatAgentId: string;
  sessionArchiveMutation: { pendingIds?: ReadonlySet<string> };
  sessionComposerErrors: Record<string, string>;
  sessionIdsNeedingApproval: readonly string[];
  sessionListPrefs: SessionListPreferences;
  sessionsBlockingError: boolean;
  sessionsErrorMessage: string;
  sessionsTransientError: boolean;
  setAgentContextMenu: Dispatch<SetStateAction<AgentContextMenuState | null>>;
  setAgentRenameDraftName: (draftName: string) => void;
  showArchivedSessions: boolean;
  statusLabel: (status: string) => string;
  submitAgentRename: () => void;
  t: (key: TranslationKey) => string;
  teamRoomsByTeamId: ReadonlyMap<string, readonly ConversationSummary[]>;
  teams: Team[];
  archiveError: string;
  onRetryArchive: () => void;
};

export function ChatConversationIndexPanel({
  activeGroupRoomId,
  activeSessionId,
  agentContextMenu,
  agentRenameDraft,
  allVisibleSessions,
  archiveVisibleAgents,
  archivedSessions,
  archivedSessionsPending,
  archivedTotalEstimate,
  cancelAgentRename,
  contextMenuAgentArchivePending,
  conversationIndexLoading,
  createSessionMutation,
  directoryFilterText,
  formatConversationIndexTime,
  handleArchiveAgent,
  handleArchiveSession,
  handleCreateAgentSession,
  handleOpenAgent,
  handleOpenAgentConfig,
  handleOpenAgentLatestSession,
  handleOpenDirectSession,
  handleOpenGroupRoom,
  handleRenameAgent,
  lang,
  openAgentContextMenu,
  renameAgentMutation,
  resolveModelLabel,
  runtimeRunningSessionIds,
  optimisticRunningSessionIds,
  selectedChatAgentId,
  sessionArchiveMutation,
  sessionComposerErrors,
  sessionIdsNeedingApproval,
  sessionListPrefs,
  sessionsBlockingError,
  sessionsErrorMessage,
  sessionsTransientError,
  setAgentContextMenu,
  setAgentRenameDraftName,
  showArchivedSessions,
  statusLabel,
  submitAgentRename,
  t,
  teamRoomsByTeamId,
  teams,
  archiveError,
  onRetryArchive,
}: ChatConversationIndexPanelProps) {
  if (showArchivedSessions) {
    return (
      <ArchivedSessionRail
        sessions={archivedSessions}
        totalCount={archivedTotalEstimate}
        preferences={sessionListPrefs}
        loading={archivedSessionsPending}
        error={archiveError}
        onRetry={onRetryArchive}
        lang={lang}
        t={t}
        activeSessionId={activeSessionId}
        pendingIds={sessionArchiveMutation.pendingIds}
        errors={sessionComposerErrors}
        onOpen={handleOpenDirectSession}
        onUnarchive={handleArchiveSession}
      />
    );
  }

  return (
    <ChatConversationIndexPanelContent
      styles={styles}
      loadingLabel={t("loadingSession")}
      sessionsErrorMessage={sessionsErrorMessage}
      sessionComposerSessionsError={sessionComposerErrors.__sessions__}
      sessionsTransientError={sessionsTransientError}
      sessionsBlockingError={sessionsBlockingError}
      conversationIndexLoading={conversationIndexLoading}
      isEmpty={false}
      emptyTitle={t("noSessionsYet")}
    >
      <AgentConversationDirectory
        activeAgentId={selectedChatAgentId}
        activeSessionId={activeSessionId}
        activeGroupRoomId={activeGroupRoomId}
        agents={archiveVisibleAgents}
        avatarInitials={avatarInitials}
        filterText={directoryFilterText}
        formatTime={formatConversationIndexTime}
        lang={lang}
        resolveModelLabel={resolveModelLabel}
        runtimeRunningSessionIds={runtimeRunningSessionIds}
        optimisticRunningSessionIds={optimisticRunningSessionIds}
        sessions={allVisibleSessions}
        sessionIdsNeedingApproval={sessionIdsNeedingApproval}
        statusLabel={statusLabel}
        teams={teams}
        teamRoomsByTeamId={teamRoomsByTeamId}
        onContextMenu={openAgentContextMenu}
        onOpenAgent={(agent) => {
          if (!handleOpenAgent(agent)) {
            handleCreateAgentSession(agent);
          }
        }}
        onOpenGroupRoom={handleOpenGroupRoom}
      />
      {agentContextMenu ? (
        <Suspense fallback={null}>
          <AgentContextMenu
            archivePending={contextMenuAgentArchivePending}
            createPending={createSessionMutation.isPending}
            renamePending={renameAgentMutation.isPending}
            lang={lang}
            state={agentContextMenu}
            onArchive={handleArchiveAgent}
            onCreateSession={handleCreateAgentSession}
            onOpenConfig={handleOpenAgentConfig}
            onOpenLatest={handleOpenAgentLatestSession}
            onRename={handleRenameAgent}
            onDismiss={() => setAgentContextMenu(null)}
          />
        </Suspense>
      ) : null}
      {agentRenameDraft ? (
        <Suspense fallback={null}>
          <AgentRenameDialog
            draft={agentRenameDraft}
            lang={lang}
            pending={renameAgentMutation.isPending}
            onCancel={cancelAgentRename}
            onChange={setAgentRenameDraftName}
            onSubmit={submitAgentRename}
          />
        </Suspense>
      ) : null}
    </ChatConversationIndexPanelContent>
  );
}
