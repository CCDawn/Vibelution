import { X } from "lucide-react";
import { VButton, VErrorSummary, VIconButton, VRouteLinkButton } from "../components/vui";
import { useOperationFeedbackStore } from "./operationFeedback";
import { FeedbackIcon } from "./OperationFeedbackToasts";
import styles from "./OperationNotificationsList.styles";

export function OperationNotificationsList({ lang, hiddenKeys = [], onClose }: { lang: "zh" | "en"; hiddenKeys?: string[]; onClose?: () => void }) {
  const { notices: allNotices, markRead, clear } = useOperationFeedbackStore();
  const notices = allNotices.filter(notice => !hiddenKeys.includes(notice.key ?? ""));
  const zh = lang === "zh";
  if (!notices.length) return null;
  const unread = notices.some(notice => !notice.read);
  return <section className={styles.history} aria-label={zh ? "本次使用的操作通知" : "Notices from this session"}>
    <div className={styles.toolbar}>
      <strong>{zh ? "操作通知" : "Operation notices"}</strong>
      <div className={styles.tools}>
        <VButton variant="ghost" density="compact" isDisabled={!unread} onPress={() => markRead(notices.map(notice => notice.id))}>
          {zh ? "全部已读" : "Mark all read"}
        </VButton>
        <VButton variant="ghost" density="compact" onPress={clear}>{zh ? "清空" : "Clear"}</VButton>
        {onClose ? <VIconButton variant="ghost" density="compact" label={zh ? "关闭运行提醒" : "Close runtime notices"}
          icon={<X size={14} />} onPress={onClose} /> : null}
      </div>
    </div>
    <ul className={styles.noticeList}>
      {notices.map(notice => <li key={notice.id} className={styles.notice} data-read={notice.read} data-tone={notice.tone}>
        <div className={styles.noticeHeading}><FeedbackIcon tone={notice.tone} /><span className={styles.source}>{notice.source}</span>
          <time className={styles.time} dateTime={new Date(notice.updatedAt).toISOString()}>
            {new Intl.DateTimeFormat(zh ? "zh-CN" : "en-US", { hour: "2-digit", minute: "2-digit", second: "2-digit" }).format(notice.updatedAt)}
          </time>{!notice.read ? <span className={styles.unread} aria-label={zh ? "未读" : "Unread"} /> : null}
        </div>
        <p className={styles.message}>{notice.message}{notice.count > 1 ? <span className={styles.source}> ×{notice.count}</span> : null}</p>
        {notice.details ? <VErrorSummary tone="info" summary={zh ? "错误详情" : "Error details"} details={notice.details}
          openLabel={zh ? "展开" : "Show"} closeLabel={zh ? "收起" : "Hide"} /> : null}
        <div className={styles.tools}>
          <VRouteLinkButton variant="ghost" density="compact" to={notice.targetUrl} onClick={() => markRead([notice.id])}>
            {zh ? "查看位置" : "Go to source"}
          </VRouteLinkButton>
          {!notice.read ? <VButton variant="ghost" density="compact" onPress={() => markRead([notice.id])}>
            {zh ? "标为已读" : "Mark read"}
          </VButton> : null}
        </div>
      </li>)}
    </ul>
  </section>;
}
