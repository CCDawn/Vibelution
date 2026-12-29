import { CircleAlert, TriangleAlert } from "lucide-react";
import { useInRouterContext } from "react-router-dom";

import { VButton, VRouteLinkButton } from "../components/vui";
import { useOperationFeedbackStore } from "./operationFeedback";
import styles from "./OperationNotificationsList.styles";

export function OperationNotificationsList({ lang, onNavigate }: { lang: string; onNavigate: () => void }) {
  const zh = lang !== "en";
  const { notices, markRead, clear } = useOperationFeedbackStore();
  const inRouter = useInRouterContext();
  if (!notices.length) return null;
  const heading = zh ? "近期操作" : "Recent actions";
  return <section className={styles.section} aria-label={heading}>
    <div className={styles.header}>
      <strong className={styles.title}>{heading}</strong>
      {notices.some(item => !item.read) ? <VButton density="compact" variant="ghost" onPress={() => markRead()}>
        {zh ? "全部已读" : "Mark all read"}
      </VButton> : null}
      <VButton density="compact" variant="ghost" onPress={clear}>{zh ? "清空" : "Clear"}</VButton>
    </div>
    <ul className={styles.list}>
      {notices.map(item => <li key={item.id} className={styles.row}>
        {item.tone === "danger"
          ? <CircleAlert size={15} className={styles.failure} aria-label={zh ? "失败" : "Failed"} />
          : <TriangleAlert size={15} className={styles.warning} aria-label={zh ? "警告" : "Warning"} />}
        <div className={styles.message}>
          {item.message}{item.count > 1 ? ` ×${item.count}` : ""}
          <div className={styles.meta}>
            {item.read ? <span className={styles.read}>{zh ? "已读" : "Read"}</span>
              : <VButton density="compact" variant="ghost" onPress={() => markRead(item.id)}>
                {zh ? "标为已读" : "Mark read"}
              </VButton>}
            {inRouter && item.targetUrl && item.targetUrl !== window.location.pathname
              ? <VRouteLinkButton variant="ghost" density="compact" to={item.targetUrl}
                onClick={() => { markRead(item.id); onNavigate(); }}>
                {zh ? "回到原页面" : "Go to page"}
              </VRouteLinkButton> : null}
          </div>
        </div>
      </li>)}
    </ul>
  </section>;
}
