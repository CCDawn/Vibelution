import { History } from "lucide-react";
import { useState } from "react";

import { VButton, VPopover } from "../components/vui";
import { useOperationFeedbackStore, useUnreadOperations } from "./operationFeedback";
import { OperationNotificationsList } from "./OperationNotificationsList";
import styles from "./OperationNotificationsButton.styles";

export function OperationNotificationsButton({ lang }: { lang: string }) {
  const visible = useOperationFeedbackStore(state => state.notices.length > 0);
  return visible ? <HistoryMenu lang={lang} /> : null;
}

function HistoryMenu({ lang }: { lang: string }) {
  const [open, setOpen] = useState(false);
  const unread = useUnreadOperations();
  const title = lang === "en" ? "Recent actions" : "近期操作";
  return <VPopover open={open} onOpenChange={setOpen} side="bottom" align="end" aria-label={title}
    contentClassName={styles.panel}
    trigger={<VButton variant="ghost" density="compact" className={styles.trigger} title={title}
      aria-label={lang === "en" ? `${title}, ${unread} unread` : `${title}，${unread} 条未读`}
      icon={<History size={16} aria-hidden="true" />}>{unread || null}</VButton>}>
    <OperationNotificationsList lang={lang} onNavigate={() => setOpen(false)} />
  </VPopover>;
}
