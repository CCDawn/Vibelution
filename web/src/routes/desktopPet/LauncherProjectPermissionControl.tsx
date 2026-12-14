
import { KeyRound } from "lucide-react";
import { useEffect, useId, useRef, useState } from "react";
import {
  changeLauncherProjectPermissions, getLauncherPermissionProjects, getLauncherProjectPermissions,
  type LauncherPermissionProjects, type LauncherProjectPermissions,
} from "../../api/launcherAssistant";
import { VButton, VCheckbox, VDialog, VNativeSelect } from "../../components/vui";
import styles from "./LauncherProjectPermissionControl.styles";

type Language = "zh" | "en";

const everydayPermissions: ReadonlyArray<readonly [string, string, string, string?, string?]> = [
  ["platform:overview:read", "项目概览", "Project overview", "汇总状态与用量", "Summary, status, and usage"],
  ["operations:read", "运行明细", "Run details", "含隐藏会话与团队的运行状态，不含正文", "Includes run status for hidden sessions and teams, without message content"],
  ["teams:read", "团队运行状态", "Team run status"],
  ["agents:directory:read", "完整 Agent 目录", "Full agent directory"],
  ["teams:results:read", "团队结果", "Team results"],
  ["sessions:create", "创建会话", "Create sessions"],
  ["teams:create", "创建团队", "Create teams"],
  ["teams:run", "运行团队", "Run teams"],
  ["teams:run:blueprint", "按蓝图运行", "Run from a blueprint", "同时需要「运行团队」", "Also requires Run teams"],
  ["source:read", "读取源码", "Read source code"],
];

const advancedPermissions: ReadonlyArray<readonly [string, string, string]> = [
  ["agents:read", "读取 Agent 基本资料", "Read basic agent details"],
  ["agents:create", "创建 Agent", "Create agents"],
  ["agents:create:files", "创建 Agent 时写入初始文件", "Write initial files when creating agents"],
  ["agents:update", "修改 Agent 基本资料", "Edit basic agent details"],
  ["agents:avatar", "更改 Agent 头像", "Change agent avatars"],
  ["agents:archive", "归档 Agent", "Archive agents"],
  ["agents:purge", "永久删除 Agent", "Permanently delete agents"],
  ["teams:directory:read", "读取团队目录", "Read the team directory"],
  ["rooms:read", "读取群聊目录", "Read the group chat directory"],
  ["platform:describe", "查看平台操作说明", "Read platform action descriptions"],
  ["sessions:read", "读取会话列表和基本资料", "Read session lists and basic details"],
  ["sessions:pin", "置顶或取消置顶会话", "Pin or unpin sessions"],
  ["sessions:parameters:read", "读取会话参数", "Read session parameters"],
  ["sessions:content:read", "读取会话内容摘要和终端输出", "Read session summaries and terminal output"],
  ["sessions:message:send", "向会话发送消息", "Send messages to sessions"],
  ["legacy:receipts:read", "读取旧版操作回执", "Read legacy action receipts"],
  ["tasks:read", "读取项目任务", "Read project tasks"],
  ["knowledge:catalog:read", "读取知识目录", "Read the knowledge directory"],
  ["operations:control", "控制运行和终端", "Control runs and terminals"],
  ["teams:manage:read", "读取团队配置和成员", "Read team settings and members"],
  ["teams:write", "修改团队配置和成员", "Edit team settings and members"],
  ["agents:tool-policy:read", "读取 Agent 工具权限", "Read agent tool permissions"],
  ["agents:tool-policy:write", "修改 Agent 工具权限", "Edit agent tool permissions"],
  ["knowledge:acl:read", "读取知识访问权限", "Read knowledge access permissions"],
  ["knowledge:acl:write", "修改知识访问权限", "Change knowledge access permissions"],
  ["teams:flows:read", "读取团队流程", "Read team workflows"],
  ["teams:flows:write", "创建或修改团队流程", "Create or edit team workflows"],
  ["teams:flows:run", "启动团队流程", "Start team workflows"],
  ["agents:dispatch-access:read", "读取 Agent 派遣权限", "Read agent dispatch access"],
  ["agents:dispatch-access:write", "修改 Agent 派遣权限", "Change agent dispatch access"],
  ["teams:archive", "归档团队", "Archive teams"],
  ["agents:configuration:read", "读取 Agent 配置和提示词", "Read agent settings and prompts"],
  ["agents:configuration:write", "修改 Agent 配置和提示词", "Edit agent settings and prompts"],
];

const permissionDetails = new Map<string, readonly [string, string, string?, string?]>();
for (const [scope, zh, en, hintZh, hintEn] of everydayPermissions) {
  permissionDetails.set(scope, [zh, en, hintZh, hintEn]);
}
for (const [scope, zh, en] of advancedPermissions) {
  permissionDetails.set(scope, [zh, en, scope, scope]);
}

const copy = {
  zh: {
    title: "项目权限",
    subtitle: "管理助理在各项目可使用的能力。执行审批模式单独设置。",
    project: "项目",
    select: "选择项目",
    empty: "没有可管理的项目。",
    loading: "正在读取项目权限…",
    add: "添加权限",
    remove: "移除权限",
    granted: "已授权",
    missing: "未授权",
    advanced: "高级权限",
    tierClosed: "高级操作已关闭。创建团队、运行团队和移除权限需要开启高级操作。",
    keepOne: "至少保留一项权限。",
    refresh: "刷新",
    close: "关闭",
    save: "确认保存",
    readFailed: "无法读取当前权限，请刷新。",
    saved: "项目权限已保存。",
    rechecked: "上次保存未确认。已刷新，请核对当前权限。",
    unconfirmed: "保存结果和当前权限均未确认，请刷新核对。",
  },
  en: {
    title: "Project permissions",
    subtitle: "Manage what the assistant can use in each project. Set the approval mode separately.",
    project: "Project",
    select: "Choose a project",
    empty: "No projects to manage.",
    loading: "Reading project permissions…",
    add: "Add permissions",
    remove: "Remove permissions",
    granted: "Granted",
    missing: "Missing",
    advanced: "Advanced permissions",
    tierClosed: "Advanced operations are off. Enable them to create teams, run teams, or remove permissions.",
    keepOne: "Keep at least one permission.",
    refresh: "Refresh",
    close: "Close",
    save: "Confirm changes",
    readFailed: "Couldn't read current permissions. Refresh to check.",
    saved: "Project permissions saved.",
    rechecked: "The last save was unconfirmed. Review the refreshed permissions.",
    unconfirmed: "The save and current permissions are unconfirmed. Refresh to check.",
  },
} as const;

export function LauncherProjectPermissionControl({ lang }: { lang: Language }) {
  const [open, setOpen] = useState(false);
  const trigger = useRef<HTMLButtonElement>(null);
  return <>
    <VButton type="button" ref={trigger} variant="ghost" aria-haspopup="dialog"
      aria-label={copy[lang].title} title={copy[lang].title} className={styles.trigger}
      icon={<KeyRound size={14} aria-hidden="true" />} onClick={() => setOpen(true)}>
      {copy[lang].title}
    </VButton>
    {open && <ProjectPermissionsDialog lang={lang} close={() => setOpen(false)} onCloseAutoFocus={event => {
      event.preventDefault();
      trigger.current?.focus();
    }} />}
  </>;
}

function ProjectPermissionsDialog({ lang, close, onCloseAutoFocus }: {
  lang: Language;
  close: () => void;
  onCloseAutoFocus: (event: Event) => void;
}) {
  const strings = copy[lang];
  const nameIndex = lang === "zh" ? 0 : 1;
  const projectSelectId = useId();
  const [projects, setProjects] = useState<LauncherPermissionProjects>();
  const [projectId, setProjectId] = useState("");
  const [snapshot, setSnapshot] = useState<LauncherProjectPermissions>();
  const [selected, setSelected] = useState<string[]>([]);
  const [add, setAdd] = useState(true);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [notice, setNotice] = useState<"readFailed" | "saved" | "rechecked" | "unconfirmed">();
  const request = useRef(0);
  const writeInFlight = useRef(false);

  useEffect(() => {
    void loadProjects();
    return () => { request.current += 1; };
  }, []);

  async function loadProjects() {
    const generation = ++request.current;
    setLoading(true);
    setNotice(undefined);
    try {
      const result = await getLauncherPermissionProjects();
      if (request.current === generation) setProjects(result);
    } catch {
      if (request.current === generation) setNotice("readFailed");
    } finally {
      if (request.current === generation) setLoading(false);
    }
  }

  async function loadProject(id: string, checkSave = false) {
    const generation = ++request.current;
    setProjectId(id);
    setSnapshot(undefined);
    setSelected([]);
    setNotice(undefined);
    setLoading(Boolean(id));
    if (!id) return;
    try {
      const result = await getLauncherProjectPermissions(id);
      if (request.current !== generation) return;
      setSnapshot(result);
      if (checkSave) setNotice("rechecked");
    } catch {
      if (request.current === generation) setNotice(checkSave ? "unconfirmed" : "readFailed");
    } finally {
      if (request.current === generation) setLoading(false);
    }
  }

  const granted = new Set(snapshot?.scopes);
  const available = new Set(snapshot?.availableScopes);
  const scopes = new Set([...granted, ...available]);
  const common = everydayPermissions.map(([scope]) => scope).filter(scope => scopes.has(scope));
  const advanced = [...scopes].filter(scope => !common.includes(scope)).sort();
  const removesAll = !add && selected.length > 0 && selected.length === granted.size;
  const editable = (scope: string) => add ? available.has(scope) && !granted.has(scope)
    : Boolean(projects?.operatorTierEnabled && granted.has(scope));
  const scopeName = (scope: string) => permissionDetails.get(scope)?.[nameIndex] ?? scope;

  async function save() {
    if (!snapshot || snapshot.projectId !== projectId || writeInFlight.current || loading || !selected.length
      || removesAll || !selected.every(editable)) return;
    writeInFlight.current = true;
    setSaving(true);
    setNotice(undefined);
    const generation = request.current;
    try {
      const result = await changeLauncherProjectPermissions(projectId, snapshot.version, add, selected);
      if (request.current !== generation) return;
      setSnapshot(result);
      setSelected([]);
      setNotice("saved");
    } catch {
      if (request.current === generation) await loadProject(projectId, true);
    } finally {
      writeInFlight.current = false;
      setSaving(false);
    }
  }

  function permissionRow(scope: string) {
    const enabled = granted.has(scope);
    const detail = permissionDetails.get(scope)?.[nameIndex === 0 ? 2 : 3];
    return <div key={scope} className={styles.row}>
      <VCheckbox aria-label={scopeName(scope)} isSelected={selected.includes(scope)}
        isDisabled={saving || !editable(scope)} onChange={checked => {
          setSelected(current => checked ? [...current, scope] : current.filter(item => item !== scope));
        }}>
        <span className={styles.permissionName}>{scopeName(scope)}
          {detail && <small className={styles.detail}>{detail}</small>}
        </span>
      </VCheckbox>
      <span className={enabled ? styles.granted : styles.missing}>{enabled ? strings.granted : strings.missing}</span>
    </div>;
  }

  const pending = add ? strings.add : strings.remove;
  return <VDialog open size="lg" data-vui="launcher-project-permissions" contentClassName={styles.dialog}
    title={strings.title} description={strings.subtitle} hideClose={saving}
    onOpenChange={nextOpen => { if (!nextOpen && !writeInFlight.current) close(); }}
    onCloseAutoFocus={onCloseAutoFocus}
    footer={<>
      {selected.length > 0 && <div className={styles.changes} role="status">
        <strong>{lang === "zh" ? `${pending}（${selected.length} 项）` : `${pending} (${selected.length})`}</strong>
        <div>{selected.map(scopeName).join(lang === "zh" ? "、" : ", ")}</div>
        {removesAll && <strong>{strings.keepOne}</strong>}
      </div>}
      <VButton type="button" onClick={close} isDisabled={saving}>{strings.close}</VButton>
      <VButton type="button" variant="primary" onClick={() => void save()}
        isDisabled={loading || !snapshot || !selected.length || removesAll} isPending={saving}>{strings.save}</VButton>
    </>}>
    <div className={styles.body}>
      {!!projects?.projects.length && <div className={styles.project}>
        <label htmlFor={projectSelectId}>{strings.project}</label>
        <div className={styles.projectControls}>
          <VNativeSelect id={projectSelectId} value={projectId} className={styles.projectSelect} disabled={saving}
            onChange={event => { setAdd(true); void loadProject(event.target.value); }}>
            <option value="">{strings.select}</option>
            {projects.projects.map(project => <option key={project.projectId} value={project.projectId}>
              {projects.projects.some(other => other !== project && other.name === project.name)
                ? `${project.name} (${project.projectId})` : project.name}
            </option>)}
          </VNativeSelect>
          {projectId && <VButton type="button" onClick={() => void loadProject(projectId)} isDisabled={loading || saving}>{strings.refresh}</VButton>}
        </div>
      </div>}
      {loading && <p role="status">{strings.loading}</p>}
      {notice && <p role={notice === "readFailed" || notice === "unconfirmed" ? "alert" : "status"}>{strings[notice]}</p>}
      {!projects && !loading && <VButton type="button" onClick={() => void loadProjects()}>{strings.refresh}</VButton>}
      {projects?.projects.length === 0 && <p>{strings.empty}</p>}
      {snapshot && <>
        <div className={styles.modes} role="group" aria-label={strings.title}>
          <VButton type="button" variant={add ? "secondary" : "ghost"} aria-pressed={add} isDisabled={saving}
            onClick={() => { if (!add) { setAdd(true); setSelected([]); } }}>{strings.add}</VButton>
          <VButton type="button" variant={add ? "ghost" : "secondary"} aria-pressed={!add}
            isDisabled={saving || !projects?.operatorTierEnabled}
            onClick={() => { if (add) { setAdd(false); setSelected([]); } }}>{strings.remove}</VButton>
        </div>
        {!projects?.operatorTierEnabled && <p className={styles.detail}>{strings.tierClosed}</p>}
        <div className={styles.list}>{common.map(permissionRow)}</div>
        {!!advanced.length && <details key={projectId}>
          <summary className={styles.advanced}>{strings.advanced}</summary>
          <div className={styles.list}>{advanced.map(permissionRow)}</div>
        </details>}
      </>}
    </div>
  </VDialog>;
}
