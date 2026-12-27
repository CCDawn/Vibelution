import "../design/route-css/workbench-secondary.tailwind.css";

import { ArrowRight, ShieldCheck } from "lucide-react";
import { VDenseOpsPage, VRouteLinkButton } from "../components/vui";
import { useShellI18n } from "../i18n/useShellI18n";
import styles from "./ResetRoute.styles";

export function ResetRoute() {
  const { lang } = useShellI18n();
  const zh = lang === "zh";
  const title = zh ? "清理与重置" : "Cleanup and reset";
  return (
    <VDenseOpsPage
      className={styles.routeClass}
      headerClassName={styles.headerClass}
      data-reset-retired="launcher-owned"
      ariaLabel={title}
      title={title}
      meta={zh ? "清理数据和恢复初始设置已移至启动器。" : "Data cleanup and reset are now in the launcher."}
    >
      <main className={styles.workspaceClass} data-reset-status="retired">
        <section className={styles.cardClass} data-reset-action="launcher-maintenance">
          <h2 className={styles.cardTitleClass}>
            <ShieldCheck size={18} aria-hidden="true" />
            {zh ? "先预览，再确认" : "Preview before confirming"}
          </h2>
          <p className={styles.copyTextClass} data-reset-risk="web-api-retired">
            {zh ? "打开维护页不会删除数据。请先等待运行中的任务结束，再选择维护项目，核对将受影响的数据后确认。"
              : "Opening Maintenance won’t delete data. Wait for running tasks to finish, then choose an action and review the affected data before confirming."}
          </p>
          <VRouteLinkButton variant="primary" className={styles.actionClass}
            to="/launcher/tools?view=maintenance" trailingIcon={<ArrowRight size={15} aria-hidden="true" />}>
            {zh ? "打开启动器维护页" : "Open launcher maintenance"}
          </VRouteLinkButton>
        </section>
      </main>
    </VDenseOpsPage>
  );
}
