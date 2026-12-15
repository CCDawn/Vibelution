import { Activity, ChevronRight, Settings2 } from "lucide-react";
import type { ConfigSummary } from "../api/types";
import { VNativeButton, VRouteLinkButton } from "../components/vui";
import { CATEGORY_ICONS, configSettingsPageDescription, type ConfigSettingsGroup, type ConfigSettingsGroupId } from "./ConfigSettingsNavigation";
import styles from "./ConfigSettingsIndex.styles";


// Pages with several destinations need individual hints, even when the backend
// sends the same generic editor description for every section.
const SECTION_HINTS: Record<string, readonly [string, string]> = {
  shell: ["语言、任务接收和默认操作", "Language, task intake and default actions"],
  ui: ["主题、字号和工作台显示", "Theme, font size and display"],
  "context-compression": ["上下文压缩的触发条件与保留内容", "When to compress context and what to retain"],
  "session-recovery": ["重启后如何恢复会话", "How to resume sessions after restart"],
  "health-diagnostics": ["工作台运行状态与异常信息", "Runtime health and errors"],
  log: ["日志记录与保留方式", "Logging and retention"],
  debug: ["调试输出与问题排查", "Debug output and troubleshooting"],
  "git-commit-model": ["生成提交信息时使用的模型", "Model for generating commit messages"],
  "git-commit-prompt": ["生成提交信息时使用的提示词", "Prompt for generating commit messages"],
  draft: ["检查完整配置文件中的错误", "Check the full configuration file for errors"],
  overview: ["查看当前配置及文件位置", "Current configuration and file location"],
  diagnostics: ["检查配置错误与兼容性", "Configuration errors and compatibility"],
};

export function ConfigSettingsIndex({ groups, sections, language, onNavigate, showUsage = true }: {
  groups: ConfigSettingsGroup[]; sections: ConfigSummary["sections"]; language: "zh" | "en";
  onNavigate: (group: ConfigSettingsGroupId, page: string, section: string) => void;
  showUsage?: boolean;
}) {
  const sectionMap = new Map(sections.map(section => [section.id, section]));
  return <div className={styles.root} aria-label={language === "zh" ? "设置功能列表" : "Settings features"}>
    {groups.map(group => <section className={styles.group} key={group.id}>
      <h2 className={styles.title}>{group.title}</h2>
      <div className={styles.rows}>
        {group.pages.flatMap(page => page.memberSectionIds.map(id => {
          const section = sectionMap.get(id);
          if (!section) return null;
          const Icon = CATEGORY_ICONS[page.id] ?? Settings2;
          const hint = SECTION_HINTS[id]?.[language === "zh" ? 0 : 1]
            ?? (page.memberSectionIds.length === 1 ? configSettingsPageDescription(page, language) : undefined)
            ?? section.summary;
          return <VNativeButton key={id} className={styles.row} onClick={() => onNavigate(group.id, page.id, id)}>
            <Icon size={18} className={styles.icon} aria-hidden="true" />
            <span className={styles.copy}><strong className={styles.label}>{section.title}</strong>
              <span className={styles.hint}>{hint}</span></span>
            <ChevronRight size={16} className={styles.chevron} aria-hidden="true" />
          </VNativeButton>;
        }))}
      </div>
    </section>)}
    {showUsage && <section className={styles.group} aria-labelledby="settings-usage-group-title">
      <h2 className={styles.title} id="settings-usage-group-title">
        {language === "zh" ? "使用与诊断" : "Usage and diagnostics"}
      </h2>
      <div className={styles.rows}>
        <VRouteLinkButton
          to="/usage"
          variant="ghost"
          className={`${styles.row} ${styles.usageLink}`}
          icon={<Activity size={18} className={styles.icon} aria-hidden="true" />}
          trailingIcon={<ChevronRight size={16} className={styles.chevron} aria-hidden="true" />}
        >
          <span className={styles.copy}>
            <strong className={styles.label}>{language === "zh" ? "用量统计" : "Usage statistics"}</strong>
            <span className={styles.hint}>
              {language === "zh" ? "查看 Token 用量与请求统计" : "Review token usage and request statistics"}
            </span>
          </span>
        </VRouteLinkButton>
      </div>
    </section>}
  </div>;
}
