import { Archive, ArchiveRestore, BookPlus, Copy, Eraser, Library, Pencil, Pin, PinOff, Trash2 } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import type { CSSProperties } from "react";

import type { SessionSummary } from "../api/types";
import { VDropdownMenu, copyTextToClipboard, useVToast } from "../components/vui";
import type { TranslationKey } from "../i18n/dictionary";
import styles from "./SessionContextMenu.styles";

const MENU_WIDTH = 188;
const MENU_HEIGHT = 260;
const MENU_MARGIN = 12;

export type SessionContextMenuPosition = {
  x: number;
  y: number;
};

export function sessionContextMenuStyle(
  position: SessionContextMenuPosition,
  viewport: { width: number; height: number } | undefined,
): CSSProperties {
  if (!viewport) {
    return {
      left: position.x,
      top: position.y,
    };
  }
  return {
    left: Math.min(position.x, Math.max(MENU_MARGIN, viewport.width - MENU_WIDTH)),
    top: Math.min(position.y, Math.max(MENU_MARGIN, viewport.height - MENU_HEIGHT)),
  };
}

/** Backend rename mutability follows `readOnly`; user-archived rows stay writable. */
export function isSessionRenameDisabled(
  session: Pick<SessionSummary, "readOnly" | "archiveState"> | null | undefined,
): boolean {
  return Boolean(session?.readOnly);
}

type SessionContextMenuProps = {
  addToReviewDisabled: boolean;
  addToReviewPending: boolean;
  archiveDisabled?: boolean;
  archivePending?: boolean;
  clearHistoryDisabled: boolean;
  clearHistoryPending: boolean;
  clearHistoryVisible: boolean;
  deleteDisabled: boolean;
  lang: "zh" | "en";
  pinDisabled?: boolean;
  pinPending?: boolean;
  position: SessionContextMenuPosition;
  session: SessionSummary;
  t: (key: TranslationKey) => string;
  onAddToReview: (session: SessionSummary) => void;
  onArchive?: (session: SessionSummary) => void;
  onClearHistory: (session: SessionSummary) => void;
  onDelete: (session: SessionSummary) => void;
  onOpenAgentConfig?: (session: SessionSummary) => void;
  onOpenReportLibrary?: (session: SessionSummary) => void;
  onRename: (session: SessionSummary) => void;
  onTogglePin?: (session: SessionSummary) => void;
  onDismiss?: () => void;
};

export function SessionContextMenu({
  addToReviewDisabled,
  addToReviewPending,
  archiveDisabled = false,
  archivePending = false,
  clearHistoryDisabled,
  clearHistoryPending,
  clearHistoryVisible,
  deleteDisabled,
  lang,
  pinDisabled = false,
  pinPending = false,
  position,
  session,
  t,
  onAddToReview,
  onArchive,
  onClearHistory,
  onDelete,
  onOpenAgentConfig,
  onOpenReportLibrary,
  onRename,
  onTogglePin,
  onDismiss,
}: SessionContextMenuProps) {
  const busy = addToReviewPending || clearHistoryPending || archivePending || pinPending;
  const archived = String(session.archiveState?.status || "").trim().toLowerCase() === "archived";
  const pinned = Number(session.pinnedAtMs ?? 0) > 0;
  const renameDisabled = isSessionRenameDisabled(session);
  const renameTitle = renameDisabled
    ? (session.archiveState?.source === "agent_archive"
      ? (lang === "zh" ? "所属助手已归档，此会话仅供查看" : "The assistant is archived; this conversation is view-only")
      : (lang === "zh" ? "此会话为只读，无法重命名" : "This session is read-only and cannot be renamed"))
    : t("renameSession");
  const addToReviewTitle = addToReviewPending
    ? t("addingSessionToReview")
    : addToReviewDisabled
      ? t("addSessionToReviewBusy")
      : t("addSessionToReview");
  const deleteTitle = deleteDisabled ? t("deleteSessionBusy") : t("deleteSession");
  const clearHistoryTitle = clearHistoryPending
    ? t("clearingSessionHistory")
    : clearHistoryDisabled
      ? t("clearSessionHistoryBusy")
      : t("clearSessionHistory");
  const archiveLabel = archived
    ? (archivePending ? t("unarchivingSession") : t("unarchiveSession"))
    : (archivePending ? t("archivingSession") : t("archiveSession"));
  const archiveTitle = archivePending
    ? archiveLabel
    : archiveDisabled
      ? (archived ? t("unarchiveSessionBusy") : t("archiveSessionBusy"))
      : archiveLabel;

  // The menu no longer offers an Agent-config shortcut; keep the prop for callers.
  void onOpenAgentConfig;
  const { toast } = useVToast();
  const [linkCopied, setLinkCopied] = useState(false);
  const linkCopiedTimer = useRef<number | null>(null);
  useEffect(() => () => {
    if (linkCopiedTimer.current !== null) {
      window.clearTimeout(linkCopiedTimer.current);
    }
  }, []);
  const copySessionLink = useCallback(async () => {
    const params = new URLSearchParams({ session: session.id });
    if (session.agentId) {
      params.set("agent", session.agentId);
    }
    const link = `/chat?${params.toString()}`;
    const copied = await copyTextToClipboard(link);
    if (!copied) {
      setLinkCopied(false);
      toast(t("copyFailed"), { tone: "danger" });
      return;
    }
    setLinkCopied(true);
    if (linkCopiedTimer.current !== null) {
      window.clearTimeout(linkCopiedTimer.current);
    }
    linkCopiedTimer.current = window.setTimeout(() => {
      setLinkCopied(false);
      onDismiss?.();
    }, 1400);
  }, [onDismiss, session.agentId, session.id, t, toast]);

  return (
    <VDropdownMenu
      open
      onOpenChange={(open) => {
        if (!open) {
          onDismiss?.();
        }
      }}
      position={position}
      aria-label={lang === "zh" ? "会话操作" : "Session actions"}
      contentClassName={styles.sessionContextMenu}
      itemClassName={styles.sessionContextMenuItem}
      dangerItemClassName={styles.sessionContextMenuDanger}
      contentProps={{
        "aria-busy": busy ? "true" : undefined,
      }}
      items={[
        {
          id: "pin",
          icon: pinned ? <PinOff size={14} /> : <Pin size={14} />,
          disabled: pinDisabled || !onTogglePin,
          title: pinPending
            ? (pinned ? t("unpinningSession") : t("pinningSession"))
            : (pinned ? t("unpinSession") : t("pinSession")),
          label: pinned
            ? (pinPending ? t("unpinningSession") : t("unpinSession"))
            : (pinPending ? t("pinningSession") : t("pinSession")),
          onSelect: () => onTogglePin?.(session),
        },
        {
          id: "add-to-review",
          icon: <BookPlus size={14} />,
          disabled: addToReviewDisabled,
          title: addToReviewTitle,
          label: addToReviewPending ? t("addingSessionToReview") : t("addSessionToReview"),
          onSelect: () => onAddToReview(session),
        },
        {
          id: "rename",
          icon: <Pencil size={14} />,
          disabled: renameDisabled,
          title: renameTitle,
          label: t("renameSession"),
          onSelect: () => onRename(session),
        },
        {
          id: "copy-link",
          icon: <Copy size={14} />,
          keepOpen: true,
          title: linkCopied
            ? (lang === "zh" ? "会话链接已复制" : "Session link copied")
            : (lang === "zh" ? "复制该会话的链接，便于在别的会话里定位" : "Copy this session link so another session can locate it"),
          label: linkCopied
            ? (lang === "zh" ? "已复制" : "Copied")
            : (lang === "zh" ? "复制会话链接" : "Copy session link"),
          onSelect: () => {
            void copySessionLink();
          },
        },
        ...(session.agentId && onOpenReportLibrary
          ? [{
              id: "open-report-library",
              icon: <Library size={14} />,
              title: lang === "zh" ? "打开财报知识库" : "Open the report library",
              label: lang === "zh" ? "财报知识库" : "Report library",
              onSelect: () => onOpenReportLibrary(session),
            }]
          : []),
        ...(clearHistoryVisible
          ? [{
              id: "clear-history",
              icon: <Eraser size={14} />,
              disabled: clearHistoryDisabled,
              title: clearHistoryTitle,
              label: clearHistoryPending ? t("clearingSessionHistory") : t("clearSessionHistory"),
              onSelect: () => onClearHistory(session),
            }]
          : []),
        ...(onArchive
          ? [{
              id: "archive",
              icon: archived ? <ArchiveRestore size={14} /> : <Archive size={14} />,
              disabled: archiveDisabled,
              title: archiveTitle,
              label: archiveLabel,
              onSelect: () => onArchive(session),
            }]
          : []),
        {
          id: "delete",
          icon: <Trash2 size={14} />,
          danger: true,
          disabled: deleteDisabled,
          title: deleteTitle,
          label: t("deleteSession"),
          onSelect: () => onDelete(session),
        },
      ]}
    />
  );
}
