import { Archive, ArrowLeft, ArrowUpDown, ChevronDown, PanelLeftClose, Plus, Search } from "lucide-react";
import { useId, type Ref } from "react";

import { VButton, VCheckbox, VDropdownMenu, VIconButton, VNativeInput, VPopover, type VDropdownMenuItem } from "../../components/vui";
import type { SessionListPreferences } from "./sessionListPreferences";
import styles from "./ChatSessionIndexToolbar.styles";

export type ChatSessionIndexToolbarProps = {
  lang: "zh" | "en";
  archived: boolean;
  preferences: SessionListPreferences;
  onPreferencesChange: (patch: Partial<SessionListPreferences>) => void;
  onToggleArchive: () => void;
  onSearch: () => void;
  onCollapse: () => void;
  onCreateAgent: () => void;
  /** Secondary creation shapes (session / group) stay in the caret menu. */
  createItems: VDropdownMenuItem[];
  createOpen: boolean;
  onCreateOpenChange: (open: boolean) => void;
  createButtonRef?: Ref<HTMLButtonElement>;
  optionsOpen: boolean;
  onOptionsOpenChange: (open: boolean) => void;
};

export function ChatSessionIndexToolbar({ lang, archived, preferences, onPreferencesChange, onToggleArchive,
  onSearch, onCollapse, onCreateAgent, createItems, createOpen, onCreateOpenChange,
  createButtonRef, optionsOpen, onOptionsOpenChange }: ChatSessionIndexToolbarProps) {
  const zh = lang === "zh";
  const sortId = useId();
  const archiveLabel = zh ? "查看已归档" : "View archived";
  const sortLabel = zh ? "排序与分组" : "Sort and group";

  return <div className={styles.root} data-vui="chat-session-index-toolbar">
    {archived ? <>
      <VButton variant="ghost" className={styles.back} icon={<ArrowLeft size={16} aria-hidden="true" />}
        data-vui="session-archive-toggle" aria-pressed={archived}
        aria-label={zh ? "返回会话" : "Back to chats"}
        onPress={() => { onOptionsOpenChange(false); onToggleArchive(); }}>
        {zh ? "返回会话" : "Back to chats"}
      </VButton>
      <h2 className={styles.archivedTitle}>{zh ? "已归档" : "Archived"}</h2>
      <VPopover open={optionsOpen} onOpenChange={onOptionsOpenChange} align="end"
        aria-label={sortLabel} contentClassName={styles.options} data-vui="chat-session-display-options"
        trigger={<VIconButton tooltip="" className={styles.icon} label={sortLabel}
          icon={<ArrowUpDown size={16} aria-hidden="true" />} />}>
        <div className={styles.optionLabel} id={sortId}>{zh ? "排序方式" : "Sort by"}</div>
        <div role="radiogroup" aria-labelledby={sortId}>
          {(["newest", "oldest"] as const).map(value => <label key={value} className={styles.radio}>
            <VNativeInput type="radio" name={sortId} value={value} checked={preferences.sortBy === value}
              onChange={() => onPreferencesChange({ sortBy: value })} />
            {value === "newest" ? (zh ? "最近归档优先" : "Most recently archived") : (zh ? "最早归档优先" : "Oldest archived first")}
          </label>)}
        </div>
        <div className={styles.divider} />
        <VCheckbox className={styles.grouping} data-vui="chat-session-timeline-toggle"
          isSelected={preferences.timelineGrouping}
          onChange={timelineGrouping => onPreferencesChange({ timelineGrouping })}>{zh ? "按日期分组" : "Group by date"}</VCheckbox>
      </VPopover>
    </> : <>
      <div className={styles.createGroup}>
        <VButton ref={createButtonRef} id="chat-agent-create-trigger" variant="primary"
          className={styles.create} aria-label={zh ? "新建 Agent" : "New Agent"} aria-keyshortcuts="Control+N Meta+N"
          title={zh ? "新建 Agent（Ctrl+N）" : "New Agent (Ctrl+N)"} icon={<Plus size={16} aria-hidden="true" />}
          onPress={onCreateAgent}>{zh ? "新建 Agent" : "New Agent"}</VButton>
        <VDropdownMenu aria-label={zh ? "更多新建方式" : "More create options"} align="start" open={createOpen}
          onOpenChange={onCreateOpenChange} items={createItems}
          trigger={<VIconButton tooltip="" className={styles.createCaret}
            label={zh ? "更多新建方式" : "More create options"} icon={<ChevronDown size={14} aria-hidden="true" />} />} />
      </div>
      <VButton className={styles.search} variant="ghost" contentLayout="plain"
        aria-label={zh ? "搜索会话、Agent 或团队" : "Search chats, Agents or teams"}
        title={zh ? "搜索（Ctrl+K）" : "Search (Ctrl+K)"} data-vui="session-catalog-entry"
        aria-keyshortcuts="Control+K Meta+K" onPress={onSearch}>
        <Search size={15} aria-hidden="true" />
        <span className={styles.searchLabel}>{zh ? "搜索" : "Search"}</span>
        <kbd aria-hidden="true" className={styles.shortcut}>Ctrl K</kbd>
      </VButton>
      <VButton variant="ghost" isIconOnly className={styles.icon}
        data-vui="session-archive-toggle" aria-pressed={archived}
        aria-label={archiveLabel} tooltip={archiveLabel} onPress={onToggleArchive}>
        <Archive size={16} aria-hidden="true" />
      </VButton>
    </>}
    <VIconButton tooltip="" id="chat-conversation-index-collapse" className={`${styles.icon} ${styles.collapse}`}
      label={zh ? "收起会话列" : "Collapse conversation column"} aria-expanded={true} aria-controls="chat-conversation-index-pane"
      icon={<PanelLeftClose size={16} aria-hidden="true" />} onClick={onCollapse} />
  </div>;
}
